"""聊天内 HTML 卡片的定位、静态检查与独立模型修复。"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any, Literal, cast
from urllib.parse import urlsplit

from nanobot.session.manager import Session, SessionManager
from nanobot.session.message_content import message_text
from nanobot.session.text_edit import assistant_text_target
from nanobot.utils.helpers import estimate_prompt_tokens_chain
from nanobot.utils.llm_runtime import LLMRuntime
from nanobot.utils.prompt_templates import render_template
from nanobot.webui.session_identity import is_valid_webui_chat_id, webui_session_key
from nanobot.webui.temporary_chats import WebUITemporaryChats

INTERACTIVE_UI_FENCE_LANG = "ui-html"
MAX_INTERACTIVE_HTML_BYTES = 262_144
MAX_AUTO_REPAIR_ATTEMPTS = 3
_OPEN_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})([^\r\n]*)")
_COMMENTS = re.compile(r"<!--[\s\S]*?-->")
_NETWORK_API_RE = re.compile(r"\b(?:fetch|XMLHttpRequest|WebSocket|EventSource)\b")
_RAW_OR_RCDATA_OPEN_RE = re.compile(r"<(script|style|textarea|title)(?=[ \t\n\f\r>/]|$)", re.I | re.ASCII)
_CRITICAL_CLOSE_HERE_RE = re.compile(r"</(?:script|style)[ \t\n\f\r]*>", re.I | re.ASCII)
_HTML_OPEN_TAG_RE = re.compile(r"<[a-zA-Z][^ \t\n\f\r/>]*(?=[ \t\n\f\r/>])", re.ASCII)
_RAW_OR_RCDATA_CLOSE_RE = {
    "script": re.compile(r"</script[ \t\n\f\r]*>", re.I | re.ASCII),
    "style": re.compile(r"</style[ \t\n\f\r]*>", re.I | re.ASCII),
    "textarea": re.compile(r"</textarea[ \t\n\f\r]*>", re.I | re.ASCII),
    "title": re.compile(r"</title[ \t\n\f\r]*>", re.I | re.ASCII),
}
_JS_REGEX_PREFIX_KEYWORDS = frozenset({
    "return", "case", "throw", "in", "instanceof", "typeof",
    "void", "delete", "new", "do", "else", "of", "yield", "await",
})
_JS_REGEX_PREFIX_PUNCT = frozenset("([{},;:?=!&|^~+-*%<>")
_HTML_SPACES = frozenset(" \t\n\f\r")
_JS_SPACES = frozenset(" \t\n\f\r\v\u00a0\ufeff")


@dataclass(frozen=True)
class InteractiveHtmlBlockMatch:
    index: int
    start: int
    end: int
    body_start: int
    body_end: int
    fence: str
    info: str
    html: str
    closed: bool = True


@dataclass(frozen=True)
class StaticValidationIssue:
    code: str
    message: str


@dataclass(frozen=True)
class RepairResult:
    html: str | None
    content: str | None
    persisted: bool
    attempts_used: int
    model_name: str | None
    remaining_static_issues: tuple[StaticValidationIssue, ...] = ()
    failure_reason: str | None = None


class InteractiveUIError(ValueError):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def extract_interactive_html_blocks(markdown: str) -> list[InteractiveHtmlBlockMatch]:
    blocks: list[InteractiveHtmlBlockMatch] = []
    opened: tuple[int, int, str, str] | None = None
    offset = 0
    for line in re.findall(r"[^\n]*(?:\n|$)", markdown):
        if not line:
            continue
        if opened is None:
            match = _OPEN_FENCE.match(line)
            if match and not (match[1][0] == "`" and "`" in match[2]):
                opened = (offset, offset + len(line), match[1], match[2].strip())
        else:
            start, body_start, fence, info = opened
            if re.fullmatch(r" {0,3}" + re.escape(fence[0]) + "{" + str(len(fence)) + r",}[ \t]*(?:\r?\n)?", line):
                body_end = offset
                if body_end > body_start and markdown[body_end - 1] == "\n":
                    body_end -= 1
                    if body_end > body_start and markdown[body_end - 1] == "\r":
                        body_end -= 1
                if info.lower() == INTERACTIVE_UI_FENCE_LANG:
                    blocks.append(InteractiveHtmlBlockMatch(
                        len(blocks), start, offset + len(line), body_start, body_end,
                        fence, info, markdown[body_start:body_end],
                    ))
                opened = None
        offset += len(line)
    if opened is not None and opened[3].lower() == INTERACTIVE_UI_FENCE_LANG:
        start, body_start, fence, info = opened
        blocks.append(InteractiveHtmlBlockMatch(
            len(blocks), start, len(markdown), body_start, len(markdown),
            fence, info, markdown[body_start:], False,
        ))
    return blocks


def hash_ui_html_block(source: str) -> str:
    value = 0x811C9DC5
    for byte in source.replace("\r\n", "\n").encode("utf-8"):
        value = ((value ^ byte) * 0x01000193) & 0xFFFFFFFF
    return f"{value:08x}"


def replace_interactive_html_block(
    markdown: str, *, block_index: int, expected_html: str, replacement_html: str,
) -> str:
    blocks = extract_interactive_html_blocks(markdown)
    if not 0 <= block_index < len(blocks):
        raise ValueError("interactive_ui_block_mismatch")
    block = blocks[block_index]
    if block.html.replace("\r\n", "\n") != expected_html.replace("\r\n", "\n"):
        raise ValueError("interactive_ui_block_mismatch")
    if block.closed:
        # 空围栏没有主体分隔换行；插入时补齐，保留其他原始换行。
        suffix = markdown[block.body_end:]
        if block.body_end == block.body_start and replacement_html and not suffix.startswith(("\n", "\r\n")):
            suffix = ("\r\n" if "\r\n" in markdown[block.start:block.body_start] else "\n") + suffix
        updated = markdown[:block.body_start] + replacement_html + suffix
    else:
        newline = "\r\n" if "\r\n" in markdown[block.start:block.body_start] else "\n"
        prefix = markdown[:block.body_start]
        if not markdown[block.start:block.body_start].endswith("\n"):
            prefix += newline
        updated = prefix + replacement_html + newline + block.fence
    reparsed = extract_interactive_html_blocks(updated)
    if block_index >= len(reparsed) or reparsed[block_index].html != replacement_html:
        raise ValueError("interactive_ui_block_mismatch")
    return updated


class _StructureCheck(HTMLParser):
    _BLOCKS = frozenset({"div", "section", "table", "svg", "details", "form", "script", "style"})

    def __init__(self) -> None:
        super().__init__()
        self.stack: list[str] = []
        self.invalid = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"textarea", "title"}:
            # RCDATA 标签内部文本不参与块级标签平衡检查。
            self.set_cdata_mode(tag)
        elif tag in self._BLOCKS:
            self.stack.append(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag not in self._BLOCKS:
            return
        if not self.stack or self.stack[-1] != tag:
            self.invalid = True
        elif self.stack:
            self.stack.pop()

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        pass


def _normalize_resource_url(value: str) -> str:
    # 与前端 String.trim 的边缘空白集合保持一致，不使用宿主 URL 作为 base。
    value = value.strip(
        " \t\n\r\f\v\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005"
        "\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
    )
    return "https:" + value if value.startswith("//") else value


def _is_local_resource(value: str) -> bool:
    return value.startswith("#") and "\\" not in value and not any(
        ord(char) <= 32 or ord(char) == 127 for char in value
    )


def _is_web_resource(value: str, *, image: bool = False) -> bool:
    # JS 的字符串长度按 UTF-16 code units 计数，HTTPS 图片也复用此上限。
    if (
        sum(2 if ord(char) > 0xFFFF else 1 for char in value) > 8192
        or "\\" in value
        or any(ord(char) <= 32 or ord(char) == 127 for char in value)
        or not re.match(r"^https?:", value, re.I)
    ):
        return False
    try:
        # 仅统一 HTTP(S) scheme 后的斜杠，覆盖无 base 的 https:host、https:/host。
        url = urlsplit(re.sub(r"^(https?):/*", r"\1://", value, count=1, flags=re.I))
        if not url.hostname or url.username or url.password:
            return False
        _ = url.port  # 读取属性时检查端口格式与范围。
        if re.search(r"[<>^|]", url.hostname):
            return False
    except ValueError:
        return False
    return url.scheme == "https" if image else url.scheme in {"http", "https"}


def _is_image_resource(value: str) -> bool:
    return value.lower().startswith(("data:", "blob:")) or _is_web_resource(value, image=True)


def _has_forbidden_css_resource(css: str) -> bool:
    source = re.sub(r"/\*[\s\S]*?\*/", "", css)
    if re.search(r"@import\b", source, re.I):
        return True
    for match in re.finditer(r"""url\(\s*(?:"([^"]*)"|'([^']*)'|([^)]*))\s*\)""", source, re.I):
        value = _normalize_resource_url(next(group for group in match.groups() if group is not None))
        if not _is_local_resource(value) and not _is_image_resource(value):
            return True
    return False


def _is_ascii_letter(ch: str) -> bool:
    return ("a" <= ch <= "z") or ("A" <= ch <= "Z")


def _is_js_ident_start(ch: str) -> bool:
    return _is_ascii_letter(ch) or ch in ("_", "$")


def _is_js_ident_part(ch: str) -> bool:
    return _is_js_ident_start(ch) or ("0" <= ch <= "9")


def _scan_js_regex_literal_end(source: str, start: int) -> int:
    i = start + 1
    n = len(source)
    in_class = False
    while i < n:
        ch = source[i]
        if ch in ("\n", "\r"):
            return -1
        if ch == "\\":
            if i + 1 >= n or source[i + 1] in ("\n", "\r"):
                return -1
            i += 2
            continue
        if in_class:
            if ch == "]":
                in_class = False
            i += 1
            continue
        if ch == "[":
            in_class = True
            i += 1
            continue
        if ch == "/":
            i += 1
            while i < n and _is_ascii_letter(source[i]):
                i += 1
            return i
        i += 1
    return -1


def _strip_js_non_executable(source: str) -> str:
    # 剥离注释、字符串、正则字面量与模板字面量纯文本，仅保留可执行代码与模板插值表达式。
    out: list[str] = []
    template_braces: list[int] = []
    in_template = False
    can_start_regex = True
    after_dot = False
    i = 0
    n = len(source)
    while i < n:
        ch = source[i]
        if in_template:
            if ch == "\\":
                i += 2
                continue
            if ch == "`":
                in_template = False
                can_start_regex = False
                after_dot = False
                out.append(" ")
                i += 1
                continue
            if ch == "$" and i + 1 < n and source[i + 1] == "{":
                template_braces.append(0)
                in_template = False
                can_start_regex = True
                after_dot = False
                out.append(" ")
                i += 2
                continue
            i += 1
            continue
        if ch in _JS_SPACES:
            out.append(ch)
            i += 1
            continue
        nxt = source[i + 1] if i + 1 < n else ""
        if ch == "/" and nxt == "/":
            out.append(" ")
            i += 2
            while i < n and source[i] not in ("\n", "\r"):
                i += 1
            continue
        if ch == "/" and nxt == "*":
            out.append(" ")
            i += 2
            while i < n and not (source[i] == "*" and i + 1 < n and source[i + 1] == "/"):
                i += 1
            if i < n:
                i += 2
            continue
        if ch == "/" and can_start_regex:
            regex_end = _scan_js_regex_literal_end(source, i)
            if regex_end != -1:
                out.append(" ")
                i = regex_end
                can_start_regex = False
                after_dot = False
                continue
        if ch in ("'", '"'):
            quote = ch
            out.append(" ")
            i += 1
            while i < n:
                cur = source[i]
                if cur == "\\":
                    if i + 2 < n and source[i + 1] == "\r" and source[i + 2] == "\n":
                        i += 3
                    else:
                        i += 2
                    continue
                if cur == quote:
                    i += 1
                    break
                if cur in ("\n", "\r"):
                    break
                i += 1
            can_start_regex = False
            after_dot = False
            continue
        if ch == "`":
            out.append(" ")
            in_template = True
            i += 1
            continue
        if template_braces:
            if ch == "{":
                template_braces[-1] += 1
            elif ch == "}":
                if template_braces[-1] == 0:
                    template_braces.pop()
                    in_template = True
                    out.append(" ")
                    i += 1
                    continue
                template_braces[-1] -= 1
        if _is_js_ident_start(ch):
            start = i
            i += 1
            while i < n and _is_js_ident_part(source[i]):
                i += 1
            word = source[start:i]
            out.append(word)
            can_start_regex = (not after_dot) and (word in _JS_REGEX_PREFIX_KEYWORDS)
            after_dot = False
            continue
        if (ch == "+" and nxt == "+") or (ch == "-" and nxt == "-"):
            out.append(ch)
            out.append(nxt)
            i += 2
            after_dot = False
            continue
        if ch == ".":
            out.append(ch)
            i += 1
            can_start_regex = False
            after_dot = True
            continue
        out.append(ch)
        can_start_regex = ch == "/" or ch in _JS_REGEX_PREFIX_PUNCT
        after_dot = False
        i += 1
    return "".join(out)


def _find_html_tag_end(html: str, start: int) -> int:
    i = start
    n = len(html)
    expect_attr_value = False
    while i < n:
        ch = html[i]
        if expect_attr_value and ch in ('"', "'"):
            end_quote = html.find(ch, i + 1)
            if end_quote == -1:
                return -1
            i = end_quote + 1
            expect_attr_value = False
            continue
        if ch == ">":
            return i
        if ch == "=":
            expect_attr_value = True
        elif ch not in _HTML_SPACES:
            expect_attr_value = False
        i += 1
    return -1


def _has_unclosed_critical_tag(html: str) -> bool:
    # 按 HTML 原始文本/RCDATA 语义顺序扫描，避免误计注释、textarea/title 或脚本字面量内的标签。
    i = 0
    n = len(html)
    while i < n:
        lt = html.find("<", i)
        if lt == -1:
            return False
        i = lt
        if html.startswith("<!--", i):
            comment_end = html.find("-->", i + 4)
            if comment_end == -1:
                return False
            i = comment_end + 3
            continue
        open_match = _RAW_OR_RCDATA_OPEN_RE.match(html, i)
        if open_match:
            tag = open_match.group(1).lower()
            close_re = _RAW_OR_RCDATA_CLOSE_RE.get(tag)
            if close_re is not None:
                is_critical = tag in ("script", "style")
                tag_end = _find_html_tag_end(html, open_match.end())
                if tag_end == -1:
                    return is_critical
                close_match = close_re.search(html, tag_end + 1)
                if close_match is None:
                    return is_critical
                i = close_match.end()
                continue
        if _CRITICAL_CLOSE_HERE_RE.match(html, i):
            return True
        tag_match = _HTML_OPEN_TAG_RE.match(html, i)
        if tag_match:
            tag_end = _find_html_tag_end(html, tag_match.end())
            if tag_end != -1:
                i = tag_end + 1
                continue
        i += 1
    return False


class _ResourceCheck(HTMLParser):
    _ATTRIBUTES = frozenset({"src", "href", "xlink:href", "action", "formaction", "poster"})

    def __init__(self) -> None:
        super().__init__()
        self.invalid = False
        self._text_tag: str | None = None
        self._text: list[str] = []

    def _check_attributes(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        # HTMLParser 已解码属性中的实体；重复属性采用浏览器保留的第一个值。
        for name, raw in dict(reversed(attrs)).items():
            if name == "style":
                self.invalid |= _has_forbidden_css_resource(raw or "")
            if name not in self._ATTRIBUTES:
                continue
            value = _normalize_resource_url(raw or "")
            if tag == "a" and name in {"href", "xlink:href"}:
                allowed = _is_local_resource(value) or _is_web_resource(value)
            elif (
                (tag == "img" and name == "src")
                or (tag == "image" and name in {"href", "xlink:href"})
                or name == "poster"
            ):
                allowed = _is_image_resource(value)
            else:
                allowed = _is_local_resource(value)
            self.invalid |= not allowed

    def _check_text(self) -> None:
        text = "".join(self._text)
        if self._text_tag == "style":
            self.invalid |= _has_forbidden_css_resource(text)
        elif self._text_tag == "script":
            self.invalid |= bool(_NETWORK_API_RE.search(_strip_js_non_executable(text)))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._check_attributes(tag, attrs)
        if tag in {"textarea", "title"}:
            # 标签内的标签字面量按文本处理，不参与资源检查。
            self.set_cdata_mode(tag)
        elif tag in {"script", "style"}:
            self._text_tag = tag
            self._text = []

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._check_attributes(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        if tag == self._text_tag:
            self._check_text()
            self._text_tag = None
            self._text = []

    def handle_data(self, data: str) -> None:
        if self._text_tag is not None:
            self._text.append(data)

    def close(self) -> None:
        super().close()
        # 未闭合 script/style 的尾部可能仍在 rawdata 中，EOF 时也要检查资源。
        if self._text_tag is not None and self.rawdata:
            self._text.append(self.rawdata)
        self._check_text()


def validate_interactive_html_fragment(html: str) -> tuple[StaticValidationIssue, ...]:
    issues: list[StaticValidationIssue] = []
    if not html.strip():
        issues.append(StaticValidationIssue("empty", "Card source is empty."))
    size = len(html.encode("utf-8"))
    if size > MAX_INTERACTIVE_HTML_BYTES:
        issues.append(StaticValidationIssue("too_large", f"Card is {size} bytes; limit is {MAX_INTERACTIVE_HTML_BYTES}."))
    source = _COMMENTS.sub("", html)
    if re.search(r"<!doctype\b|<(?:html|head|body|base)\b|<meta\b[^>]*http-equiv", source, re.I):
        issues.append(StaticValidationIssue("forbidden_wrapper", "Use inner HTML without document wrappers."))
    if re.search(r"<(?:iframe|object|embed|applet)\b", source, re.I):
        issues.append(StaticValidationIssue("forbidden_tag", "Embedded frames and plugins are not allowed."))
    resources = _ResourceCheck()
    resources.feed(html)
    resources.close()
    if resources.invalid:
        issues.append(StaticValidationIssue(
            "external_resource",
            "Only HTTP/HTTPS links and HTTPS, data: or blob: images are allowed; external scripts, styles and network APIs are blocked.",
        ))
    if _has_unclosed_critical_tag(html):
        issues.append(StaticValidationIssue("unclosed_critical_tag", "Close all script and style tags."))
    parser = _StructureCheck()
    parser.feed(html)
    parser.close()
    if parser.invalid or parser.stack:
        issues.append(StaticValidationIssue("unbalanced_structure", "Block tags are unbalanced."))
    return tuple(issues)


def parse_repair_response(response: str, source: str) -> tuple[str | None, str | None]:
    result: object = json.loads(response)
    if not isinstance(result, dict):
        raise ValueError("Repair response must be a JSON object.")
    data = cast(dict[str, object], result)
    if len(data) != 1:
        raise ValueError("Return exactly one of edits, html, or unrepairable.")
    if isinstance(reason := data.get("unrepairable"), str) and reason.strip():
        return None, reason
    if isinstance(html := data.get("html"), str):
        return html, None
    edits = data.get("edits")
    if not isinstance(edits, list) or not edits:
        raise ValueError("Repair response has no edits or HTML.")
    candidate = source
    for value in cast(list[object], edits):
        if not isinstance(value, dict):
            raise ValueError("Invalid edit.")
        edit = cast(dict[str, object], value)
        old, new = edit.get("old"), edit.get("new")
        if not isinstance(old, str) or not old or not isinstance(new, str) or candidate.count(old) != 1:
            raise ValueError("Each edit must uniquely match a nonempty exact source fragment.")
        candidate = candidate.replace(old, new, 1)
    return candidate, None


def repair_messages(
    source: str, *, content: str, error: str, prior: Sequence[Mapping[str, str]], block_index: int = 0,
) -> list[dict[str, Any]]:
    issues = validate_interactive_html_fragment(source)
    size = len(source.encode("utf-8"))
    scenarios: list[str] = []
    if size > MAX_INTERACTIVE_HTML_BYTES:
        excess = size - MAX_INTERACTIVE_HTML_BYTES
        scenarios.append(
            f"当前片段 {size} 字节，上限 {MAX_INTERACTIVE_HTML_BYTES} 字节，多出 {excess} 字节，"
            f"超过上限 {excess / MAX_INTERACTIVE_HTML_BYTES * 100:.2f}%。在原稿上至少减少 {excess} 字节。"
            "优先合并重复样式、精简冗余标签和脚本、复用宿主样式；保留全部可见数据、文字、图形和交互，"
            "不要删数据项、改成摘要或搬到外部资源。"
        )
    if not source.strip():
        scenarios.append("源码为空。仅根据同条回复的参考正文恢复卡片，不编造数值、选项或结论。信息不足时返回 unrepairable。")
    if any(issue.code not in {"empty", "too_large"} for issue in issues):
        scenarios.append("修正实际结构或禁用资源，保留主体内容；使用原稿数据和原生能力，不更换外链或猜补数据。")
    scenarios.append(
        "浏览器错误需检查触发操作依赖的元素和状态；不要删控件、吞异常、跳过初始化或放宽安全策略。"
        "空白或超时需恢复真实内容，不用占位文字、固定高度或伪造就绪信号通过检测；仅超时不能断言某行出错。"
    )
    reference = ""
    if not source.strip():
        # 只给当前卡片邻近正文，其他卡片源码和整段对话不进入修复上下文。
        blocks = extract_interactive_html_blocks(content)
        if 0 <= block_index < len(blocks):
            block = blocks[block_index]
            before = blocks[block_index - 1].end if block_index else 0
            after = blocks[block_index + 1].start if block_index + 1 < len(blocks) else len(content)
            reference = content[max(before, block.start - 2000):block.start] + content[block.end:min(after, block.end + 2000)]
    payload = {
        "scenarios": scenarios,
        "errors": [error, *[issue.message for issue in issues]],
        "prior_attempts": list(prior),
        "reference_text": reference,
        "source": source,
    }
    return [
        {"role": "system", "content": render_template("webui/interactive_ui_repair.md")},
        {"role": "user", "content": "请修复下方卡片。完整源码与现场诊断（JSON）：\n" + json.dumps(payload, ensure_ascii=False)},
    ]


class InteractiveUIRepairService:
    def __init__(
        self, *, session_manager: SessionManager | None, temporary_chats: WebUITemporaryChats,
        turn_runtime_resolver: Callable[[Session, Mapping[str, Any] | None], Awaitable[LLMRuntime | None]] | None = None,
        session_lock: Callable[[str], asyncio.Lock] | None = None,
    ) -> None:
        self._sessions = session_manager
        self._temporary = temporary_chats
        self._runtime = turn_runtime_resolver
        self._session_lock = session_lock

    async def repair_card(
        self, *, chat_id: str, owner: object, turn_id: str | None, node_id: str | None,
        block_index: int, source_hash: str, error_summary: str,
        prior_attempts: Sequence[Mapping[str, str]], mode: Literal["auto", "manual"], attempt: int,
    ) -> RepairResult:
        if not is_valid_webui_chat_id(chat_id) or not (turn_id or node_id):
            raise InteractiveUIError("Invalid card message location.")
        if self._sessions is None:
            raise InteractiveUIError("Session unavailable.", 503)
        session = await self._sessions.state.read(webui_session_key(chat_id))
        if not self._temporary.should_persist_transcript(chat_id) and not self._temporary.owns(owner, chat_id):
            raise InteractiveUIError("access_denied", 403)
        if session is None:
            raise InteractiveUIError("Session not found.", 404)
        node, _, content = assistant_text_target(session, node_id=node_id, turn_id=turn_id)
        record_id: str | None = None
        local_index = block_index
        if node is not None and session.conversation is not None:
            offset = 0
            for key in node.record_ids:
                record = session.conversation.record(key)
                if record.get("role") not in {"assistant", "delivery"} or record.get("tool_calls"):
                    continue
                text = message_text(record.get("content"))
                count = len(extract_interactive_html_blocks(text))
                if offset <= block_index < offset + count:
                    record_id, content, local_index = key, text, block_index - offset
                    break
                offset += count
        blocks = extract_interactive_html_blocks(content)
        if not 0 <= local_index < len(blocks) or hash_ui_html_block(blocks[local_index].html) != source_hash:
            raise ValueError("interactive_ui_block_mismatch")
        original = blocks[local_index].html
        runtime = await self._runtime(session, node.request_descriptor if node else None) if self._runtime else None
        if runtime is None:
            raise InteractiveUIError("model runtime unavailable", 503)
        source = original
        used = 0
        budget = 1 if mode == "manual" else MAX_AUTO_REPAIR_ATTEMPTS - attempt + 1
        prior = list(prior_attempts)
        issues = validate_interactive_html_fragment(source)
        failure: str | None = None
        for _ in range(budget):
            messages = repair_messages(source, content=content, error=error_summary, prior=prior, block_index=local_index)
            input_tokens, _ = estimate_prompt_tokens_chain(runtime.provider, runtime.model, messages, tools=None)
            if runtime.context_window_tokens and input_tokens + runtime.generation.max_tokens > runtime.context_window_tokens:
                failure = f"Complete card input exceeds model context window ({input_tokens} input tokens)."
                break
            used += 1
            try:
                response = await runtime.provider.chat_stream_with_retry(
                    messages, tools=None, model=runtime.model, max_tokens=runtime.generation.max_tokens,
                    temperature=0.2, reasoning_effort=None, retry_mode="standard",
                )
                candidate, failure = parse_repair_response(response.content or "", source)
            except (ValueError, TypeError) as exc:
                failure = str(exc)
                prior.append({"error": failure[:500]})
                continue
            except Exception:
                # Provider 错误可能携带请求头；只向客户端给出无凭证的诊断。
                failure = "Model repair request failed; the full source was not truncated."
                break
            if candidate is None:
                break
            source = candidate
            issues = validate_interactive_html_fragment(source)
            if issues:
                failure = "; ".join(issue.message for issue in issues)
                prior.append({"error": failure[:500]})
                continue
            # 独立模型调用不占主轮次锁；写回必须等主轮次提交草稿后进行。
            async with self._session_lock(session.key) if self._session_lock else nullcontext():
                _, updated = await self._sessions.state.replace_assistant_message_text(
                    session.key, expected_generation=session.generation, node_id=node_id,
                    turn_id=turn_id,
                    record_id=record_id,
                    transform=lambda current: replace_interactive_html_block(
                        current, block_index=local_index, expected_html=original, replacement_html=source,
                    ),
                )
            return RepairResult(source, updated, session.policy.persist, used, runtime.model)
        return RepairResult(None, None, session.policy.persist, used, runtime.model, issues, failure or "Repair failed.")
