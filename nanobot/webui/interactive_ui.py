"""聊天内 HTML 卡片的定位、静态检查与独立模型修复。"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass, field
from html import unescape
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
_SCRIPT_CLOSE_OPEN_RE = re.compile(r"</script(?=[ \t\n\f\r/>])", re.I | re.ASCII)
_SCRIPT_OPEN_IN_ESCAPED_RE = re.compile(r"<script(?=[ \t\n\f\r/>])", re.I | re.ASCII)
_HTML_OPEN_TAG_RE = re.compile(r"<[a-zA-Z][^ \t\n\f\r/>]*(?=[ \t\n\f\r/>])", re.ASCII)
_HTML_CLOSE_TAG_RE = re.compile(r"</([a-zA-Z][^ \t\n\f\r/>]*)(?=[ \t\n\f\r/>])", re.ASCII)
_HTML_RAW_RCDATA_TAGS = frozenset({
    "script", "style", "textarea", "title", "xmp", "iframe", "noembed", "noframes", "plaintext",
})
_HTML_VOID_TAGS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
})
_FOREIGN_BREAKOUT_TAGS = frozenset({
    "b", "big", "blockquote", "body", "br", "center", "code", "dd", "div", "dl", "dt", "em",
    "embed", "h1", "h2", "h3", "h4", "h5", "h6", "head", "hr", "i", "img", "li", "listing",
    "menu", "meta", "nobr", "ol", "p", "pre", "ruby", "s", "small", "span", "strong", "strike",
    "sub", "sup", "table", "tt", "u", "ul", "var",
})
_SVG_HTML_INTEGRATION_TAGS = frozenset({"foreignobject", "desc", "title"})
_MATHML_TEXT_INTEGRATION_TAGS = frozenset({"mi", "mo", "mn", "ms", "mtext"})
_RAW_OR_RCDATA_CLOSE_OPEN_RE = {
    tag: re.compile(rf"</{tag}(?=[ \t\n\f\r/>])", re.I | re.ASCII)
    for tag in ("style", "textarea", "title", "xmp", "iframe", "noembed", "noframes")
}
_JS_REGEX_PREFIX_KEYWORDS = frozenset({
    "return", "case", "default", "throw", "in", "instanceof", "typeof",
    "void", "delete", "new",
})
_JS_REGEX_PREFIX_PUNCT = frozenset("([,{;:?=!&|^~+-*%<>")
_HTML_SPACES = frozenset(" \t\n\f\r")
_JS_LINE_TERMINATORS = frozenset("\n\r\u2028\u2029")
_JS_SPACES = frozenset(
    " \t\n\f\r\v\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005"
    "\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
)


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


@dataclass
class _HtmlOpenElement:
    tag: str
    namespace: Literal["html", "svg", "math"]
    html_integration: bool = False
    math_text_integration: bool = False
    text_chunks: list[str] | None = None


class _HtmlContextTracker:
    # 按 HTML5 片段解析规则跟踪命名空间、集成点与外源内容 breakout 边界。
    def __init__(self, on_pop: Callable[[_HtmlOpenElement], None] | None = None) -> None:
        self._stack: list[_HtmlOpenElement] = []
        self._on_pop = on_pop

    @staticmethod
    def _is_integration_point(elem: _HtmlOpenElement) -> bool:
        return elem.html_integration or elem.math_text_integration

    def _pop_to(self, index: int) -> None:
        while len(self._stack) > index:
            elem = self._stack.pop()
            if self._on_pop is not None:
                self._on_pop(elem)

    def _pop_foreign_to_html_context(self) -> None:
        while self._stack and self._stack[-1].namespace != "html" and not self._is_integration_point(self._stack[-1]):
            self._pop_to(len(self._stack) - 1)

    def is_html_current(self) -> bool:
        return not self._stack or self._stack[-1].namespace == "html"

    def is_foreign_namespace_current(self) -> bool:
        return bool(self._stack) and self._stack[-1].namespace != "html"

    def is_html_start(self, tag: str, attrs: Mapping[str, str]) -> bool:
        if not self._stack:
            return True
        top = self._stack[-1]
        if top.namespace == "html":
            return True
        if top.math_text_integration and tag not in {"mglyph", "malignmark"}:
            return True
        if top.namespace == "math" and top.tag == "annotation-xml" and tag == "svg":
            return True
        if top.html_integration:
            return True
        if tag in _FOREIGN_BREAKOUT_TAGS or (
            tag == "font" and any(name in attrs for name in ("color", "face", "size"))
        ):
            self._pop_foreign_to_html_context()
            return True
        return False

    def enter_html_start(self, tag: str, self_closing: bool = False) -> None:
        if tag in {"svg", "math"}:
            if not self_closing:
                self._stack.append(_HtmlOpenElement(tag, "svg" if tag == "svg" else "math"))
            return
        if tag not in _HTML_VOID_TAGS:
            self._stack.append(_HtmlOpenElement(tag, "html"))

    def enter_foreign_start(self, tag: str, attrs: Mapping[str, str], self_closing: bool = False) -> None:
        if not self._stack or self_closing:
            return
        parent_ns = self._stack[-1].namespace
        namespace: Literal["html", "svg", "math"] = parent_ns
        html_integration = (
            (namespace == "svg" and tag in _SVG_HTML_INTEGRATION_TAGS)
            or (
                namespace == "math"
                and tag == "annotation-xml"
                and attrs.get("encoding", "").lower() in {"text/html", "application/xhtml+xml"}
            )
        )
        self._stack.append(_HtmlOpenElement(
            tag,
            namespace,
            html_integration=html_integration,
            math_text_integration=namespace == "math" and tag in _MATHML_TEXT_INTEGRATION_TAGS,
            text_chunks=[] if tag in {"script", "style"} else None,
        ))

    def end_element(self, tag: str) -> None:
        if self.is_foreign_namespace_current() and tag in {"p", "br"}:
            self._pop_foreign_to_html_context()
        if self._stack and self._stack[-1].namespace != "html":
            for index in range(len(self._stack) - 1, -1, -1):
                elem = self._stack[index]
                if elem.namespace == "html":
                    break
                if elem.tag == tag:
                    self._pop_to(index)
                    return
        for index in range(len(self._stack) - 1, -1, -1):
            if self._stack[index].tag == tag:
                self._pop_to(index)
                return

    def add_text(self, text: str) -> None:
        if text and self._stack and self._stack[-1].text_chunks is not None:
            self._stack[-1].text_chunks.append(text)

    def has_open_critical_element(self) -> bool:
        return any(elem.tag in {"script", "style"} for elem in self._stack)

    def finish(self) -> None:
        self._pop_to(0)


class _NamespaceAwareHtmlParser(HTMLParser):
    # Python HTMLParser 默认按标签名进入原始文本模式，这里以外源命名空间上下文为准决定是否允许。
    def __init__(self) -> None:
        super().__init__()
        self._html_context = _HtmlContextTracker()
        self._suppress_cdata = False

    def _track_start(self, tag: str, attrs: list[tuple[str, str | None]], *, self_closing: bool) -> None:
        attr_map: dict[str, str] = {}
        for name, value in reversed(attrs):
            attr_map[name] = value or ""
        if self._html_context.is_html_start(tag, attr_map):
            self._suppress_cdata = False
            self._html_context.enter_html_start(tag, self_closing)
        else:
            self._suppress_cdata = True
            self._html_context.enter_foreign_start(tag, attr_map, self_closing)

    def _track_end(self, tag: str) -> None:
        self._html_context.end_element(tag)
        self._suppress_cdata = False

    def set_cdata_mode(self, elem: str, *, escapable: bool = False) -> None:
        if not self._suppress_cdata:
            super().set_cdata_mode(elem, escapable=escapable)


class _StructureCheck(_NamespaceAwareHtmlParser):
    _BLOCKS = frozenset({"div", "section", "table", "svg", "details", "form", "script", "style"})

    def __init__(self) -> None:
        super().__init__()
        self.stack: list[str] = []
        self.invalid = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._track_start(tag, attrs, self_closing=False)
        if tag in {"textarea", "title"}:
            # RCDATA 标签内部文本不参与块级标签平衡检查。
            self.set_cdata_mode(tag)
        elif tag in self._BLOCKS:
            self.stack.append(tag)

    def handle_endtag(self, tag: str) -> None:
        self._track_end(tag)
        if tag not in self._BLOCKS:
            return
        if not self.stack or self.stack[-1] != tag:
            self.invalid = True
        elif self.stack:
            self.stack.pop()

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._track_start(tag, attrs, self_closing=True)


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


@dataclass
class _JsFrame:
    kind: Literal["root", "paren", "bracket", "brace", "template"]
    paren_role: Literal["expr", "stmt", "for", "block_stmt", "fn_stmt", "fn_expr"] = "expr"
    for_of_ok: bool = False
    fn_async: bool = False
    fn_gen: bool = False
    maybe_async_arrow: bool = False
    close_as_expr: bool = False
    is_stmt_scope: bool = False
    is_class_body: bool = False
    in_class_field_init: bool = False
    is_async: bool = False
    is_gen: bool = False
    outer_async: bool = False
    outer_gen: bool = False
    arrow_scopes: list[tuple[bool, bool, int]] = field(default_factory=list)
    method_async: bool = False
    method_gen: bool = False
    expect_method_paren: bool = False
    is_computed_member_name: bool = False
    ternary_depth: int = 0
    pending_classes: list[Literal["stmt", "expr"]] = field(default_factory=list)


def _is_asi_break(source: str, i: int, ch: str, nxt: str) -> bool:
    # 上一行以值结束时，判断下一行首 token 是否必然触发 ASI（不能延续前一条表达式）。
    if (ch == "+" and nxt == "+") or (ch == "-" and nxt == "-"):
        return True
    if ch == "." and nxt and "0" <= nxt <= "9":
        return True
    if ch in ".([`?:+-*/%=<>&|^,;])}":
        return False
    if _is_js_ident_start(ch):
        end = _scan_js_ident_end(source, i)
        return source[i:end] not in ("in", "instanceof")
    return True


def _is_ascii_letter(ch: str) -> bool:
    return ("a" <= ch <= "z") or ("A" <= ch <= "Z")


def _is_ascii_hex(ch: str) -> bool:
    return ("0" <= ch <= "9") or ("a" <= ch <= "f") or ("A" <= ch <= "F")


def _is_js_ident_start(ch: str) -> bool:
    return _is_ascii_letter(ch) or ch in ("_", "$") or (ord(ch) >= 0x80 and ch not in _JS_SPACES)


def _is_js_ident_part(ch: str) -> bool:
    return _is_js_ident_start(ch) or ("0" <= ch <= "9")


def _scan_js_unicode_escape(source: str, start: int) -> int:
    n = len(source)
    if start + 1 >= n or source[start] != "\\" or source[start + 1] != "u":
        return -1
    if start + 2 < n and source[start + 2] == "{":
        j = start + 3
        while j < n and _is_ascii_hex(source[j]):
            j += 1
        if j > start + 3 and j < n and source[j] == "}":
            return j + 1
        return -1
    if start + 6 <= n and all(_is_ascii_hex(source[k]) for k in range(start + 2, start + 6)):
        return start + 6
    return -1


def _scan_js_ident_end(source: str, start: int) -> int:
    n = len(source)
    if start >= n:
        return start
    if _is_js_ident_start(source[start]):
        i = start + 1
    else:
        esc_end = _scan_js_unicode_escape(source, start)
        if esc_end == -1:
            return start
        i = esc_end
    while i < n:
        if _is_js_ident_part(source[i]):
            i += 1
            continue
        esc_end = _scan_js_unicode_escape(source, i)
        if esc_end != -1:
            i = esc_end
            continue
        break
    return i


def _scan_js_number_end(source: str, start: int) -> int:
    n = len(source)
    i = start
    if source[i] == ".":
        i += 1
        while i < n and (("0" <= source[i] <= "9") or source[i] == "_"):
            i += 1
    else:
        if source[i] == "0" and i + 1 < n and source[i + 1] in ("x", "X", "b", "B", "o", "O"):
            i += 2
            while i < n and _is_js_ident_part(source[i]):
                i += 1
            return i
        while i < n and (("0" <= source[i] <= "9") or source[i] == "_"):
            i += 1
        if i < n and source[i] == ".":
            i += 1
            while i < n and (("0" <= source[i] <= "9") or source[i] == "_"):
                i += 1
    if i < n and source[i] in ("e", "E"):
        exp_i = i + 1
        if exp_i < n and source[exp_i] in ("+", "-"):
            exp_i += 1
        if exp_i < n and "0" <= source[exp_i] <= "9":
            i = exp_i + 1
            while i < n and (("0" <= source[i] <= "9") or source[i] == "_"):
                i += 1
    if i < n and source[i] == "n":
        i += 1
    return i


def _scan_js_regex_literal_end(source: str, start: int) -> int:
    i = start + 1
    n = len(source)
    in_class = False
    while i < n:
        ch = source[i]
        if ch in _JS_LINE_TERMINATORS:
            return -1
        if ch == "\\":
            if i + 1 >= n or source[i + 1] in _JS_LINE_TERMINATORS:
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


@dataclass
class _JsLexerState:
    in_template: bool = False
    can_start_regex: bool = True
    stmt_start: bool = True
    after_dot: bool = False
    prev_token: str = ""
    seen_newline: bool = False
    async_stmt_start: bool = False
    pending_fn_role: Literal["fn_stmt", "fn_expr"] | None = None
    pending_fn_async: bool = False
    pending_fn_gen: bool = False
    next_brace: tuple[bool, bool, bool, bool] | None = None
    arrow_async: bool = False


def _is_member_name_pos(top: _JsFrame, prev_token: str, same_line_async: bool) -> bool:
    return (
        top.kind == "brace"
        and not top.is_stmt_scope
        and not top.in_class_field_init
        and not top.pending_classes
        and (
            prev_token in ("member_start", "static", "gen_star", "accessor")
            or (same_line_async and top.method_async)
        )
    )


def _strip_js_non_executable(source: str) -> str:
    # 剥离注释、字符串、正则字面量与模板字面量纯文本，仅保留可执行代码与模板插值表达式。
    out: list[str] = []
    stack: list[_JsFrame] = [_JsFrame(kind="root", is_stmt_scope=True)]
    st = _JsLexerState()
    i = 0
    n = len(source)
    while i < n:
        ch = source[i]
        top = stack[-1]
        if st.in_template:
            if ch == "\\":
                i += 2
                continue
            if ch == "`":
                st.in_template = False
                st.can_start_regex = False
                st.stmt_start = False
                st.after_dot = False
                st.prev_token = "value_end"
                st.seen_newline = False
                out.append(" ")
                i += 1
                continue
            if ch == "$" and i + 1 < n and source[i + 1] == "{":
                cur_async, cur_gen = (
                    (top.arrow_scopes[-1][0], top.arrow_scopes[-1][1])
                    if top.arrow_scopes
                    else (top.is_async, top.is_gen)
                )
                stack.append(_JsFrame(
                    kind="template",
                    is_async=cur_async,
                    is_gen=cur_gen,
                ))
                st.in_template = False
                st.can_start_regex = True
                st.stmt_start = False
                st.after_dot = False
                st.prev_token = ""
                st.seen_newline = False
                st.pending_fn_role = None
                st.next_brace = None
                st.arrow_async = False
                out.append(" ")
                i += 2
                continue
            i += 1
            continue
        if ch in _JS_SPACES:
            if ch in _JS_LINE_TERMINATORS:
                st.seen_newline = True
            out.append(ch)
            i += 1
            continue
        nxt = source[i + 1] if i + 1 < n else ""
        if ch == "/" and nxt == "/":
            out.append(" ")
            i += 2
            while i < n and source[i] not in _JS_LINE_TERMINATORS:
                i += 1
            continue
        if ch == "/" and nxt == "*":
            out.append(" ")
            i += 2
            while i < n and not (source[i] == "*" and i + 1 < n and source[i + 1] == "/"):
                if source[i] in _JS_LINE_TERMINATORS:
                    st.seen_newline = True
                i += 1
            if i < n:
                i += 2
            continue
        if st.seen_newline and st.prev_token in ("return", "yield") and top.is_stmt_scope:
            top.arrow_scopes.clear()
            top.ternary_depth = 0
            st.stmt_start = True
            st.can_start_regex = True
            st.prev_token = ""
        if st.seen_newline and not st.can_start_regex:
            asi_break = _is_asi_break(source, i, ch, nxt)
            if asi_break and top.arrow_scopes:
                top.arrow_scopes.clear()
            if (
                asi_break
                and top.is_stmt_scope
                and not top.pending_classes
                and st.pending_fn_role is None
                and st.next_brace is None
                and st.prev_token not in ("if", "while", "for", "with", "switch", "catch", "decl", "extends")
            ):
                st.stmt_start = True
                st.can_start_regex = True
                st.prev_token = ""
                top.ternary_depth = 0
            if (
                top.is_class_body
                and not top.pending_classes
                and st.pending_fn_role is None
                and st.next_brace is None
                and (asi_break or (not top.in_class_field_init and ch in ("*", "[")))
            ):
                st.prev_token = "member_start"
                top.in_class_field_init = False
                top.method_async = False
                top.method_gen = False
                top.expect_method_paren = False
                top.ternary_depth = 0
        cur_async, cur_gen = (
            (top.arrow_scopes[-1][0], top.arrow_scopes[-1][1])
            if top.arrow_scopes
            else (top.is_async, top.is_gen)
        )
        if ch == "/" and st.can_start_regex:
            regex_end = _scan_js_regex_literal_end(source, i)
            if regex_end != -1:
                out.append(" ")
                i = regex_end
                top.expect_method_paren = False
                st.can_start_regex = False
                st.stmt_start = False
                st.after_dot = False
                st.prev_token = "value_end"
                st.seen_newline = False
                st.pending_fn_role = None
                st.next_brace = None
                st.arrow_async = False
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
            same_line_async = st.prev_token == "async" and not st.seen_newline
            in_member_container = top.kind == "brace" and not top.is_stmt_scope
            in_member_name = _is_member_name_pos(top, st.prev_token, same_line_async)
            if in_member_container and not in_member_name:
                top.method_async = False
                top.method_gen = False
            top.expect_method_paren = in_member_name
            st.can_start_regex = False
            st.stmt_start = False
            st.after_dot = False
            st.prev_token = "value_end"
            st.seen_newline = False
            st.pending_fn_role = None
            st.next_brace = None
            st.arrow_async = False
            continue
        if ch == "`":
            out.append(" ")
            st.in_template = True
            top.expect_method_paren = False
            st.seen_newline = False
            st.pending_fn_role = None
            st.next_brace = None
            st.arrow_async = False
            i += 1
            continue
        if ("0" <= ch <= "9") or (ch == "." and nxt != "" and "0" <= nxt <= "9"):
            start = i
            i = _scan_js_number_end(source, start)
            out.append(source[start:i])
            same_line_async = st.prev_token == "async" and not st.seen_newline
            in_member_container = top.kind == "brace" and not top.is_stmt_scope
            in_member_name = _is_member_name_pos(top, st.prev_token, same_line_async)
            if in_member_container and not in_member_name:
                top.method_async = False
                top.method_gen = False
            top.expect_method_paren = in_member_name
            st.can_start_regex = False
            st.stmt_start = False
            st.after_dot = False
            st.prev_token = "value_end"
            st.seen_newline = False
            st.pending_fn_role = None
            st.next_brace = None
            st.arrow_async = False
            continue
        if ch == "#" and i + 1 < n:
            priv_end = _scan_js_ident_end(source, i + 1)
            if priv_end > i + 1:
                start = i
                i = priv_end
                out.append(source[start:i])
                same_line_async = st.prev_token == "async" and not st.seen_newline
                st.seen_newline = False
                in_member_container = top.kind == "brace" and not top.is_stmt_scope
                in_member_name = _is_member_name_pos(top, st.prev_token, same_line_async)
                if in_member_container and not in_member_name:
                    top.method_async = False
                    top.method_gen = False
                top.expect_method_paren = in_member_name
                st.can_start_regex = False
                st.stmt_start = False
                st.after_dot = False
                st.prev_token = "ident"
                st.pending_fn_role = None
                st.next_brace = None
                st.arrow_async = False
                continue
        ident_end = _scan_js_ident_end(source, i)
        if ident_end > i:
            start = i
            i = ident_end
            word = source[start:i]
            out.append(word)
            same_line_async = st.prev_token == "async" and not st.seen_newline
            st.seen_newline = False
            if st.after_dot:
                top.expect_method_paren = False
                st.can_start_regex = False
                st.stmt_start = False
                st.after_dot = False
                st.prev_token = "ident"
                st.pending_fn_role = None
                st.next_brace = None
                st.arrow_async = False
                continue
            if st.pending_fn_role is not None:
                top.expect_method_paren = False
                st.can_start_regex = False
                st.stmt_start = False
                st.prev_token = "ident"
                st.next_brace = None
                st.arrow_async = False
                continue
            in_member_container = top.kind == "brace" and not top.is_stmt_scope
            in_member_name = _is_member_name_pos(top, st.prev_token, same_line_async)
            if in_member_name:
                if word == "async" and st.prev_token in ("member_start", "static"):
                    st.async_stmt_start = st.stmt_start
                    top.method_async = True
                    top.expect_method_paren = True
                    st.can_start_regex = False
                    st.stmt_start = False
                    st.prev_token = "async"
                    st.next_brace = None
                    st.arrow_async = False
                    continue
                if word == "static" and top.is_class_body and st.prev_token == "member_start":
                    top.expect_method_paren = True
                    st.can_start_regex = False
                    st.stmt_start = False
                    st.prev_token = "static"
                    st.next_brace = None
                    st.arrow_async = False
                    continue
                if word in ("get", "set") and st.prev_token in ("member_start", "static"):
                    top.expect_method_paren = True
                    st.can_start_regex = False
                    st.stmt_start = False
                    st.prev_token = "accessor"
                    st.next_brace = None
                    st.arrow_async = False
                    continue
                # 对象/类成员名允许任意 IdentifierName（含 if/catch/switch/function 等保留字）。
                top.expect_method_paren = True
                st.can_start_regex = False
                st.stmt_start = False
                st.prev_token = "ident"
                st.next_brace = None
                st.arrow_async = False
                continue
            top.expect_method_paren = False
            if word == "async":
                st.async_stmt_start = st.stmt_start
                st.can_start_regex = False
                st.stmt_start = False
                st.prev_token = "async"
                st.next_brace = None
                st.arrow_async = False
            elif word == "function":
                is_async_fn = same_line_async
                fn_is_stmt = st.async_stmt_start if is_async_fn else st.stmt_start
                st.pending_fn_role = "fn_stmt" if fn_is_stmt else "fn_expr"
                st.pending_fn_async = is_async_fn
                st.pending_fn_gen = False
                top.method_async = False
                top.method_gen = False
                st.can_start_regex = False
                st.stmt_start = False
                st.prev_token = ""
                st.next_brace = None
                st.arrow_async = False
            elif word == "class":
                top.pending_classes.append("stmt" if st.stmt_start else "expr")
                top.method_async = False
                top.method_gen = False
                st.can_start_regex = False
                st.stmt_start = False
                st.prev_token = ""
                st.next_brace = None
                st.arrow_async = False
            elif word == "extends":
                st.can_start_regex = True
                st.stmt_start = False
                st.prev_token = "extends"
                st.next_brace = None
                st.arrow_async = False
            elif word in ("if", "while", "for", "with", "switch"):
                st.can_start_regex = False
                st.stmt_start = False
                st.prev_token = word
                st.next_brace = None
                st.arrow_async = False
            elif word == "catch":
                st.can_start_regex = False
                st.stmt_start = True
                st.prev_token = "catch"
                st.next_brace = None
                st.arrow_async = False
            elif word in ("try", "finally"):
                st.can_start_regex = False
                st.stmt_start = True
                st.prev_token = ""
                st.next_brace = None
                st.arrow_async = False
            elif word in ("do", "else"):
                st.can_start_regex = True
                st.stmt_start = True
                st.prev_token = ""
                st.next_brace = None
                st.arrow_async = False
            elif word == "return":
                st.can_start_regex = True
                st.stmt_start = False
                st.prev_token = "return"
                st.next_brace = None
                st.arrow_async = False
            elif word in _JS_REGEX_PREFIX_KEYWORDS:
                st.can_start_regex = True
                st.stmt_start = False
                st.prev_token = ""
                st.next_brace = None
                st.arrow_async = False
            elif word in ("const", "let", "var"):
                st.can_start_regex = False
                st.stmt_start = False
                st.prev_token = "decl"
                st.next_brace = None
                st.arrow_async = False
            elif word == "of":
                is_for_of = (
                    top.kind == "paren"
                    and top.paren_role == "for"
                    and top.for_of_ok
                    and st.prev_token in ("ident", "value_end")
                )
                st.can_start_regex = is_for_of
                st.stmt_start = False
                st.prev_token = "" if is_for_of else "ident"
                st.next_brace = None
                st.arrow_async = False
            elif word == "await":
                if st.prev_token == "for":
                    st.can_start_regex = False
                    st.stmt_start = False
                    st.prev_token = "for"
                else:
                    st.can_start_regex = cur_async
                    st.stmt_start = False
                    st.prev_token = "" if cur_async else "ident"
                st.next_brace = None
                st.arrow_async = False
            elif word == "yield":
                st.can_start_regex = cur_gen
                st.stmt_start = False
                st.prev_token = "yield" if cur_gen else "ident"
                st.next_brace = None
                st.arrow_async = False
            else:
                if in_member_container and not same_line_async and not top.method_gen:
                    top.method_async = False
                st.can_start_regex = False
                st.stmt_start = False
                st.prev_token = "ident"
                st.next_brace = None
                st.arrow_async = same_line_async
            continue
        if ch == "=" and nxt == ">":
            out.append("=>")
            i += 2
            top.expect_method_paren = False
            st.can_start_regex = True
            st.stmt_start = False
            st.after_dot = False
            st.prev_token = "arrow"
            st.seen_newline = False
            st.pending_fn_role = None
            st.next_brace = (False, True, st.arrow_async, False)
            top.arrow_scopes.append((st.arrow_async, False, top.ternary_depth))
            st.arrow_async = False
            continue
        if (ch == "+" and nxt == "+") or (ch == "-" and nxt == "-"):
            out.append(ch)
            out.append(nxt)
            i += 2
            top.expect_method_paren = False
            st.stmt_start = False
            st.after_dot = False
            st.prev_token = ""
            st.seen_newline = False
            st.pending_fn_role = None
            st.next_brace = None
            st.arrow_async = False
            continue
        if ch == "?" and nxt == "?":
            out.append("??")
            i += 2
            top.expect_method_paren = False
            st.can_start_regex = True
            st.stmt_start = False
            st.after_dot = False
            st.prev_token = ""
            st.seen_newline = False
            st.pending_fn_role = None
            st.next_brace = None
            st.arrow_async = False
            continue
        if ch == "?" and nxt == "." and not (i + 2 < n and "0" <= source[i + 2] <= "9"):
            out.append("?.")
            i += 2
            top.expect_method_paren = False
            st.can_start_regex = False
            st.stmt_start = False
            st.after_dot = True
            st.prev_token = ""
            st.seen_newline = False
            st.pending_fn_role = None
            st.next_brace = None
            st.arrow_async = False
            continue
        if ch == "(":
            out.append("(")
            i += 1
            fn_async = False
            fn_gen = False
            maybe_async_arrow = False
            param_async = cur_async
            param_gen = cur_gen
            if st.pending_fn_role is not None:
                paren_role: Literal["expr", "stmt", "for", "block_stmt", "fn_stmt", "fn_expr"] = st.pending_fn_role
                fn_async = st.pending_fn_async
                fn_gen = st.pending_fn_gen
                param_async = fn_async
                param_gen = fn_gen
                top.expect_method_paren = False
            elif top.kind == "brace" and not top.is_stmt_scope and top.expect_method_paren:
                paren_role = "fn_stmt"
                if st.prev_token != "async":
                    fn_async = top.method_async
                    fn_gen = top.method_gen
                param_async = fn_async
                param_gen = fn_gen
                top.method_async = False
                top.method_gen = False
                top.expect_method_paren = False
            elif st.prev_token in ("if", "while", "with"):
                paren_role = "stmt"
                top.expect_method_paren = False
            elif st.prev_token == "for":
                paren_role = "for"
                top.expect_method_paren = False
            elif st.prev_token in ("switch", "catch"):
                paren_role = "block_stmt"
                top.expect_method_paren = False
            else:
                paren_role = "expr"
                if st.prev_token == "async":
                    maybe_async_arrow = not st.seen_newline
                top.method_async = False
                top.method_gen = False
                top.expect_method_paren = False
            stack.append(_JsFrame(
                kind="paren",
                paren_role=paren_role,
                for_of_ok=paren_role == "for",
                fn_async=fn_async,
                fn_gen=fn_gen,
                maybe_async_arrow=maybe_async_arrow,
                is_async=param_async,
                is_gen=param_gen,
            ))
            st.can_start_regex = True
            st.stmt_start = False
            st.after_dot = False
            st.prev_token = ""
            st.seen_newline = False
            st.pending_fn_role = None
            st.next_brace = None
            st.arrow_async = False
            continue
        if ch == ")":
            out.append(")")
            i += 1
            if len(stack) > 1 and stack[-1].kind == "paren":
                closed = stack.pop()
                parent = stack[-1]
                parent_async, parent_gen = (
                    (parent.arrow_scopes[-1][0], parent.arrow_scopes[-1][1])
                    if parent.arrow_scopes
                    else (parent.is_async, parent.is_gen)
                )
                if closed.paren_role in ("stmt", "for"):
                    st.can_start_regex = True
                    st.stmt_start = True
                    st.prev_token = ""
                    st.next_brace = None
                    st.arrow_async = False
                elif closed.paren_role == "block_stmt":
                    st.can_start_regex = False
                    st.stmt_start = False
                    st.prev_token = ""
                    st.next_brace = (False, True, parent_async, parent_gen)
                    st.arrow_async = False
                elif closed.paren_role == "fn_stmt":
                    st.can_start_regex = False
                    st.stmt_start = False
                    st.prev_token = ""
                    st.next_brace = (False, True, closed.fn_async, closed.fn_gen)
                    st.arrow_async = False
                elif closed.paren_role == "fn_expr":
                    st.can_start_regex = False
                    st.stmt_start = False
                    st.prev_token = ""
                    st.next_brace = (True, True, closed.fn_async, closed.fn_gen)
                    st.arrow_async = False
                else:
                    st.can_start_regex = False
                    st.stmt_start = False
                    st.prev_token = "value_end"
                    st.next_brace = None
                    st.arrow_async = closed.maybe_async_arrow
            else:
                st.can_start_regex = False
                st.stmt_start = False
                st.prev_token = "value_end"
                st.next_brace = None
                st.arrow_async = False
            st.after_dot = False
            st.seen_newline = False
            st.pending_fn_role = None
            continue
        if ch == "[":
            out.append("[")
            i += 1
            same_line_async = st.prev_token == "async" and not st.seen_newline
            if top.kind == "brace" and not top.is_stmt_scope and st.prev_token == "async" and st.seen_newline:
                top.method_async = False
            is_computed_member_name = _is_member_name_pos(top, st.prev_token, same_line_async)
            top.expect_method_paren = False
            bracket_async = top.outer_async if (is_computed_member_name and top.is_class_body) else cur_async
            bracket_gen = top.outer_gen if (is_computed_member_name and top.is_class_body) else cur_gen
            stack.append(_JsFrame(
                kind="bracket",
                is_computed_member_name=is_computed_member_name,
                is_async=bracket_async,
                is_gen=bracket_gen,
            ))
            st.can_start_regex = True
            st.stmt_start = False
            st.after_dot = False
            st.prev_token = ""
            st.seen_newline = False
            st.pending_fn_role = None
            st.next_brace = None
            st.arrow_async = False
            continue
        if ch == "]":
            out.append("]")
            i += 1
            if len(stack) > 1 and stack[-1].kind == "bracket":
                closed = stack.pop()
                if closed.is_computed_member_name:
                    stack[-1].expect_method_paren = True
            st.can_start_regex = False
            st.stmt_start = False
            st.after_dot = False
            st.prev_token = "value_end"
            st.seen_newline = False
            st.pending_fn_role = None
            st.next_brace = None
            st.arrow_async = False
            continue
        if ch == "{":
            out.append("{")
            i += 1
            top.expect_method_paren = False
            is_class_body = False
            if st.next_brace is not None:
                close_as_expr, is_stmt_scope, fn_async, fn_gen = st.next_brace
                if st.prev_token == "arrow" and top.arrow_scopes:
                    top.arrow_scopes.pop()
            elif top.pending_classes and not st.can_start_regex and st.prev_token != "extends":
                close_as_expr = top.pending_classes.pop() == "expr"
                is_stmt_scope = False
                is_class_body = True
                fn_async = False
                fn_gen = False
            elif st.prev_token == "decl":
                close_as_expr = True
                is_stmt_scope = False
                fn_async = cur_async
                fn_gen = cur_gen
            elif st.stmt_start or not st.can_start_regex:
                close_as_expr = False
                is_stmt_scope = True
                fn_async = cur_async
                fn_gen = cur_gen
            else:
                close_as_expr = True
                is_stmt_scope = False
                fn_async = cur_async
                fn_gen = cur_gen
            stack.append(_JsFrame(
                kind="brace",
                close_as_expr=close_as_expr,
                is_stmt_scope=is_stmt_scope,
                is_class_body=is_class_body,
                is_async=fn_async,
                is_gen=fn_gen,
                outer_async=cur_async if is_class_body else False,
                outer_gen=cur_gen if is_class_body else False,
            ))
            st.can_start_regex = True
            st.stmt_start = is_stmt_scope
            st.after_dot = False
            st.prev_token = "" if is_stmt_scope else "member_start"
            st.seen_newline = False
            st.pending_fn_role = None
            st.next_brace = None
            st.arrow_async = False
            continue
        if ch == "}":
            if len(stack) > 1 and stack[-1].kind == "template":
                stack.pop()
                st.in_template = True
                st.seen_newline = False
                st.pending_fn_role = None
                st.next_brace = None
                st.arrow_async = False
                out.append(" ")
                i += 1
                continue
            out.append("}")
            i += 1
            if len(stack) > 1 and stack[-1].kind == "brace":
                closed = stack.pop()
                parent = stack[-1]
                parent.expect_method_paren = False
                st.can_start_regex = not closed.close_as_expr
                st.stmt_start = not closed.close_as_expr
                if parent.kind == "brace" and not parent.is_stmt_scope and not closed.close_as_expr:
                    st.prev_token = "member_start"
                    parent.in_class_field_init = False
                    parent.method_async = False
                    parent.method_gen = False
                else:
                    st.prev_token = "value_end" if closed.close_as_expr else ""
            else:
                st.can_start_regex = False
                st.stmt_start = False
                st.prev_token = ""
            st.after_dot = False
            st.seen_newline = False
            st.pending_fn_role = None
            st.next_brace = None
            st.arrow_async = False
            continue
        if ch == "*":
            out.append("*")
            i += 1
            top.expect_method_paren = False
            if st.pending_fn_role is not None:
                st.pending_fn_gen = True
                st.after_dot = False
                st.seen_newline = False
                continue
            if top.kind == "brace" and not top.is_stmt_scope and (
                st.prev_token in ("member_start", "static") or (st.prev_token == "async" and not st.seen_newline)
            ):
                top.method_gen = True
                st.can_start_regex = False
                st.stmt_start = False
                st.after_dot = False
                st.prev_token = "gen_star"
                st.seen_newline = False
                st.next_brace = None
                st.arrow_async = False
                continue
            st.can_start_regex = True
            st.stmt_start = False
            st.after_dot = False
            st.prev_token = ""
            st.seen_newline = False
            st.next_brace = None
            st.arrow_async = False
            continue
        if ch == "." and nxt == "." and i + 2 < n and source[i + 2] == ".":
            out.append("...")
            i += 3
            top.expect_method_paren = False
            st.can_start_regex = True
            st.stmt_start = False
            st.after_dot = False
            st.prev_token = ""
            st.seen_newline = False
            st.pending_fn_role = None
            st.next_brace = None
            st.arrow_async = False
            continue
        if ch == ".":
            out.append(".")
            i += 1
            top.expect_method_paren = False
            st.can_start_regex = False
            st.stmt_start = False
            st.after_dot = True
            st.prev_token = ""
            st.seen_newline = False
            st.pending_fn_role = None
            st.next_brace = None
            st.arrow_async = False
            continue
        if ch == ";":
            out.append(";")
            i += 1
            if top.kind == "paren" and top.paren_role == "for":
                top.for_of_ok = False
            top.ternary_depth = 0
            top.pending_classes.clear()
            top.arrow_scopes.clear()
            top.in_class_field_init = False
            top.method_async = False
            top.method_gen = False
            top.expect_method_paren = False
            st.can_start_regex = True
            st.stmt_start = True
            st.after_dot = False
            st.prev_token = "member_start" if (top.kind == "brace" and not top.is_stmt_scope) else ""
            st.seen_newline = False
            st.pending_fn_role = None
            st.next_brace = None
            st.arrow_async = False
            continue
        if ch == ",":
            out.append(",")
            i += 1
            top.arrow_scopes.clear()
            top.method_async = False
            top.method_gen = False
            top.expect_method_paren = False
            st.can_start_regex = True
            st.stmt_start = False
            st.after_dot = False
            st.prev_token = "member_start" if (top.kind == "brace" and not top.is_stmt_scope) else ""
            st.seen_newline = False
            st.pending_fn_role = None
            st.next_brace = None
            st.arrow_async = False
            continue
        if ch == "?":
            out.append("?")
            i += 1
            top.ternary_depth += 1
            top.expect_method_paren = False
            st.can_start_regex = True
            st.stmt_start = False
            st.after_dot = False
            st.prev_token = ""
            st.seen_newline = False
            st.pending_fn_role = None
            st.next_brace = None
            st.arrow_async = False
            continue
        if ch == ":":
            out.append(":")
            i += 1
            if top.ternary_depth > 0:
                top.ternary_depth -= 1
                st.stmt_start = False
                while top.arrow_scopes and top.ternary_depth < top.arrow_scopes[-1][2]:
                    top.arrow_scopes.pop()
            else:
                st.stmt_start = top.is_stmt_scope
                top.arrow_scopes.clear()
            top.method_async = False
            top.method_gen = False
            top.expect_method_paren = False
            st.can_start_regex = True
            st.after_dot = False
            st.prev_token = ""
            st.seen_newline = False
            st.pending_fn_role = None
            st.next_brace = None
            st.arrow_async = False
            continue
        if ch == "=":
            out.append("=")
            i += 1
            if top.kind == "paren" and top.paren_role == "for":
                top.for_of_ok = False
            if top.is_class_body:
                top.in_class_field_init = True
            top.method_async = False
            top.method_gen = False
            top.expect_method_paren = False
            st.can_start_regex = True
            st.stmt_start = False
            st.after_dot = False
            st.prev_token = ""
            st.seen_newline = False
            st.pending_fn_role = None
            st.next_brace = None
            st.arrow_async = False
            continue
        out.append(ch)
        top.expect_method_paren = False
        st.can_start_regex = ch == "/" or ch in _JS_REGEX_PREFIX_PUNCT
        st.stmt_start = False
        st.after_dot = False
        st.prev_token = ""
        st.seen_newline = False
        st.pending_fn_role = None
        st.next_brace = None
        st.arrow_async = False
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


def _parse_html_tag_syntax(html: str, start: int, end: int) -> tuple[dict[str, str], bool]:
    # 解析开始标签属性与自闭合标记，用于命名空间与集成点判定。
    attrs: dict[str, str] = {}
    self_closing = False
    i = start
    while i < end:
        ch = html[i]
        if ch in _HTML_SPACES:
            i += 1
            continue
        if ch == ">":
            break
        if ch == "/":
            if i + 1 == end:
                self_closing = True
            i += 1
            continue
        name_start = i
        while i < end and html[i] not in _HTML_SPACES and html[i] not in "/=>":
            i += 1
        name = html[name_start:i].lower()
        if not name:
            i += 1
            continue
        while i < end and html[i] in _HTML_SPACES:
            i += 1
        value = ""
        if i < end and html[i] == "=":
            i += 1
            while i < end and html[i] in _HTML_SPACES:
                i += 1
            if i < end and html[i] in ('"', "'"):
                quote = html[i]
                i += 1
                value_start = i
                while i < end and html[i] != quote:
                    i += 1
                value = html[value_start:i]
                if i < end:
                    i += 1
            else:
                value_start = i
                while i < end and html[i] not in _HTML_SPACES and html[i] != ">":
                    i += 1
                value = html[value_start:i]
        if name not in attrs:
            attrs[name] = unescape(value)
    return attrs, self_closing


def _find_script_end(html: str, content_start: int) -> tuple[int, int] | None:
    # 按 WHATWG HTML5 script data / escaped / double-escaped 状态机定位真正的 </script>。
    state = 0  # 0: DATA, 1: ESCAPED, 2: DOUBLE_ESCAPED
    dashes = 0
    i = content_start
    n = len(html)
    while i < n:
        ch = html[i]
        if state == 0:
            if html.startswith("<!--", i):
                state = 1
                dashes = 2
                i += 4
                continue
            if _SCRIPT_CLOSE_OPEN_RE.match(html, i):
                tag_end = _find_html_tag_end(html, i + 8)
                if tag_end == -1:
                    return None
                return i, tag_end + 1
            i += 1
            continue
        if ch == "-":
            dashes = min(dashes + 1, 2)
            i += 1
            continue
        if ch == ">" and dashes >= 2:
            state = 0
            dashes = 0
            i += 1
            continue
        dashes = 0
        if state == 1:
            if _SCRIPT_CLOSE_OPEN_RE.match(html, i):
                tag_end = _find_html_tag_end(html, i + 8)
                if tag_end == -1:
                    return None
                return i, tag_end + 1
            if _SCRIPT_OPEN_IN_ESCAPED_RE.match(html, i):
                state = 2
                i += 8
                continue
        else:
            if _SCRIPT_CLOSE_OPEN_RE.match(html, i):
                state = 1
                i += 9
                continue
        i += 1
    return None


def _find_html_comment_end(html: str, start: int) -> int:
    # 按 HTML5 注释规则定位结束位置（支持 <!-->、<!--->、-->、--!>），未闭合返回 -1。
    n = len(html)
    i = start + 4
    if i < n and html[i] == ">":
        return i + 1
    if i + 1 < n and html[i] == "-" and html[i + 1] == ">":
        return i + 2
    dashes = 0
    bang = False
    while i < n:
        ch = html[i]
        if bang:
            if ch == ">":
                return i + 1
            if ch == "-":
                dashes = 1
                bang = False
            else:
                dashes = 0
                bang = False
        elif ch == "-":
            dashes = min(dashes + 1, 2)
        elif ch == ">" and dashes >= 2:
            return i + 1
        elif ch == "!" and dashes >= 2:
            bang = True
        else:
            dashes = 0
        i += 1
    return -1


def _scan_html_scripts(html: str) -> tuple[str, list[str], list[str], bool]:
    # 按 HTML5 命名空间、原始文本/RCDATA 与集成点语义顺序扫描：检查关键标签闭合，提取真实脚本体与样式文本供后续检查复用。
    parts: list[str] = []
    scripts: list[str] = []
    styles: list[str] = []
    has_unclosed_critical = False

    def flush_text(elem: _HtmlOpenElement) -> None:
        if elem.text_chunks is None:
            return
        if elem.tag == "script":
            scripts.append("".join(elem.text_chunks))
        elif elem.tag == "style":
            styles.append("".join(elem.text_chunks))

    tracker = _HtmlContextTracker(flush_text)
    i = 0
    n = len(html)
    while i < n:
        lt = html.find("<", i)
        if lt == -1:
            text = html[i:]
            parts.append(text)
            tracker.add_text(text)
            break
        if lt > i:
            text = html[i:lt]
            parts.append(text)
            tracker.add_text(text)
        i = lt
        if html.startswith("<!--", i):
            comment_end = _find_html_comment_end(html, i)
            if comment_end == -1:
                parts.append(html[i:])
                break
            parts.append(html[i:comment_end])
            i = comment_end
            continue
        if tracker.is_foreign_namespace_current() and html.startswith("<![CDATA[", i):
            cdata_end = html.find("]]>", i + 9)
            if cdata_end == -1:
                parts.append(html[i:])
                tracker.add_text(html[i + 9 :])
                break
            parts.append(html[i : cdata_end + 3])
            tracker.add_text(html[i + 9 : cdata_end])
            i = cdata_end + 3
            continue
        if i + 1 < n and html[i + 1] == "!":
            # 跳过 DOCTYPE 或 HTML5 bogus comment（如 <!<script>...>），直到最近的 '>'。
            gt = html.find(">", i + 2)
            if gt == -1:
                parts.append(html[i:])
                break
            parts.append(html[i : gt + 1])
            i = gt + 1
            continue
        close_match = _HTML_CLOSE_TAG_RE.match(html, i)
        if close_match:
            tag = close_match.group(1).lower()
            tag_end = _find_html_tag_end(html, close_match.end())
            if tag_end != -1:
                if tag in {"script", "style"} and tracker.is_html_current():
                    has_unclosed_critical = True
                tracker.end_element(tag)
                parts.append(html[i : tag_end + 1])
                i = tag_end + 1
                continue
        open_match = _HTML_OPEN_TAG_RE.match(html, i)
        if open_match:
            tag = html[i + 1 : open_match.end()].lower()
            tag_end = _find_html_tag_end(html, open_match.end())
            if tag_end == -1:
                if tag in _HTML_RAW_RCDATA_TAGS and tracker.is_html_start(tag, {}):
                    if tag in {"script", "style"}:
                        has_unclosed_critical = True
                    parts.append(html[i:])
                    break
            if tag_end != -1:
                attrs, self_closing = _parse_html_tag_syntax(html, open_match.end(), tag_end)
                if tracker.is_html_start(tag, attrs):
                    if tag in _HTML_RAW_RCDATA_TAGS:
                        # HTML 命名空间下原始文本/RCDATA 标签忽略自闭合标记，清洗时归一化为普通开始标签。
                        open_tag_text = html[i : tag_end - 1] + ">" if self_closing else html[i : tag_end + 1]
                        if tag == "script":
                            script_end = _find_script_end(html, tag_end + 1)
                            parts.append(open_tag_text)
                            if script_end is None:
                                has_unclosed_critical = True
                                scripts.append(html[tag_end + 1 :])
                                break
                            close_start, close_end = script_end
                            scripts.append(html[tag_end + 1 : close_start])
                            parts.append("</script>")
                            i = close_end
                            continue
                        if tag == "plaintext":
                            parts.append(open_tag_text)
                            break
                        close_re = _RAW_OR_RCDATA_CLOSE_OPEN_RE.get(tag)
                        if close_re is not None:
                            is_critical = tag == "style"
                            close_match_raw = close_re.search(html, tag_end + 1)
                            if close_match_raw is None:
                                if is_critical:
                                    has_unclosed_critical = True
                                    parts.append(open_tag_text)
                                    parts.append(html[tag_end + 1 :])
                                    styles.append(html[tag_end + 1 :])
                                else:
                                    parts.append(open_tag_text)
                                break
                            close_tag_end = _find_html_tag_end(html, close_match_raw.end())
                            if close_tag_end == -1:
                                if is_critical:
                                    has_unclosed_critical = True
                                    parts.append(open_tag_text)
                                    parts.append(html[tag_end + 1 :])
                                    styles.append(html[tag_end + 1 :])
                                else:
                                    parts.append(open_tag_text)
                                break
                            if is_critical:
                                style_text = html[tag_end + 1 : close_match_raw.start()]
                                styles.append(style_text)
                                parts.append(open_tag_text)
                                parts.append(style_text)
                                parts.append("</style>")
                            else:
                                parts.append(open_tag_text)
                                parts.append(f"</{tag}>")
                            i = close_tag_end + 1
                            continue
                    tracker.enter_html_start(tag, self_closing)
                    parts.append(html[i : tag_end + 1])
                    i = tag_end + 1
                    continue
                tracker.enter_foreign_start(tag, attrs, self_closing)
                parts.append(html[i : tag_end + 1])
                i = tag_end + 1
                continue
        parts.append("<")
        i += 1
    if tracker.has_open_critical_element():
        has_unclosed_critical = True
    tracker.finish()
    return "".join(parts), scripts, styles, has_unclosed_critical


class _ResourceCheck(_NamespaceAwareHtmlParser):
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
        if self._text_tag == "style":
            self.invalid |= _has_forbidden_css_resource("".join(self._text))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._track_start(tag, attrs, self_closing=False)
        self._check_attributes(tag, attrs)
        if tag in {"textarea", "title"}:
            # 标签内的标签字面量按文本处理，不参与资源检查。
            self.set_cdata_mode(tag)
        elif tag == "style":
            self._text_tag = tag
            self._text = []

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._track_start(tag, attrs, self_closing=True)
        self._check_attributes(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        self._track_end(tag)
        if tag == self._text_tag:
            self._check_text()
            self._text_tag = None
            self._text = []

    def handle_data(self, data: str) -> None:
        if self._text_tag is not None:
            self._text.append(data)

    def close(self) -> None:
        super().close()
        # 未闭合 style 的尾部可能仍在 rawdata 中，EOF 时也要检查资源。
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
    sanitized_html, scripts, styles, has_unclosed_critical = _scan_html_scripts(html)
    resources = _ResourceCheck()
    resources.feed(sanitized_html)
    resources.close()
    has_forbidden_script = any(
        _NETWORK_API_RE.search(_strip_js_non_executable(script)) for script in scripts
    )
    has_forbidden_style = any(_has_forbidden_css_resource(style) for style in styles)
    if resources.invalid or has_forbidden_script or has_forbidden_style:
        issues.append(StaticValidationIssue(
            "external_resource",
            "Only HTTP/HTTPS links and HTTPS, data: or blob: images are allowed; external scripts, styles and network APIs are blocked.",
        ))
    if has_unclosed_critical:
        issues.append(StaticValidationIssue("unclosed_critical_tag", "Close all script and style tags."))
    parser = _StructureCheck()
    parser.feed(sanitized_html)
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
