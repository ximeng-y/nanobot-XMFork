import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from nanobot.agent.model_runtime import ModelRuntimeResolver
from nanobot.bus.queue import MessageBus
from nanobot.channels.websocket.runtime import WebSocketConfig
from nanobot.cli.gateway_runtime import _resolve_webui_card_runtime
from nanobot.config.schema import Config
from nanobot.providers.base import GenerationSettings, LLMProvider, LLMResponse
from nanobot.providers.factory import ProviderSnapshot
from nanobot.session.conversation import SummaryCheckpoint
from nanobot.session.display_history import HistoryFact, HistoryKind
from nanobot.session.manager import SessionManager
from nanobot.utils.llm_runtime import LLMRuntime
from nanobot.webui.client_contract import INTERACTIVE_UI_REPAIR_CAPABILITY, webui_contract
from nanobot.webui.gateway_services import build_gateway_services
from nanobot.webui.inbound_commands import WebUICommandRouter
from nanobot.webui.interactive_ui import (
    MAX_INTERACTIVE_HTML_BYTES,
    InteractiveUIError,
    extract_interactive_html_blocks,
    hash_ui_html_block,
    parse_repair_response,
    replace_interactive_html_block,
    validate_interactive_html_fragment,
)
from nanobot.webui.mutation import MutationResult
from nanobot.webui.transcript import build_webui_thread_response


def fenced(html, fence="```"):
    return f"{fence}ui-html\n{html}\n{fence}"


@pytest.mark.parametrize("fence", ["```", "~~~~", "`````"])
@pytest.mark.parametrize("html", ["", "<p>same</p>", "  text\n\n"])
def test_locate_and_replace_second_identical_card(fence, html):
    source = "before\n" + fenced(html, fence) + "\nbetween\n" + fenced(html, fence) + "\nafter"
    blocks = extract_interactive_html_blocks(source)
    assert [block.html for block in blocks] == [html, html]
    updated = replace_interactive_html_block(source, block_index=1, expected_html=html, replacement_html="<p>new</p>")
    assert [block.html for block in extract_interactive_html_blocks(updated)] == [html, "<p>new</p>"]
    assert updated[:blocks[1].body_start] == source[:blocks[1].body_start]
    assert updated.endswith("\nafter")


def test_nested_example_crlf_and_unclosed_fence():
    example = "````markdown\n```ui-html\nnot a card\n```\n````\n"
    source = example + "   ~~~ui-html\r\n <p>data</p>\r\n"
    blocks = extract_interactive_html_blocks(source)
    assert len(blocks) == 1
    assert not blocks[0].closed
    updated = replace_interactive_html_block(
        source, block_index=0, expected_html=blocks[0].html, replacement_html="<p>fixed</p>",
    )
    assert updated.startswith(example)
    assert extract_interactive_html_blocks(updated)[0].html == "<p>fixed</p>"
    assert hash_ui_html_block("a\r\n中") == hash_ui_html_block("a\n中")
    with pytest.raises(ValueError, match="interactive_ui_block_mismatch"):
        replace_interactive_html_block(updated, block_index=0, expected_html="wrong", replacement_html="new")
    assert replace_interactive_html_block("~~~~ui-html", block_index=0, expected_html="", replacement_html="<p>data</p>") == "~~~~ui-html\n<p>data</p>\n~~~~"


@pytest.mark.parametrize(("html", "code"), [
    ("", "empty"),
    ("x" * (MAX_INTERACTIVE_HTML_BYTES + 1), "too_large"),
    ("<!DOCTYPE html><html><body>content</body></html>", "forbidden_wrapper"),
    ("<iframe src='data:text/html,a'></iframe>", "forbidden_tag"),
    ("<script src='https://cdn.example/script.js'></script>", "external_resource"),
    ("<textarea>example</textarea><script src='https://cdn.example/script.js'></script>", "external_resource"),
    ("<title>example</title><script src='https://cdn.example/script.js'></script>", "external_resource"),
    ("<link rel='stylesheet' href='https://cdn.example/style.css'>", "external_resource"),
    ("<img src='http://cdn.example/image.png'>", "external_resource"),
    ("<img src='/image.png'>", "external_resource"),
    ("<a href='https://user:password@example.com'>source</a>", "external_resource"),
    ("<a href='javascript:alert(1)'>source</a>", "external_resource"),
    ("<a href='#bad&#10;target'>source</a>", "external_resource"),
    ("<form action='/submit'><button formaction='https://example.com'>send</button></form>", "external_resource"),
    ("<style>.cover { background: url('/image.png'); }</style>", "external_resource"),
    ("<script>fetch('/secret')</script>", "external_resource"),
    ("<script>window.fetch('/secret')</script>", "external_resource"),
    ("<script>new XMLHttpRequest()</script>", "external_resource"),
    ("<script>new WebSocket(u)</script>", "external_resource"),
    ("<script>new EventSource(u)</script>", "external_resource"),
    ("<script>const r = `${fetch('/x')}`;</script>", "external_resource"),
    ("<script>const r = `${(() => { const s = `ignore fetch ${new WebSocket(u)}`; return s; })()}`;</script>", "external_resource"),
    ("<script>const u = 'https://example.com'; fetch('/x')</script>", "external_resource"),
    ("<script>const esc = (s) => s.replace(/[\"'<>&]/g, c => c); fetch('/x');</script>", "external_resource"),
    ("<script>const re = /'foo/; new WebSocket(u);</script>", "external_resource"),
    ("<script>const re = /[/*]/; fetch('/x');</script>", "external_resource"),
    ("<script>const n = a / b / c; fetch('/x');</script>", "external_resource"),
    ("<script>const n = {} / fetch('/x') / 2;</script>", "external_resource"),
    ("<script>const n = function(){} / fetch('/x') / 2;</script>", "external_resource"),
    ("<script>const n = class {} / fetch('/x') / 2;</script>", "external_resource"),
    ("<script>const n = class extends class {} {} / fetch('/x') / 2;</script>", "external_resource"),
    ("<script>const foo = () => class {}; const n = class extends foo() {} / fetch('/x') / 2;</script>", "external_resource"),
    ("<script>const n = class extends (class {}) {} / fetch('/x') / 2;</script>", "external_resource"),
    ("<script>const of = 1; const n = of / fetch('/x') / 2;</script>", "external_resource"),
    ("<script>const await = 1; const n = await / fetch('/x') / 2;</script>", "external_resource"),
    ("<script>const yield = 1; const n = yield / fetch('/x') / 2;</script>", "external_resource"),
    ("<script>for (let i = of / fetch('/x') / 2; i < 1; i++) {}</script>", "external_resource"),
    ("<script>const async = 1;\nasync\nfunction g() { const await = 1; return await / fetch('/x') / 2; }</script>", "external_resource"),
    ("<script>var await = 1; var o = { async() { return await / fetch('/x') / 2; } };</script>", "external_resource"),
    ("<script>async function outer() { const o = { m() { var await = 1; return await / fetch('/x') / 2; } }; return o.m(); }</script>", "external_resource"),
    ("<script>async function outer() { const o = { if() { var await = 1; return await / fetch('/x') / 2; } }; return o.if(); }</script>", "external_resource"),
    ("<script>function* outer() { const o = { m() { var yield = 1; return yield / fetch('/x') / 2; } }; return o.m(); }</script>", "external_resource"),
    ("<script>function* outer() { const o = { switch() { var yield = 1; return yield / fetch('/x') / 2; } }; yield o.switch(); }</script>", "external_resource"),
    ("<script>const f = async () => 1\nconst await = 1; const n = await / fetch('/x') / 2;</script>", "external_resource"),
    ("<script>var await = 1, cond = 0, x = 1; const r = cond ? async () => await x : await / fetch('/x') / 2;</script>", "external_resource"),
    ("<script>var await = 1, x = 1; const f = async () => await x\n1 ? await / fetch('/x') / 2 : 0;</script>", "external_resource"),
    ("<script>var await = 1, x = 1; const f = async () => await x\n!await / fetch('/x') / 2;</script>", "external_resource"),
    ("<script>var await = 1; async function f() { const o = { g: () => await / fetch('/x') / 2 }; return o.g(); }</script>", "external_resource"),
    ("<script>const o = { m: async function() { await /a/ / fetch('/x') / 2; } };</script>", "external_resource"),
    ("<script>const o = { m: async x => await /a/ / fetch('/x') / 2 };</script>", "external_resource"),
    ("<script>class A { x = async function() { await /a/ / fetch('/x') / 2; }; }</script>", "external_resource"),
    ("<script>var cond = false; const f = async () => cond ? x => y : await /a/ / fetch('/x') / 2;</script>", "external_resource"),
    ("<script>class A { x\n *g() { yield /a/ / fetch('/x') / 2; } }</script>", "external_resource"),
    ("<script>class A { async #m() { await /a/ / fetch('/x') / 2; } }</script>", "external_resource"),
    ("<script>class A { #m() { var await = 1; return await / fetch('/x') / 2; } }</script>", "external_resource"),
    ("<script>class A { x = class\n{ async m() { await /a/ / fetch('/x') / 2; } } }</script>", "external_resource"),
    ("<script>class A { x = class\nextends Object\n{ async m() { await /a/ / fetch('/x') / 2; } } }</script>", "external_resource"),
    ("<script>var await = 1; async function outer() { function inner(x = await / fetch('/x') / 2) {} inner(); } outer();</script>", "external_resource"),
    ("<script>var await = 1; async function outer() { const fn = function(x = await / fetch('/x') / 2) {}; fn(); } outer();</script>", "external_resource"),
    ("<script>var yield = 1; function* outer() { function inner(x = yield / fetch('/x') / 2) {} inner(); } [...outer()];</script>", "external_resource"),
    ("<script>var await = 1; async function outer() { const o = { m(x = await / fetch('/x') / 2) {} }; o.m(); } outer();</script>", "external_resource"),
    ("<script>var yield = 1; function* outer() { const o = { m(x = yield / fetch('/x') / 2) {} }; o.m(); } [...outer()];</script>", "external_resource"),
    ("<script>var await = 1; async function outer() { const o = { async(x = await / fetch('/x') / 2) {} }; o.async(); } outer();</script>", "external_resource"),
    ("<script>var await = 1; async function outer() { const o = { ['m'](x = await / fetch('/x') / 2) {} }; o.m(); } outer();</script>", "external_resource"),
    ("<script>var await = 1; async function outer() { const o = { 'm'(x = await / fetch('/x') / 2) {} }; o.m(); } outer();</script>", "external_resource"),
    ("<script>var await = 1; async function outer() { const o = { 0(x = await / fetch('/x') / 2) {} }; o[0](); } outer();</script>", "external_resource"),
    ("<script>var await = 1; async function outer() { const o = { .5() { return await / fetch('/x') / 2; } }; o[0.5](); } outer();</script>", "external_resource"),
    ("<script>var await = 1; async function outer() { const o = { 1.() { return await / fetch('/x') / 2; } }; o[1](); } outer();</script>", "external_resource"),
    ("<script>var await = 1; async function outer() { const o = { 1e-3() { return await / fetch('/x') / 2; } }; o[1e-3](); } outer();</script>", "external_resource"),
    ("<script>var await = 1; async function outer() { const o = { 1e+3() { return await / fetch('/x') / 2; } }; o[1e3](); } outer();</script>", "external_resource"),
    ("<script>var await = 1; async function outer() { const o = { 1n() { return await / fetch('/x') / 2; } }; o[1](); } outer();</script>", "external_resource"),
    ("<script>var await = 1; async function outer() { const o = { 方法(x = await / fetch('/x') / 2) {} }; o.方法(); } outer();</script>", "external_resource"),
    ("<script>var await = 1; async function outer() { const o = { \\u006d(x = await / fetch('/x') / 2) {} }; o.m(); } outer();</script>", "external_resource"),
    ("<script>var await = 1; async function outer() { class A { m(x = await / fetch('/x') / 2) {} } new A().m(); } outer();</script>", "external_resource"),
    ("<script>var await = 1; async function outer() { class A { x = await / fetch('/x') / 2; } new A(); } outer();</script>", "external_resource"),
    ("<script>var await = 1; async function outer() { class A { x\n ['m'](y = await / fetch('/x') / 2) {} } new A().m(); } outer();</script>", "external_resource"),
    ("<script>var await = 1; async function outer() { class A { x\n .5() { return await / fetch('/x') / 2; } } new A()[0.5](); } outer();</script>", "external_resource"),
    ("<script>function outer() { return function() {} / fetch('/x') / 2; }</script>", "external_resource"),
    ("<script>const y =\n class {} / fetch('/x') / 2;</script>", "external_resource"),
    ("<script>const n = 1; // explanation\u2028fetch('/x');</script>", "external_resource"),
    ("<script>// explanation\u2029new WebSocket('wss://example.com');</script>", "external_resource"),
    ("<script>const sample = \"<!--<script></script>-->\"; fetch('/x');</script>", "external_resource"),
    ("<script>//</script><!--><script>fetch('/x')</script>", "external_resource"),
    ("<!---><script>fetch('/x')</script>", "external_resource"),
    ("<!-- note --!><script>fetch('/x')</script>", "external_resource"),
    ("<textarea>text</textarea id=x><script>fetch('/x')</script>", "external_resource"),
    ("<textarea>text</textarea/><script>fetch('/x')</script>", "external_resource"),
    ("<textarea>text</textarea id=\">\"><script>fetch('/x')</script>", "external_resource"),
    ("<title>t</title id=x><script>fetch('/x')</script>", "external_resource"),
    ("<title>t</title/><script>fetch('/x')</script>", "external_resource"),
    ("<style>a{}</style id=x><script>fetch('/x')</script>", "external_resource"),
    ("<style>a{}</style/><script>fetch('/x')</script>", "external_resource"),
    ("<style>a{background:url(http://evil.test/x)}</style id=x>", "external_resource"),
    ("<xmp><script>fetch('/x')</script></xmp id=x><script>fetch('/y')</script>", "external_resource"),
    ("<svg><xmp><script>fetch('/x')</script></xmp></svg>", "external_resource"),
    ("<svg><script src='https://cdn.example/x.js'></script></svg>", "external_resource"),
    ("<svg><xmp><img src='/x'></xmp></svg>", "external_resource"),
    ("<svg><title><img src='/x'></title></svg>", "external_resource"),
    ("<svg><title><script>fetch('/x')</script></title></svg>", "external_resource"),
    ("<svg><foreignObject><script>fetch('/x')</script></foreignObject></svg>", "external_resource"),
    ("<math><mi><script>fetch('/x')</script></mi></math>", "external_resource"),
    ("<math><annotation-xml encoding='text/html'><script>fetch('/x')</script></annotation-xml></math>", "external_resource"),
    ("<svg><style>a{background:url(http://evil.test/x)}</style></svg>", "external_resource"),
    ("<svg><script><![CDATA[fetch('/x')]]></script></svg>", "external_resource"),
    ("<svg><math><mi><xmp><img src='/x'></xmp></mi></math></svg>", "external_resource"),
    ("<math><svg><title><xmp><img src='/x'></xmp></title></svg></math>", "external_resource"),
    ("<svg><math><mi><title><img src='/x'></title></svg>", "external_resource"),
    ("<math><mi><mglyph><xmp><img src='/x'></xmp></mglyph></mi></math>", "external_resource"),
    ("<math><annotation-xml encoding='text&#47;html'><script>fetch('/x')</script></annotation-xml></math>", "external_resource"),
    ("<math><annotation-xml encoding='text&#x2f;html'><script>fetch('/x')</script></annotation-xml></math>", "external_resource"),
    ("<math><annotation-xml encoding='text&sol;html'><script>fetch('/x')</script></annotation-xml></math>", "external_resource"),
    ("<math><annotation-xml encoding='text&#47;html'><script/>fetch('/x')//</annotation-xml></math>", "external_resource"),
    ("<script>fetch('/x')", "external_resource"),
    ("<style>@import 'anything';</style>", "external_resource"),
    ("<script>const a = 1", "unclosed_critical_tag"),
    ("<script type='module'", "unclosed_critical_tag"),
    ("<style>.a { color: red; }", "unclosed_critical_tag"),
    ("<style>a{}</style id='unclosed", "unclosed_critical_tag"),
    ("</script>", "unclosed_critical_tag"),
    ("<div>ok</div></style>", "unclosed_critical_tag"),
    ("<script>const a = 1;</script></script>", "unclosed_critical_tag"),
    ("<script>const sample = \"<!--<script>\";</script>", "unclosed_critical_tag"),
    ("<!<script>const a = 1;</script>", "unclosed_critical_tag"),
    ("<ſcript>x</script>", "unclosed_critical_tag"),
    ("<script\u0085>x</script>", "unclosed_critical_tag"),
    ("<script\ufeff>x</script>", "unclosed_critical_tag"),
    ("<section><div>broken</section>", "unbalanced_structure"),
])
def test_static_failures(html, code):
    assert code in {issue.code for issue in validate_interactive_html_fragment(html)}


def test_static_valid_exact_utf8_limit_and_all_diagnostics():
    assert validate_interactive_html_fragment("<section><p>展示</p><svg></svg></section>") == ()
    for html in [
        "<a href=' http://example.com/source?x=1&amp;y=2 '><img src='https://cdn.example/image.png'></a>",
        "<a href=' //example.com/source '><img src='//cdn.example/image.png'></a>",
        "<a href='https:example.com'>source</a><a href='https:/example.com'>source</a>",
        "<a href='#details'>details</a><svg><a xlink:href='https://example.com'>source</a><use xlink:href='#icon'></use></svg>",
        "<img src='data:image/png;base64,AAAA'><img src='blob:https://example.com/image'>",
        "<svg><image href='https://cdn.example/image.svg'></image><image xlink:href='data:image/svg+xml,a'></image></svg>",
        "<video poster='https://cdn.example/cover.png'></video>",
        "<div style='background-image: url(https://cdn.example/image.png)'>cover</div>",
        "<style>.icon { fill: url(#icon); } .cover { background: url(\"https://cdn.example/image.png\"); }</style>",
        "<div data-note=\"src='https://example.com'\">href='https://example.com'</div>",
        "<textarea><script src='https://cdn.example/example.js'></script></textarea>",
        "<title><script src='https://cdn.example/example.js'></script></title>",
        "<template><a href='https://example.com'>source</a><img src='https://cdn.example/image.png'></template>",
    ]:
        assert validate_interactive_html_fragment(html) == ()
    web_url = "https://example.com/" + "😀" * 4086  # 恰好 8192 个 UTF-16 code units。
    assert validate_interactive_html_fragment(f"<a href='{web_url}'>source</a>") == ()
    assert "external_resource" in {
        issue.code for issue in validate_interactive_html_fragment(f"<a href='{web_url}x'>source</a>")
    }
    assert validate_interactive_html_fragment("中" * 87381 + "x") == ()
    assert len(("中" * 87381 + "x").encode()) == MAX_INTERACTIVE_HTML_BYTES
    assert {"forbidden_wrapper", "forbidden_tag", "external_resource"} <= {
        issue.code for issue in validate_interactive_html_fragment("<html><iframe src='https://example.com'></iframe></html>")
    }
    assert validate_interactive_html_fragment("<script>// fetch example\nconst a=1;</script>") == ()
    for html in [
        "<script>const x = 1; // fetch example</script>",
        "<script>const msg = \"Uses \\\"fetch\\\" API\"; const tip = 'about \\'WebSocket\\'';</script>",
        "<script>const tip = `about WebSocket and \\${fetch('/x')} ${\"EventSource\"}`;</script>",
        "<script>const hasFetch = /fetch/i.test(text);</script>",
        "<script>function f() {} /fetch/.test(s);</script>",
        "<script>if (ok) /fetch/.test(s);</script>",
        "<script>for (const x of /fetch/.exec(s) || []) {}</script>",
        "<script>async function f() { return await /fetch/.test(s); }</script>",
        "<script>const f = async () => await /fetch/.test(s);</script>",
        "<script>const f = async () => ({ ok: await /fetch/.test(s) });</script>",
        "<script>function* g() { yield /fetch/; }</script>",
        "<script>const o = { *g() { yield /fetch/; } };</script>",
        "<script>class A { *g() { yield /fetch/; } }</script>",
        "<script>async function f() { for await (const x of /fetch/.exec(s) || []) {} }</script>",
        "<script>class A extends class B {} {} /fetch/.test(s);</script>",
        "<script>class A extends mixin(Base) { async m() { return await /fetch/.test(s); } }</script>",
        "<script>const f = async () => await x\n`t` ? await /fetch/.test(s) : 0;</script>",
        "<script>class A { x = 1\n async m() { return await /fetch/.test(s); } }</script>",
        "<script>class A { function() {} *g() { yield /fetch/; } }</script>",
        "<script>const o = { m: async function() { return await /fetch/.test(s); } };</script>",
        "<script>const o = { m: async x => await /fetch/.test(s) };</script>",
        "<script>class A { x = async function() { return await /fetch/.test(s); }; }</script>",
        "<script>class A { x = async x => await /fetch/.test(s); }</script>",
        "<script>var cond = false; const f = async () => cond ? x => y : await /fetch/.test(s);</script>",
        "<script>class A { x\n *g() { yield /fetch/.test(s); } }</script>",
        "<script>class A { async #m() { return await /fetch/.test(s); } *#g() { yield /fetch/; } }</script>",
        "<script>class A { x = class\n{ async m() { return await /fetch/.test(s); } } }</script>",
        "<script>class A { x = class\nextends Object\n{ async m() { return await /fetch/.test(s); } } }</script>",
        "<script>const n = 1\nfunction f() {}\n/fetch/.test('x');</script>",
        "<script>const n = 1\nasync function f() {}\n/fetch/.test('x');</script>",
        "<script>const n = 1\nclass A {}\n/fetch/.test('x');</script>",
        "<script>const n = 1\n{ const a = 2 }\n/fetch/.test('x');</script>",
        "<script>function outer() { return\nfunction f() {}\n/fetch/.test('x'); }</script>",
        "<script>function* outer() { yield\nfunction f() {}\n/fetch/.test('x'); }</script>",
        "<script>async function outer() { const o = { a: fn(await /fetch/) }; return o; }</script>",
        "<script>async function outer() { class A { [await /fetch/]() {} } return A; }</script>",
        "<script>async function outer() { for\n await (const x of /fetch/.exec(s) || []) {} }</script>",
        "<script>const o = { async é() { return await /fetch/.test(s); } };</script>",
        "<script>class A { async #é() { return await /fetch/.test(s); } }</script>",
        "<script>const o = { *é() { yield /fetch/; } };</script>",
        "<script>const o = { async .5() { return await /fetch/.test(s); } };</script>",
        "<script>async function f() { return { ...await /fetch/ }; }</script>",
        "<script>const s = \"line\u2028fetch\";</script>",
        "<script>const tpl = \"<style>.a{}</style><script>\";</script>",
        "<script>const sample = \"<!--<script></script>-->\";</script>",
        "<script>const marker = \"<!--\";</script><!-- <script>unclosed --><p>ok</p>",
        "<script data-expr=\"a > b\">const ok = 1;</script>",
        "<textarea><script>unclosed</textarea>",
        "<title><style>example</title>",
        "<xmp><script>fetch('/x')</script></xmp>",
        "<xmp><script src='https://cdn.example/x.js'></script><div></xmp>",
        "<noembed><script>fetch('/x')</script></noembed>",
        "<noframes><script>fetch('/x')</script></noframes>",
        "<plaintext><script>fetch('/x')</script><div>",
        "<style>a{color:red}</style/>",
        "<style>a{color:red}</style id=x>",
        "<!-- <script>unclosed -->",
        "<div data-snippet=\"<script>\">ok</div>",
        "<script-card>custom element</script-card>",
        "<ſcript>x</ſcript>",
        "<svg><xmp><script>const a = 1</script></xmp></svg>",
        "<svg><style>a{color:red}</style></svg>",
        "<svg><title><img src='https://cdn.example/image.png'></title></svg>",
        "<svg><title><script>const a = 1</script></title></svg>",
        "<svg><foreignObject><div><img src='https://cdn.example/image.png'></div></foreignObject></svg>",
        "<math><mi><span>ok</span></mi></math>",
        "<svg><script><![CDATA[const a = 1]]></script></svg>",
        "<svg><script/>fetch('/x')</svg>",
        "<svg><style/>a{background:url(http://evil.test/x)}</svg>",
        "<math><annotation-xml encoding='text&#47;html'><xmp><script>fetch('/x')</script></xmp></annotation-xml></math>",
        "<svg><font color='red'><xmp><script>fetch('/x')</script></xmp></font></svg>",
        "<math><mi><xmp><script>fetch('/x')</script></xmp></mi></math>",
    ]:
        assert validate_interactive_html_fragment(html) == ()


@pytest.mark.parametrize(("prefix", "suffix"), [
    ("<math><annotation-xml><svg><foreignObject>", "</foreignObject></svg></annotation-xml></math>"),
    ("<svg></p>", "</svg>"),
    ("<svg></br>", "</svg>"),
    ("<svg><foreignObject><svg><g></p>", "</g></svg></foreignObject></svg>"),
])
def test_static_foreign_html_raw_text_boundaries(prefix, suffix):
    for example in [
        "<xmp><script>fetch('/example')</script></xmp>",
        "<textarea><img src='/example.png'></textarea>",
    ]:
        assert validate_interactive_html_fragment(prefix + example + suffix) == ()
    executable = prefix + "<xmp><script>fetch('/example')</script></xmp><script>fetch('/live')</script>" + suffix
    assert "external_resource" in {issue.code for issue in validate_interactive_html_fragment(executable)}


def test_edits_are_ordered_exact_and_atomic():
    assert parse_repair_response('{"edits":[{"old":"one","new":"two"},{"old":"two","new":"three"}]}', "one") == ("three", None)
    with pytest.raises(ValueError, match="uniquely"):
        parse_repair_response('{"edits":[{"old":"one","new":"two"}]}', "one one")
    assert parse_repair_response('{"unrepairable":"Missing data"}', "") == (None, "Missing data")


@pytest.fixture
async def repair_env(tmp_path):
    manager = SessionManager(tmp_path)
    provider = MagicMock(spec=LLMProvider)
    provider.estimate_prompt_tokens = MagicMock(return_value=(100, "test"))
    provider.chat_stream_with_retry = AsyncMock()
    runtime = LLMRuntime(provider, "original-model", GenerationSettings(max_tokens=8192), 128000)
    descriptors = []
    locks = {}

    def session_lock(key):
        return locks.setdefault(key, asyncio.Lock())

    async def resolve(session, descriptor):
        descriptors.append(descriptor)
        return runtime

    gateway = build_gateway_services(
        config=WebSocketConfig(), bus=MessageBus(), session_manager=manager,
        static_dist_path=None, workspace_path=tmp_path, default_restrict_to_workspace=True,
        runtime_model_name=lambda: "current-model", turn_runtime_resolver=resolve,
        session_lock=session_lock,
        runtime_surface="browser", runtime_capabilities_overrides=None,
    )
    env = SimpleNamespace(manager=manager, provider=provider, runtime=runtime, gateway=gateway, descriptors=descriptors, session_lock=session_lock)
    yield env
    await manager.state.aclose()


async def prepare_message(env, html, *, chat_id="cards", segments=None, transient_owner=None):
    if transient_owner is not None:
        await env.gateway.temporary_chats.create(transient_owner, trusted_webui=True, chat_id=chat_id)
    session = await env.manager.state.get(f"websocket:{chat_id}")
    content = "Reference: compare two approaches.\n" + fenced(html) + "\nEnd."
    session.pending_request_descriptor = {"model": "original-model", "provider": "original"}
    session.add_message("user", "question", webui_turn_id="turn")
    session.add_message("assistant", content, webui_turn_id="turn")
    await env.manager.state.finish_turn(session)
    session = await env.manager.state.read(session.key)
    node = session.conversation.visible_nodes()[-1]
    if transient_owner is None:
        facts = [HistoryFact(HistoryKind.INPUT, {"text": "question"}, turn_id="turn")]
        if segments is None:
            facts.append(HistoryFact(HistoryKind.ANSWER, {"text": content}, turn_id="turn"))
        else:
            facts.extend(HistoryFact(HistoryKind.ANSWER_SEGMENT, {"text": text}, turn_id="turn") for text in segments)
        facts.append(HistoryFact(HistoryKind.COMPLETION, {}, turn_id="turn"))
        await env.manager.state.append_history(session.key, facts, expected_generation=session.generation)
    return session, node, content


async def repair(env, html, node, *, mode="auto", attempt=1, owner=None, chat_id="cards"):
    return await env.gateway.interactive_ui_repair.repair_card(
        chat_id=chat_id, owner=owner or object(), turn_id=None, node_id=node.id,
        block_index=0, source_hash=hash_ui_html_block(html), error_summary="Browser error",
        prior_attempts=[], mode=mode, attempt=attempt,
    )


async def test_repair_rechecks_candidate_and_updates_both_stores_without_new_turn(repair_env):
    env = repair_env
    original = "<div>broken</div>"
    session, node, content = await prepare_message(env, original)
    env.provider.chat_stream_with_retry.side_effect = [
        LLMResponse(json.dumps({"html": "<div><script src='https://cdn.example/x.js'></script>broken</div>"})),
        LLMResponse(json.dumps({"edits": [{"old": "<script src='https://cdn.example/x.js'></script>", "new": ""}]})),
    ]
    result = await repair(env, original, node)
    assert result.html == original and result.attempts_used == 2
    assert env.descriptors == [{"model": "original-model", "provider": "original"}]
    calls = env.provider.chat_stream_with_retry.call_args_list
    assert calls[0].kwargs["tools"] is None and calls[0].kwargs["model"] == "original-model"
    assert calls[0].kwargs["max_tokens"] == 8192
    assert len(calls[0].args[0]) == 2
    fresh = await env.manager.state.read(session.key)
    assert len(fresh.messages) == len(session.messages)
    assert list(fresh.conversation.nodes) == list(session.conversation.nodes)
    assert fresh.conversation.node(node.id).version_group_id == node.version_group_id
    assert fresh.messages[-1]["content"] == result.content
    response = await env.manager.state.project_history(session.key, lambda history: build_webui_thread_response(
        session.key, history=history, conversation=fresh.conversation,
        session_messages=fresh.messages,
    ))
    assert any(event.get("text") == result.content for event in response["events"])
    assert content == result.content


async def test_success_changes_recorded_answer_and_snapshot(repair_env):
    env = repair_env
    original = "<div>broken"
    session, node, _ = await prepare_message(env, original)
    env.provider.chat_stream_with_retry.return_value = LLMResponse('{"html":"<div>broken</div>"}')
    result = await repair(env, original, node)
    assert result.persisted and result.attempts_used == 1
    fresh = await env.manager.state.read(session.key)
    assert fresh.messages[-1]["content"] == result.content
    tree = env.manager._store.read_conversation(session.key)
    assert tree.node(node.id).text == result.content
    records = [tree.record(record_id)["content"] for record_id in node.record_ids]
    assert result.content in records
    projected = await env.manager.state.project_history(session.key, lambda history: build_webui_thread_response(
        session.key, history=history, session_messages=fresh.messages, conversation=fresh.conversation,
    ))
    assert any(event.get("text") == result.content for event in projected["events"])


@pytest.mark.parametrize("html", ["", "<p>" + "x" * 307193 + "</p>"])
async def test_empty_and_oversize_use_full_source_and_diagnostics(repair_env, html):
    env = repair_env
    _, node, _ = await prepare_message(env, html)
    env.provider.chat_stream_with_retry.return_value = LLMResponse('{"unrepairable":"Need more information"}')
    result = await repair(env, html, node)
    payload = json.loads(env.provider.chat_stream_with_retry.call_args.args[0][1]["content"].split("\n", 1)[1])
    assert payload["source"] == html
    if html:
        assert "307200" in " ".join(payload["scenarios"])
        assert "17.19%" in " ".join(payload["scenarios"])
    else:
        assert "Reference" in payload["reference_text"]
    assert result.html is None and result.attempts_used == 1


async def test_manual_static_failure_uses_one_attempt_and_does_not_write(repair_env):
    env = repair_env
    session, node, content = await prepare_message(env, "<div>broken")
    env.provider.chat_stream_with_retry.return_value = LLMResponse('{"html":"<iframe></iframe>"}')
    result = await repair(env, "<div>broken", node, mode="manual")
    assert result.attempts_used == 1 and result.html is None
    assert env.provider.chat_stream_with_retry.await_count == 1
    assert (await env.manager.state.read(session.key)).messages[-1]["content"] == content


async def test_automatic_budget_and_ambiguous_edits_never_write(repair_env):
    env = repair_env
    session, node, content = await prepare_message(env, "<p>one one</p>")
    env.provider.chat_stream_with_retry.return_value = LLMResponse('{"edits":[{"old":"one","new":"two"}]}')
    result = await repair(env, "<p>one one</p>", node, attempt=2)
    assert result.attempts_used == 2 and result.html is None
    assert (await env.manager.state.read(session.key)).messages[-1]["content"] == content


async def test_temporary_owner_and_no_sqlite_write(repair_env):
    env = repair_env
    owner = object()
    session, node, _ = await prepare_message(env, "<div>broken", transient_owner=owner)
    with pytest.raises(InteractiveUIError) as exc:
        await repair(env, "<div>broken", node)
    assert exc.value.status == 403
    env.provider.chat_stream_with_retry.return_value = LLMResponse('{"html":"<div>broken</div>"}')
    result = await repair(env, "<div>broken", node, owner=owner)
    assert not result.persisted
    assert env.manager._store.load(session.key) is None
    assert (await env.manager.state.read(session.key)).messages[-1]["content"] == result.content


async def test_readonly_target_rejected_before_model_call(repair_env):
    env = repair_env
    session, node, _ = await prepare_message(env, "<div>broken")
    checkpoint = SummaryCheckpoint("", (), (), (), (), None, node.position, "")
    await env.manager.state.mutate_conversation(
        session.key, lambda session, tree: (replace(tree, checkpoints=(checkpoint,)), None),
    )
    with pytest.raises(ValueError, match="readonly_message"):
        await repair(env, "<div>broken", node)
    env.provider.chat_stream_with_retry.assert_not_called()


async def test_segmented_display_replaces_second_identical_fence_by_position(repair_env):
    env = repair_env
    html = "<div>broken"
    session = await env.manager.state.get("websocket:segments")
    first, second = fenced(html), fenced(html)
    content = first + "\n\n" + second
    session.add_message("user", "question", webui_turn_id="turn")
    session.add_message("assistant", content, webui_turn_id="turn")
    await env.manager.state.finish_turn(session)
    node = session.conversation.visible_nodes()[-1]
    await env.manager.state.append_history(session.key, [
        HistoryFact(HistoryKind.INPUT, {"text": "question"}, turn_id="turn"),
        HistoryFact(HistoryKind.ANSWER_SEGMENT, {"text": first}, turn_id="turn"),
        HistoryFact(HistoryKind.ANSWER_SEGMENT, {"text": second}, turn_id="turn"),
        HistoryFact(HistoryKind.COMPLETION, {}, turn_id="turn"),
    ], expected_generation=session.generation)
    env.provider.chat_stream_with_retry.return_value = LLMResponse('{"html":"<div>broken</div>"}')
    result = await env.gateway.interactive_ui_repair.repair_card(
        chat_id="segments", owner=object(), turn_id=None, node_id=node.id, block_index=1,
        source_hash=hash_ui_html_block(html), error_summary="unclosed", prior_attempts=[], mode="auto", attempt=1,
    )
    assert [block.html for block in extract_interactive_html_blocks(result.content)] == [html, "<div>broken</div>"]
    rows = env.manager._store.run_read(lambda: env.manager._store.project_history(
        session.key, lambda history: build_webui_thread_response(session.key, history=history),
    ))
    texts = [event["text"] for event in rows["events"] if "```ui-html" in event.get("text", "")]
    assert texts == [first, fenced("<div>broken</div>")]


async def test_authenticated_ws_repair_and_payload_validation(repair_env):
    env = repair_env
    _, node, _ = await prepare_message(env, "<div>broken")
    owner = object()
    transport = SimpleNamespace(webui_send_event=AsyncMock())
    router = WebUICommandRouter(transport, env.gateway, outbound=MagicMock())
    payload = {
        "chat_id": "cards", "node_id": node.id, "block_index": 0,
        "source_hash": hash_ui_html_block("<div>broken"), "error_summary": "unclosed",
        "mode": "auto", "attempt": 1,
    }
    await router.start_webui_request(owner, {"request_id": "repair-1", "action": "interactive_ui.repair", "payload": payload})
    assert transport.webui_send_event.call_args.kwargs["error"]["status"] == 403
    env.gateway.endpoint.webui_connections.add(owner)
    env.provider.chat_stream_with_retry.return_value = LLMResponse('{"html":"<div>broken</div>"}')
    result = await router.execute_webui_request(owner, "interactive_ui.repair", payload)
    assert result.status is None and result.result["attempts_used"] == 1
    assert owner not in router.request_locks
    result = await router.execute_webui_request(owner, "interactive_ui.repair", {**payload, "original_html": "untrusted"})
    assert result.status == 400
    assert INTERACTIVE_UI_REPAIR_CAPABILITY in webui_contract()["capabilities"]


async def test_replayed_slow_repair_does_not_block_other_mutations(repair_env):
    env = repair_env
    original = "<div>broken"
    _, node, _ = await prepare_message(env, original)
    first_connection, retry_connection = object(), object()
    transport = SimpleNamespace(webui_send_event=AsyncMock())
    router = WebUICommandRouter(transport, env.gateway, outbound=MagicMock())
    env.gateway.endpoint.webui_connections.add(first_connection)
    started, release = asyncio.Event(), asyncio.Event()

    async def slow_repair(*_args, **_kwargs):
        started.set()
        await release.wait()
        return LLMResponse('{"html":"<div>fixed</div>"}')

    env.provider.chat_stream_with_retry.side_effect = slow_repair
    env.gateway.http.dispatch_webui_mutation = AsyncMock(
        return_value=MutationResult.success({"installed": True}),
    )
    envelope = {
        "request_id": "slow-repair", "action": "interactive_ui.repair",
        "payload": {
            "chat_id": "cards", "node_id": node.id, "block_index": 0,
            "source_hash": hash_ui_html_block(original), "error_summary": "unclosed",
            "mode": "auto", "attempt": 1,
        },
    }
    try:
        await router.start_webui_request(first_connection, envelope)
        await asyncio.wait_for(started.wait(), timeout=2)
        # 断线只取消结果投递，后台修复继续执行；新连接重放同一个请求。
        delivery = router.request_tasks[(first_connection, "slow-repair")]
        env.gateway.endpoint.webui_connections.remove(first_connection)
        delivery.cancel()
        await asyncio.gather(delivery, return_exceptions=True)
        env.gateway.endpoint.webui_connections.add(retry_connection)
        await router.start_webui_request(retry_connection, envelope)
        await router.start_webui_request(retry_connection, {
            "request_id": "install", "action": "skill.install", "payload": {"skill": "demo"},
        })
        await asyncio.wait_for(
            asyncio.shield(router.request_tasks[(retry_connection, "install")]), timeout=2,
        )
        env.gateway.http.dispatch_webui_mutation.assert_awaited_once_with(
            retry_connection, "skill.install", {"skill": "demo"},
        )
        assert not router.request_operations["slow-repair"].task.done()
        assert env.provider.chat_stream_with_retry.await_count == 1
        release.set()
        await asyncio.gather(*tuple(router.request_tasks.values()))
        responses = [
            call.kwargs for call in transport.webui_send_event.call_args_list
            if call.args[0] is retry_connection
        ]
        assert [response["request_id"] for response in responses] == ["install", "slow-repair"]
        assert responses[1]["result"]["html"] == "<div>fixed</div>"
        # 完成后重放仍只回传缓存结果，不重复模型调用或历史写回。
        await router.start_webui_request(retry_connection, envelope)
        await asyncio.gather(*tuple(router.request_tasks.values()))
        assert env.provider.chat_stream_with_retry.await_count == 1
    finally:
        release.set()
        await asyncio.gather(*tuple(router.request_tasks.values()), return_exceptions=True)
        await asyncio.gather(
            *(operation.task for operation in router.request_operations.values()),
            return_exceptions=True,
        )


async def test_complete_input_window_failure_does_not_truncate_or_call_model(repair_env):
    env = repair_env
    _, node, _ = await prepare_message(env, "<p>data</p>")
    async def too_small(session, descriptor):
        return replace(env.runtime, context_window_tokens=50)
    env.gateway.interactive_ui_repair._runtime = too_small
    result = await repair(env, "<p>data</p>", node)
    assert result.html is None and result.attempts_used == 0
    assert "context window" in result.failure_reason
    env.provider.chat_stream_with_retry.assert_not_called()


async def test_multimodal_text_edit_preserves_attachments_and_session_generation(repair_env):
    env = repair_env
    session, node, _ = await prepare_message(env, "<div>broken")
    def multimodal(session, tree):
        records = dict(tree.records)
        record = records[node.record_ids[-1]]
        records[record.id] = replace(record, message={**record.message, "content": [
            {"type": "text", "text": record.message["content"]},
            {"type": "image_attachment", "id": "retained"},
        ]})
        return replace(tree, records=records), None
    await env.manager.state.mutate_conversation(session.key, multimodal)
    env.provider.chat_stream_with_retry.return_value = LLMResponse('{"html":"<div>broken</div>"}')
    result = await repair(env, "<div>broken", node)
    fresh = await env.manager.state.read(session.key)
    assert fresh.messages[-1]["content"][0]["text"] == result.content
    assert fresh.messages[-1]["content"][1] == {"type": "image_attachment", "id": "retained"}
    with pytest.raises(ValueError, match="stale_session_generation"):
        await env.manager.state.replace_assistant_message_text(
            session.key, expected_generation="replaced", node_id=node.id, turn_id=None, transform=lambda text: text,
        )


async def test_runtime_restores_recorded_model_and_generation_before_session_model(repair_env, monkeypatch):
    env = repair_env
    factory = MagicMock(return_value=ProviderSnapshot(env.provider, "original-model", 64000, ("original",)))
    monkeypatch.setattr("nanobot.agent.model_runtime.build_provider_snapshot", factory)
    monkeypatch.setattr("nanobot.agent.model_runtime.provider_signature", lambda *args, **kwargs: ("original",))
    agent = SimpleNamespace(
        runtime_resolver=ModelRuntimeResolver(replace(env.runtime, provider=MagicMock(spec=LLMProvider))),
        runtime_for_session=AsyncMock(return_value=replace(env.runtime, model="session-model")),
        llm_runtime=MagicMock(return_value=replace(env.runtime, model="default-model")),
    )
    session = await env.manager.state.get("websocket:model")
    descriptor = {"model": "original-model", "provider": "original-provider", "generation": {"max_tokens": 12288}, "context_window": 64000}
    runtime = await _resolve_webui_card_runtime(agent, Config(), session, descriptor)
    assert runtime.model == "original-model"
    preset = factory.call_args.kwargs["preset"]
    assert (preset.model, preset.provider, preset.max_tokens, preset.context_window_tokens) == ("original-model", "original-provider", 12288, 64000)
    assert not factory.call_args.kwargs["include_fallbacks"]
    agent.runtime_for_session.assert_not_called()
    # 相同模型配置重复、并行解析均复用 Provider，不再重复构造或登记。
    repeated = await asyncio.gather(*(
        _resolve_webui_card_runtime(agent, Config(), session, descriptor) for _ in range(3)
    ))
    assert all(item is runtime for item in repeated)
    assert factory.call_count == 1
    await agent.runtime_resolver.aclose()
    env.provider.aclose.assert_awaited_once()
    factory.side_effect = KeyError("provider removed")
    assert (await _resolve_webui_card_runtime(agent, Config(), session, descriptor)).model == "session-model"
    agent.runtime_for_session.side_effect = ValueError("session model unavailable")
    assert (await _resolve_webui_card_runtime(agent, Config(), session, None)).model == "default-model"


async def test_old_card_writeback_waits_for_main_turn_commit(repair_env):
    env = repair_env
    session, node, _ = await prepare_message(env, "<div>broken")
    model_finished = asyncio.Event()

    async def reply(*args, **kwargs):
        model_finished.set()
        return LLMResponse('{"html":"<div>fixed</div>"}')

    env.provider.chat_stream_with_retry.side_effect = reply
    async with env.session_lock(session.key):
        draft = await env.manager.state.get(session.key)
        draft.add_message("user", "next question", webui_turn_id="next")
        task = asyncio.create_task(repair(env, "<div>broken", node))
        await asyncio.wait_for(model_finished.wait(), 2)
        await asyncio.sleep(0)
        assert not task.done()
        draft.add_message("assistant", "next answer", webui_turn_id="next")
        await env.manager.state.finish_turn(draft)
    result = await task
    assert result.html == "<div>fixed</div>"
    fresh = await env.manager.state.read(session.key)
    assert fresh.messages[-1]["content"] == "next answer"
    assert "<div>fixed</div>" in fresh.messages[1]["content"]


async def test_global_block_index_targets_earlier_assistant_record(repair_env):
    env = repair_env
    session = await env.manager.state.get("websocket:records")
    first = "First segment\n" + fenced("<div>first")
    last = "Last segment\n" + fenced("<p>last</p>")
    session.add_message("user", "question", webui_turn_id="turn")
    session.add_message("assistant", first, webui_turn_id="turn")
    session.add_message("assistant", last, webui_turn_id="turn")
    await env.manager.state.finish_turn(session)
    node = session.conversation.visible_nodes()[-1]
    await env.manager.state.append_history(session.key, [
        HistoryFact(HistoryKind.INPUT, {"text": "question"}, turn_id="turn"),
        HistoryFact(HistoryKind.ANSWER_SEGMENT, {"text": first}, turn_id="turn"),
        HistoryFact(HistoryKind.ANSWER_SEGMENT, {"text": last}, turn_id="turn"),
        HistoryFact(HistoryKind.COMPLETION, {}, turn_id="turn"),
    ], expected_generation=session.generation)
    env.provider.chat_stream_with_retry.return_value = LLMResponse('{"html":"<div>first</div>"}')
    result = await env.gateway.interactive_ui_repair.repair_card(
        chat_id="records", owner=object(), turn_id=None, node_id=node.id, block_index=0,
        source_hash=hash_ui_html_block("<div>first"), error_summary="unclosed", prior_attempts=[], mode="auto", attempt=1,
    )
    assert result.html == "<div>first</div>"
    fresh = await env.manager.state.read(session.key)
    assert fresh.messages[-2]["content"] == first.replace("<div>first", "<div>first</div>")
    assert fresh.messages[-1]["content"] == last
