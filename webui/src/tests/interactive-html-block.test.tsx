import { useState, type RefObject } from "react";
import { act, cleanup, fireEvent, render, renderHook, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import InteractiveHtmlBlock, { clearInteractiveHtmlHeightCache } from "@/components/markdown-ui/InteractiveHtmlBlock";
import { buildInteractiveHtmlDocument } from "@/components/markdown-ui/host-template";
import { InteractiveUiActionsContext, InteractiveUiMessageContext } from "@/components/markdown-ui/context";
import { MarkdownCodeContext } from "@/components/markdown-diagrams/context";
import { MarkdownCodeBlock } from "@/components/markdown-diagrams/MarkdownCodeBlock";
import MarkdownTextRenderer from "@/components/MarkdownTextRenderer";
import { MessageCopyButton } from "@/components/MessageBubble";
import { DiffViewportContext } from "@/components/thread/activity/DiffViewportContext";
import { findUiHtmlBlocks, hashUiHtmlBlock, replaceUiHtmlBlock, stripInteractiveUiForCopy, validateUiHtmlClient } from "@/components/markdown-ui/static-check";
import type { InteractiveUiActions, InteractiveUiRepairResponse } from "@/components/markdown-ui/types";
import * as clipboard from "@/lib/clipboard";
import { useNanobotStream } from "@/hooks/useNanobotStream";
import { ClientProvider } from "@/providers/ClientProvider";
import { createStreamClient } from "./stream-client";
import type { UIMessage } from "@/lib/types";

const html = "<!-- title: Demo --><p>Data</p>";
const markdown = (source: string) => `Before\n\`\`\`ui-html\n${source}\n\`\`\`\nAfter`;
const failure = (attempts = 3): InteractiveUiRepairResponse => ({
  html: null, content: null, attempts_used: attempts, persisted: true, model_name: "original",
  static_issues: [], failure_reason: "Cannot fix card.",
});
let actions: InteractiveUiActions;

beforeEach(() => {
  localStorage.clear();
  clearInteractiveHtmlHeightCache();
  vi.stubGlobal("IntersectionObserver", class {
    constructor(private callback: IntersectionObserverCallback) {}
    observe(element: Element) { queueMicrotask(() => this.callback([{ isIntersecting: true, target: element } as IntersectionObserverEntry], this as unknown as IntersectionObserver)); }
    disconnect() {}
  });
  actions = {
    chatId: "chat", storageScope: "host-a", canRepair: true, fillComposer: vi.fn(), submitFromCard: vi.fn(),
    repairCard: vi.fn(async () => failure()),
  };
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

function Card({ source = html, readonly = false, completed = true, streaming = false }: { source?: string; readonly?: boolean; completed?: boolean; streaming?: boolean }) {
  return <InteractiveUiActionsContext.Provider value={actions}>
    <InteractiveUiMessageContext.Provider value={{ messageId: "message", nodeId: completed ? "node" : undefined, turnId: "turn", rawContent: markdown(source), readonly, completed }}>
      <MarkdownCodeContext.Provider value={{ streaming, highlight: false, documentReadOnly: false }}>
        <InteractiveHtmlBlock source={source} blockIndex={0} />
      </MarkdownCodeContext.Provider>
    </InteractiveUiMessageContext.Provider>
  </InteractiveUiActionsContext.Provider>;
}

function details(frame: HTMLIFrameElement) {
  const wrapper = frame.getAttribute("srcdoc")!;
  const doc = JSON.parse(/const cardDocument = (.*);/.exec(wrapper)![1]) as string;
  return {
    channel: "nanobot-ui-html",
    instanceId: /instanceId = "([^"]+)"/.exec(doc)![1],
    proof: /proof = "([^"]+)"/.exec(doc)![1],
  };
}
function emit(frame: HTMLIFrameElement, data: Record<string, unknown>, source = frame.contentWindow) {
  act(() => window.dispatchEvent(new MessageEvent("message", { source, data: { ...details(frame), ...data } })));
}
async function frameIn(container: HTMLElement) {
  await waitFor(() => expect(container.querySelector("iframe")).not.toBeNull());
  return container.querySelector("iframe")!;
}

describe("interactive HTML cards", () => {
  it("locates duplicate and empty fences independently and keeps ordinary code examples", () => {
    const source = "````markdown\n```ui-html\nexample\n```\n````\n"
      + markdown("") + "\n" + markdown("") + "\n" + markdown(html);
    expect(findUiHtmlBlocks(source).map((block) => block.html)).toEqual(["", "", html]);
    expect(hashUiHtmlBlock("a\r\n中")).toBe(hashUiHtmlBlock("a\n中"));
    expect(replaceUiHtmlBlock("~~~~ui-html", 0, "<p>data</p>")).toBe("~~~~ui-html\n<p>data</p>\n~~~~");
    expect(stripInteractiveUiForCopy(source, (title) => `[${title || "card"}]`)).toContain("example");
    expect(validateUiHtmlClient("<script>fetch('/x')")).toEqual(expect.arrayContaining([
      expect.objectContaining({ code: "external_resource" }), expect.objectContaining({ code: "unclosed_critical_tag" }),
    ]));
  });

  it("checks script network APIs and critical tag closure without lexical false positives", () => {
    for (const valid of [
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
    ]) {
      expect(validateUiHtmlClient(valid)).toEqual([]);
    }
    for (const [prefix, suffix] of [
      ["<math><annotation-xml><svg><foreignObject>", "</foreignObject></svg></annotation-xml></math>"],
      ["<svg></p>", "</svg>"],
      ["<svg></br>", "</svg>"],
      ["<svg><foreignObject><svg><g></p>", "</g></svg></foreignObject></svg>"],
    ]) {
      for (const example of [
        "<xmp><script>fetch('/example')</script></xmp>",
        "<textarea><img src='/example.png'></textarea>",
      ]) {
        expect(validateUiHtmlClient(prefix + example + suffix)).toEqual([]);
      }
      const executable = prefix + "<xmp><script>fetch('/example')</script></xmp><script>fetch('/live')</script>" + suffix;
      expect(validateUiHtmlClient(executable)).toEqual(expect.arrayContaining([
        expect.objectContaining({ code: "external_resource" }),
      ]));
    }
    for (const blocked of [
      "<script>window.fetch('/x')</script>",
      "<script>new XMLHttpRequest()</script>",
      "<script>new WebSocket(u)</script>",
      "<script>new EventSource(u)</script>",
      "<script>const r = `${fetch('/x')}`;</script>",
      "<script>const r = `${(() => { const s = `ignore fetch ${new WebSocket(u)}`; return s; })()}`;</script>",
      "<script>const u = 'https://example.com'; fetch('/x')</script>",
      "<script>const esc = (s) => s.replace(/[\"'<>&]/g, c => c); fetch('/x');</script>",
      "<script>const re = /'foo/; new WebSocket(u);</script>",
      "<script>const re = /[/*]/; fetch('/x');</script>",
      "<script>const n = a / b / c; fetch('/x');</script>",
      "<script>const n = {} / fetch('/x') / 2;</script>",
      "<script>const n = function(){} / fetch('/x') / 2;</script>",
      "<script>const n = class {} / fetch('/x') / 2;</script>",
      "<script>const n = class extends class {} {} / fetch('/x') / 2;</script>",
      "<script>const foo = () => class {}; const n = class extends foo() {} / fetch('/x') / 2;</script>",
      "<script>const n = class extends (class {}) {} / fetch('/x') / 2;</script>",
      "<script>const of = 1; const n = of / fetch('/x') / 2;</script>",
      "<script>const await = 1; const n = await / fetch('/x') / 2;</script>",
      "<script>const yield = 1; const n = yield / fetch('/x') / 2;</script>",
      "<script>for (let i = of / fetch('/x') / 2; i < 1; i++) {}</script>",
      "<script>const async = 1;\nasync\nfunction g() { const await = 1; return await / fetch('/x') / 2; }</script>",
      "<script>var await = 1; var o = { async() { return await / fetch('/x') / 2; } };</script>",
      "<script>async function outer() { const o = { m() { var await = 1; return await / fetch('/x') / 2; } }; return o.m(); }</script>",
      "<script>async function outer() { const o = { if() { var await = 1; return await / fetch('/x') / 2; } }; return o.if(); }</script>",
      "<script>function* outer() { const o = { m() { var yield = 1; return yield / fetch('/x') / 2; } }; return o.m(); }</script>",
      "<script>function* outer() { const o = { switch() { var yield = 1; return yield / fetch('/x') / 2; } }; yield o.switch(); }</script>",
      "<script>const f = async () => 1\nconst await = 1; const n = await / fetch('/x') / 2;</script>",
      "<script>var await = 1, cond = 0, x = 1; const r = cond ? async () => await x : await / fetch('/x') / 2;</script>",
      "<script>var await = 1, x = 1; const f = async () => await x\n1 ? await / fetch('/x') / 2 : 0;</script>",
      "<script>var await = 1, x = 1; const f = async () => await x\n!await / fetch('/x') / 2;</script>",
      "<script>var await = 1; async function f() { const o = { g: () => await / fetch('/x') / 2 }; return o.g(); }</script>",
      "<script>const o = { m: async function() { await /a/ / fetch('/x') / 2; } };</script>",
      "<script>const o = { m: async x => await /a/ / fetch('/x') / 2 };</script>",
      "<script>class A { x = async function() { await /a/ / fetch('/x') / 2; }; }</script>",
      "<script>var cond = false; const f = async () => cond ? x => y : await /a/ / fetch('/x') / 2;</script>",
      "<script>class A { x\n *g() { yield /a/ / fetch('/x') / 2; } }</script>",
      "<script>class A { async #m() { await /a/ / fetch('/x') / 2; } }</script>",
      "<script>class A { #m() { var await = 1; return await / fetch('/x') / 2; } }</script>",
      "<script>class A { x = class\n{ async m() { await /a/ / fetch('/x') / 2; } } }</script>",
      "<script>class A { x = class\nextends Object\n{ async m() { await /a/ / fetch('/x') / 2; } } }</script>",
      "<script>var await = 1; async function outer() { function inner(x = await / fetch('/x') / 2) {} inner(); } outer();</script>",
      "<script>var await = 1; async function outer() { const fn = function(x = await / fetch('/x') / 2) {}; fn(); } outer();</script>",
      "<script>var yield = 1; function* outer() { function inner(x = yield / fetch('/x') / 2) {} inner(); } [...outer()];</script>",
      "<script>var await = 1; async function outer() { const o = { m(x = await / fetch('/x') / 2) {} }; o.m(); } outer();</script>",
      "<script>var yield = 1; function* outer() { const o = { m(x = yield / fetch('/x') / 2) {} }; o.m(); } [...outer()];</script>",
      "<script>var await = 1; async function outer() { const o = { async(x = await / fetch('/x') / 2) {} }; o.async(); } outer();</script>",
      "<script>var await = 1; async function outer() { const o = { ['m'](x = await / fetch('/x') / 2) {} }; o.m(); } outer();</script>",
      "<script>var await = 1; async function outer() { const o = { 'm'(x = await / fetch('/x') / 2) {} }; o.m(); } outer();</script>",
      "<script>var await = 1; async function outer() { const o = { 0(x = await / fetch('/x') / 2) {} }; o[0](); } outer();</script>",
      "<script>var await = 1; async function outer() { const o = { .5() { return await / fetch('/x') / 2; } }; o[0.5](); } outer();</script>",
      "<script>var await = 1; async function outer() { const o = { 1.() { return await / fetch('/x') / 2; } }; o[1](); } outer();</script>",
      "<script>var await = 1; async function outer() { const o = { 1e-3() { return await / fetch('/x') / 2; } }; o[1e-3](); } outer();</script>",
      "<script>var await = 1; async function outer() { const o = { 1e+3() { return await / fetch('/x') / 2; } }; o[1e3](); } outer();</script>",
      "<script>var await = 1; async function outer() { const o = { 1n() { return await / fetch('/x') / 2; } }; o[1](); } outer();</script>",
      "<script>var await = 1; async function outer() { const o = { 方法(x = await / fetch('/x') / 2) {} }; o.方法(); } outer();</script>",
      "<script>var await = 1; async function outer() { const o = { \\u006d(x = await / fetch('/x') / 2) {} }; o.m(); } outer();</script>",
      "<script>var await = 1; async function outer() { class A { m(x = await / fetch('/x') / 2) {} } new A().m(); } outer();</script>",
      "<script>var await = 1; async function outer() { class A { x = await / fetch('/x') / 2; } new A(); } outer();</script>",
      "<script>var await = 1; async function outer() { class A { x\n ['m'](y = await / fetch('/x') / 2) {} } new A().m(); } outer();</script>",
      "<script>var await = 1; async function outer() { class A { x\n .5() { return await / fetch('/x') / 2; } } new A()[0.5](); } outer();</script>",
      "<script>function outer() { return function() {} / fetch('/x') / 2; }</script>",
      "<script>const y =\n class {} / fetch('/x') / 2;</script>",
      "<script>const n = 1; // explanation\u2028fetch('/x');</script>",
      "<script>// explanation\u2029new WebSocket('wss://example.com');</script>",
      "<script>const sample = \"<!--<script></script>-->\"; fetch('/x');</script>",
      "<script>//</script><!--><script>fetch('/x')</script>",
      "<!---><script>fetch('/x')</script>",
      "<!-- note --!><script>fetch('/x')</script>",
      "<textarea>text</textarea id=x><script>fetch('/x')</script>",
      "<textarea>text</textarea/><script>fetch('/x')</script>",
      "<textarea>text</textarea id=\">\"><script>fetch('/x')</script>",
      "<title>t</title id=x><script>fetch('/x')</script>",
      "<title>t</title/><script>fetch('/x')</script>",
      "<style>a{}</style id=x><script>fetch('/x')</script>",
      "<style>a{}</style/><script>fetch('/x')</script>",
      "<style>a{background:url(http://evil.test/x)}</style id=x>",
      "<xmp><script>fetch('/x')</script></xmp id=x><script>fetch('/y')</script>",
      "<svg><xmp><script>fetch('/x')</script></xmp></svg>",
      "<svg><script src='https://cdn.example/x.js'></script></svg>",
      "<svg><xmp><img src='/x'></xmp></svg>",
      "<svg><title><img src='/x'></title></svg>",
      "<svg><title><script>fetch('/x')</script></title></svg>",
      "<svg><foreignObject><script>fetch('/x')</script></foreignObject></svg>",
      "<math><mi><script>fetch('/x')</script></mi></math>",
      "<math><annotation-xml encoding='text/html'><script>fetch('/x')</script></annotation-xml></math>",
      "<svg><style>a{background:url(http://evil.test/x)}</style></svg>",
      "<svg><script><![CDATA[fetch('/x')]]></script></svg>",
      "<svg><math><mi><xmp><img src='/x'></xmp></mi></math></svg>",
      "<math><svg><title><xmp><img src='/x'></xmp></title></svg></math>",
      "<svg><math><mi><title><img src='/x'></title></svg>",
      "<math><mi><mglyph><xmp><img src='/x'></xmp></mglyph></mi></math>",
      "<math><annotation-xml encoding='text&#47;html'><script>fetch('/x')</script></annotation-xml></math>",
      "<math><annotation-xml encoding='text&#x2f;html'><script>fetch('/x')</script></annotation-xml></math>",
      "<math><annotation-xml encoding='text&sol;html'><script>fetch('/x')</script></annotation-xml></math>",
      "<math><annotation-xml encoding='text&#47;html'><script/>fetch('/x')//</annotation-xml></math>",
    ]) {
      expect(validateUiHtmlClient(blocked)).toEqual(expect.arrayContaining([
        expect.objectContaining({ code: "external_resource" }),
      ]));
    }
    for (const unclosed of [
      "<script>const a = 1",
      "<script type='module'",
      "<style>.a { color: red; }",
      "<style>a{}</style id='unclosed",
      "</script>",
      "<div>ok</div></style>",
      "<script>const a = 1;</script></script>",
      "<script>const sample = \"<!--<script>\";</script>",
      "<!<script>const a = 1;</script>",
      "<ſcript>x</script>",
      "<script\u0085>x</script>",
      "<script\ufeff>x</script>",
    ]) {
      expect(validateUiHtmlClient(unclosed)).toEqual(expect.arrayContaining([
        expect.objectContaining({ code: "unclosed_critical_tag" }),
      ]));
    }
  });

  it("shows only a compact generating status while streaming", () => {
    const { container } = render(<MarkdownCodeContext.Provider value={{ streaming: true, highlight: false, documentReadOnly: false }}>
      <MarkdownCodeBlock language="ui-html" code={html} blockIndex={0} />
    </MarkdownCodeContext.Provider>);
    expect(screen.getByRole("status")).toHaveAttribute("aria-busy", "true");
    expect(container.querySelector("iframe")).toBeNull();
    expect(container.textContent).not.toContain("<p>");
  });

  it("mounts inline content in a strict sandbox with an accessible title and natural height", async () => {
    const { container } = render(<Card />);
    const frame = await frameIn(container);
    expect(frame.getAttribute("sandbox")).toBe("allow-scripts");
    expect(frame.getAttribute("srcdoc")).toContain("connect-src 'none'");
    expect(frame).toHaveAccessibleName("Demo");
    emit(frame, { type: "ui:ready", height: 32 });
    await waitFor(() => expect(container.querySelector("[data-interactive-ui-state]")).toHaveAttribute("data-interactive-ui-state", "ready"));
    expect(frame).toHaveStyle({ height: "32px" });
    expect(container.textContent).toBe("");
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
    emit(frame, { type: "ui:resize", height: window.innerHeight * 2 });
    expect(frame).toHaveStyle({ height: `${window.innerHeight * 2}px` });
    expect(container.querySelector("iframe")).toBe(frame);
  });

  it("validates sender, instance and private submit proof and enforces cooldown", async () => {
    const { container } = render(<Card />);
    const frame = await frameIn(container);
    emit(frame, { type: "ui:fill", text: "first", instanceId: "other" });
    emit(frame, { type: "ui:fill", text: "wrong window" }, window);
    expect(actions.fillComposer).not.toHaveBeenCalled();
    emit(frame, { type: "ui:fill", text: "draft" });
    expect(actions.fillComposer).toHaveBeenCalledWith("host-a:chat:message:0", "draft");
    expect(actions.submitFromCard).not.toHaveBeenCalled();
    emit(frame, { type: "ui:submit", text: "forged", proof: "instance-is-not-proof" });
    expect(actions.submitFromCard).not.toHaveBeenCalled();
    emit(frame, { type: "ui:submit", text: "confirmed" });
    emit(frame, { type: "ui:submit", text: "duplicate" });
    expect(actions.submitFromCard).toHaveBeenCalledTimes(1);
  });

  it("updates theme without rebuilding the iframe or srcdoc", async () => {
    const { container } = render(<Card />);
    const frame = await frameIn(container);
    const doc = frame.srcdoc;
    const post = vi.spyOn(frame.contentWindow!, "postMessage");
    document.documentElement.classList.add("dark");
    await waitFor(() => expect(post).toHaveBeenCalledWith(expect.objectContaining({ type: "host:theme", dark: true }), "*"));
    expect(frame.srcdoc).toBe(doc);
    document.documentElement.classList.remove("dark");
  });

  it.each([false, true])("synchronizes the trusted document and nested iframe theme (initial dark: %s)", (dark) => {
    const source = buildInteractiveHtmlDocument({
      html, instanceId: "theme-card", submitProof: "test-proof", palette: {}, dark, initialState: null, imageLoadFailed: "Image failed to load",
    });
    const doc = new DOMParser().parseFromString(source, "text/html");
    const script = doc.querySelector("script")!;
    vi.spyOn(doc, "currentScript", "get").mockReturnValue(script);
    const host = { postMessage: vi.fn() };
    const events = { addEventListener: vi.fn() };
    new Function("document", "window", "parent", script.textContent!)(doc, events, host);
    const frame = doc.querySelector("iframe")!;
    const child = { postMessage: vi.fn() };
    Object.defineProperty(frame, "contentWindow", { value: child });
    const receive = events.addEventListener.mock.calls.find(([type]) => type === "message")![1];
    const cardDocument = frame.srcdoc;
    const expectScheme = (value: boolean) => {
      expect(doc.documentElement.style.colorScheme).toBe(value ? "dark" : "light");
      expect(frame.style.colorScheme).toBe(value ? "dark" : "light");
      expect(frame.srcdoc).toBe(cardDocument);
    };
    expect(frame.getAttribute("sandbox")).toBe("allow-scripts");
    expectScheme(dark);
    const update = { channel: "nanobot-ui-html", instanceId: "theme-card", type: "host:theme", palette: {}, dark: !dark };
    receive({ source: child, data: update });
    receive({ source: host, data: { ...update, instanceId: "other" } });
    expectScheme(dark);
    receive({ source: host, data: update });
    expectScheme(!dark);
    expect(child.postMessage).toHaveBeenLastCalledWith(update, "*");
    receive({ source: host, data: { ...update, dark } });
    expectScheme(dark);
  });

  it("repairs empty sources and counts backend attempts, then does one manual request", async () => {
    render(<Card source="" />);
    expect(await screen.findByRole("button", { name: "Retry fix" })).toBeInTheDocument();
    expect(actions.repairCard).toHaveBeenCalledWith(expect.objectContaining({
      block_index: 0, source_hash: hashUiHtmlBlock(""), mode: "auto", attempt: 1,
    }));
    fireEvent.click(screen.getByRole("button", { name: "Retry fix" }));
    await waitFor(() => expect(actions.repairCard).toHaveBeenCalledTimes(2));
    expect(actions.repairCard).toHaveBeenLastCalledWith(expect.objectContaining({ mode: "manual", attempt: 1 }));
  });

  it("does not automatically retry exhausted sources after refresh", async () => {
    const first = render(<Card source="" />);
    await screen.findByRole("button", { name: "Retry fix" });
    expect(actions.repairCard).toHaveBeenCalledTimes(1);
    first.unmount();
    render(<Card source="" />);
    await screen.findByRole("button", { name: "Retry fix" });
    expect(actions.repairCard).toHaveBeenCalledTimes(1);
  });

  it("keeps saved state and exhausted repair budgets within their gateway", async () => {
    const first = render(<Card />);
    const frame = await frameIn(first.container);
    emit(frame, { type: "ui:saveState", state: { choice: "private-choice" } });
    first.unmount();
    const failed = render(<Card source="" />);
    await screen.findByRole("button", { name: "Retry fix" });
    failed.unmount();

    actions = { ...actions, storageScope: "host-b" };
    const other = render(<Card />);
    expect((await frameIn(other.container)).srcdoc).not.toContain("private-choice");
    other.unmount();
    render(<Card source="" />);
    await waitFor(() => expect(actions.repairCard).toHaveBeenCalledTimes(2));
  });

  it("waits for the completed message to become locatable before repairing", async () => {
    const view = render(<Card source="" completed={false} />);
    await waitFor(() => expect(view.container.querySelector("[data-interactive-ui-state]")).toHaveAttribute("data-interactive-ui-state", "failed"));
    expect(actions.repairCard).not.toHaveBeenCalled();
    view.rerender(<Card source="" completed />);
    await waitFor(() => expect(actions.repairCard).toHaveBeenCalledTimes(1));
  });

  it("collapses runtime failure and remounts a repaired candidate without losing the budget", async () => {
    const next = "<!-- title: Demo --><p>Fixed data</p>";
    let resolveRepair!: (result: InteractiveUiRepairResponse) => void;
    const repairResult = new Promise<InteractiveUiRepairResponse>((resolve) => { resolveRepair = resolve; });
    function Harness() {
      const [source, setSource] = useState(html);
      const [repairCard] = useState(() => vi.fn(async () => {
        setSource(next);
        return repairResult;
      }));
      actions.repairCard = repairCard;
      return <Card source={source} />;
    }
    const { container } = render(<Harness />);
    const frame = await frameIn(container);
    emit(frame, { type: "ui:error", kind: "error", message: "runtime broken" });
    await waitFor(() => expect(container.querySelector("iframe")?.srcdoc).toContain("Fixed data"));
    expect(actions.repairCard).toHaveBeenCalledTimes(1);
    expect(actions.repairCard).toHaveBeenLastCalledWith(expect.objectContaining({ attempt: 1 }));
    const pendingInstance = details(container.querySelector("iframe")!).instanceId;
    // 父消息更新先于修复请求结算；等预算入账及最终挂载完成后，再模拟下一次运行错误。
    await act(async () => {
      resolveRepair({ ...failure(2), html: next, content: markdown(next), failure_reason: null });
      await repairResult;
    });
    await waitFor(() => expect(details(container.querySelector("iframe")!).instanceId).not.toBe(pendingInstance));
    const repaired = container.querySelector("iframe")!;
    emit(repaired, { type: "ui:error", kind: "error", message: "still broken" });
    await waitFor(() => {
      expect(actions.repairCard).toHaveBeenCalledTimes(2);
      expect(actions.repairCard).toHaveBeenLastCalledWith(expect.objectContaining({ attempt: 3 }));
    });
  });

  it("keeps archived and document cards readonly and suppresses repair buttons", async () => {
    const { container } = render(<Card source="" readonly />);
    await waitFor(() => expect(container.querySelector("[data-interactive-ui-state]")).toHaveAttribute("data-interactive-ui-state", "failed"));
    expect(actions.repairCard).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: "Retry fix" })).toBeNull();
  });

  it("uses full-message indices for identical and empty Markdown cards", async () => {
    const source = markdown(html) + "\n" + markdown(html) + "\n" + markdown("") + "\n" + markdown("");
    const { container } = render(<InteractiveUiActionsContext.Provider value={actions}>
      <InteractiveUiMessageContext.Provider value={{ messageId: "message", nodeId: "node", rawContent: source, readonly: false }}>
        <MarkdownTextRenderer highlightCode={false}>{source}</MarkdownTextRenderer>
      </InteractiveUiMessageContext.Provider>
    </InteractiveUiActionsContext.Provider>);
    await waitFor(() => expect(container.querySelectorAll("iframe")).toHaveLength(2));
    await waitFor(() => expect(actions.repairCard).toHaveBeenCalledTimes(2));
    expect(vi.mocked(actions.repairCard).mock.calls.map(([request]) => request.block_index)).toEqual([2, 3]);
  });

  it("copies card titles without removing the preview source from messages", async () => {
    const copy = vi.spyOn(clipboard, "copyTextToClipboard").mockResolvedValue(true);
    render(<MessageCopyButton message={{ id: "copy", role: "assistant", content: markdown(html), createdAt: 1 }} />);
    fireEvent.click(screen.getByRole("button", { name: "Copy" }));
    await waitFor(() => expect(copy).toHaveBeenCalledWith("Before\n[Card: Demo]\nAfter"));
  });

  it("patches live text at the same position and preserves replay identities", () => {
    const stream = createStreamClient();
    const rows: UIMessage[] = [
      { id: "user", role: "user", content: "question", createdAt: 1, turnId: "turn" },
      { id: "card", role: "assistant", content: markdown(html), createdAt: 2, turnId: "turn", turnPhase: "answer", nodeId: "node" },
      { id: "next", role: "assistant", content: "next message", createdAt: 3 },
    ];
    const { result, unmount } = renderHook(() => useNanobotStream("chat", rows), {
      wrapper: ({ children }) => <ClientProvider client={stream.client} token="test-token">{children}</ClientProvider>,
    });
    act(() => result.current.patchMessage({ id: "card" }, (row) => ({
      ...row, id: "wrong", turnId: "wrong", turnPhase: "complete", content: "repaired",
    })));
    expect(result.current.messages).toHaveLength(3);
    expect(result.current.messages[1]).toMatchObject({ id: "card", turnId: "turn", turnPhase: "answer", content: "repaired" });
    expect(result.current.messages[0]).toBe(rows[0]);
    expect(result.current.messages[2]).toBe(rows[2]);
    unmount();
    stream.client.close();
  });

  it("mounts closed ui-html blocks immediately during streaming, keeps trailing unclosed blocks pending, and preserves local-only permissions", async () => {
    const copy = vi.spyOn(clipboard, "copyTextToClipboard").mockResolvedValue(true);
    const closedBlock = "<!-- title: Live Card --><p>Ready</p>";
    const initialStream = `**Ready**<!--nb-badge:success--> Intro\n\`\`\`ui-html\n${closedBlock}\n\`\`\`\nMore text\n\`\`\`ui-html\n<p>Line 1\n<p>Line 2`;
    const renderStream = (rawContent: string, streaming = true) => (
      <InteractiveUiActionsContext.Provider value={actions}>
        <InteractiveUiMessageContext.Provider value={{ messageId: "stream-msg", turnId: "turn-1", rawContent, readonly: false, completed: !streaming }}>
          <MarkdownTextRenderer highlightCode={false} streaming={streaming} answerBadges>{rawContent}</MarkdownTextRenderer>
        </InteractiveUiMessageContext.Provider>
      </InteractiveUiActionsContext.Provider>
    );

    const view = render(renderStream(initialStream, true));
    const frame = await frameIn(view.container);
    expect(view.container.querySelectorAll("iframe")).toHaveLength(1);
    expect(frame).toHaveAccessibleName("Live Card");
    expect(screen.getByRole("status")).toHaveAttribute("aria-busy", "true");
    expect(screen.getByRole("status").textContent).toContain("2");

    // 已闭合块在流式期间支持本地交互（ready/resize/saveState/copy），并阻止 fill/submit
    const initialInstance = details(frame).instanceId;
    emit(frame, { type: "ui:ready", height: 180 });
    await waitFor(() => expect(view.container.querySelector("[data-interactive-ui-state]")).toHaveAttribute("data-interactive-ui-state", "ready"));
    expect(frame).toHaveStyle({ height: "180px" });
    emit(frame, { type: "ui:saveState", state: { tab: "details" } });
    expect(localStorage.getItem("nanobot:ui-html:state:host-a:chat:stream-msg:0")).toContain("details");
    emit(frame, { type: "ui:copy", text: "copied during stream" });
    await waitFor(() => expect(copy).toHaveBeenCalledWith("copied during stream"));
    emit(frame, { type: "ui:fill", text: "blocked fill" });
    emit(frame, { type: "ui:submit", text: "blocked submit" });
    expect(actions.fillComposer).not.toHaveBeenCalled();
    expect(actions.submitFromCard).not.toHaveBeenCalled();

    // 后续追加流式正文与未闭合块内容时，已挂载卡片不重建 iframe
    const extendedStream = `${initialStream}\n<p>Line 3`;
    view.rerender(renderStream(extendedStream, true));
    expect(view.container.querySelector("iframe")).toBe(frame);
    expect(details(view.container.querySelector("iframe")!).instanceId).toBe(initialInstance);
    expect(screen.getByRole("status").textContent).toContain("3");
  });

  it("defers auto-repair without exhausting budget when a closed block fails during streaming", async () => {
    const view = render(<Card source={html} completed={false} streaming />);
    const frame = await frameIn(view.container);
    emit(frame, { type: "ui:error", kind: "error", message: "stream runtime failure" });
    await waitFor(() => expect(view.container.querySelector("[data-interactive-ui-state]")).toHaveAttribute("data-interactive-ui-state", "failed"));
    expect(actions.repairCard).not.toHaveBeenCalled();
    // 流式尚未结束时隐藏重型失败终态与源码折叠，且不提前写入重试耗尽标记
    expect(screen.getByRole("status")).toHaveAttribute("aria-busy", "true");
    expect(view.container.querySelector("details")).toBeNull();
    expect(screen.queryByRole("button", { name: "Retry fix" })).toBeNull();
    expect(Object.keys(localStorage).some((key) => key.startsWith("nanobot:ui-html:repair-exhausted:"))).toBe(false);

    // 流式结束且消息完成后自动衔接修复，不闪现重试终态按钮
    view.rerender(<Card source={html} completed streaming={false} />);
    await waitFor(() => expect(actions.repairCard).toHaveBeenCalledTimes(1));
    expect(actions.repairCard).toHaveBeenLastCalledWith(expect.objectContaining({
      mode: "auto", attempt: 1, error_summary: expect.stringContaining("stream runtime failure"),
    }));
  });

  it("remembers stable card heights across remounts and reloads and isolates by content hash and scope", async () => {
    const first = render(<Card />);
    const frame = await frameIn(first.container);
    expect(frame).toHaveStyle({ height: "80px" });
    emit(frame, { type: "ui:ready", height: 240 });
    await waitFor(() => expect(first.container.querySelector("[data-interactive-ui-state]")).toHaveAttribute("data-interactive-ui-state", "ready"));
    emit(frame, { type: "ui:resize", height: 315.4 });
    expect(frame).toHaveStyle({ height: "315.4px" });
    // 卸载时立即落盘节流中的最新高度
    first.unmount();

    // 同会话二次挂载直接命中内存高度缓存，不回落 80px
    const second = render(<Card />);
    expect(await frameIn(second.container)).toHaveStyle({ height: "316px" });
    second.unmount();

    // 清空内存缓存模拟刷新页面，直接从 localStorage 恢复记忆高度
    clearInteractiveHtmlHeightCache();
    const reloaded = render(<Card />);
    expect(await frameIn(reloaded.container)).toHaveStyle({ height: "316px" });
    reloaded.unmount();

    // 内容变化后哈希不同，不复用旧高度
    const changed = render(<Card source="<!-- title: Demo --><p>Changed</p>" />);
    expect(await frameIn(changed.container)).toHaveStyle({ height: "80px" });
    changed.unmount();

    // 不同网关作用域隔离高度缓存
    actions = { ...actions, storageScope: "host-b" };
    const otherScope = render(<Card />);
    expect(await frameIn(otherScope.container)).toHaveStyle({ height: "80px" });
    otherScope.unmount();

    // localStorage 中的非法高度值（含超大整数）安全回退默认 80px
    clearInteractiveHtmlHeightCache();
    actions = { ...actions, storageScope: "host-a" };
    const key = `nanobot:ui-html:height:host-a:chat:message:0:${hashUiHtmlBlock(html)}`;
    for (const invalid of [0, -20, 12.5, 1e308, 200_000, "300", null]) {
      localStorage.setItem(key, JSON.stringify({ time: Date.now(), value: invalid }));
      clearInteractiveHtmlHeightCache();
      const invalidView = render(<Card />);
      expect(await frameIn(invalidView.container)).toHaveStyle({ height: "80px" });
      invalidView.unmount();
    }
  });

  it("recycles offscreen ready iframes with hysteresis against the scroll root, flushes unsaved state before hibernate, and never hibernates non-ready cards", async () => {
    type ObserverRecord = {
      root: Element | Document | null;
      rootMargin: string;
      callback: IntersectionObserverCallback;
      target: Element | null;
      disconnected: boolean;
    };
    const observers: ObserverRecord[] = [];
    vi.stubGlobal("IntersectionObserver", class {
      private record: ObserverRecord;
      constructor(callback: IntersectionObserverCallback, options?: IntersectionObserverInit) {
        this.record = { root: options?.root ?? null, rootMargin: options?.rootMargin ?? "", callback, target: null, disconnected: false };
        observers.push(this.record);
      }
      observe(element: Element) {
        this.record.target = element;
      }
      disconnect() {
        this.record.disconnected = true;
      }
    });
    const notify = (record: ObserverRecord, isIntersecting: boolean) => {
      act(() => {
        record.callback([{ isIntersecting, target: record.target! } as IntersectionObserverEntry], {} as IntersectionObserver);
      });
    };
    const latestObservers = () => {
      const active = observers.filter((item) => !item.disconnected);
      return {
        mount: active.find((item) => item.rootMargin === "200px")!,
        keepAlive: active.find((item) => item.rootMargin.includes("1600px"))!,
      };
    };

    const scrollerRef = { current: null as HTMLDivElement | null };
    const contentRef = { current: null as HTMLDivElement | null };
    const ThreadCard = ({ source = html }: { source?: string }) => (
      <div ref={(el) => { scrollerRef.current = el; }} className="thread-message-viewport overflow-hidden" data-testid="thread-message-region">
        <div ref={(el) => { contentRef.current = el; }}>
          <DiffViewportContext.Provider value={{ scroller: scrollerRef as RefObject<HTMLElement>, content: contentRef as RefObject<HTMLElement> }}>
            <Card source={source} />
          </DiffViewportContext.Provider>
        </div>
      </div>
    );

    const view = render(<ThreadCard />);
    const scrollContainer = screen.getByTestId("thread-message-region");
    const { mount, keepAlive } = latestObservers();
    expect(mount).toBeDefined();
    expect(keepAlive).toBeDefined();
    // 两个观察器共享实际会话滚动容器作为 root（即便当前处于 overflow-hidden 初始态）
    expect(mount.root).toBe(scrollContainer);
    expect(keepAlive.root).toBe(scrollContainer);

    // 初始 idle 态离开远视口不会触发异常
    notify(keepAlive, false);
    expect(view.container.querySelector("iframe")).toBeNull();
    expect(screen.getByRole("status")).toBeInTheDocument();

    // 进入近视口开始挂载；mounting 态下离开远视口绝不休眠卸载
    notify(mount, true);
    const firstFrame = await frameIn(view.container);
    notify(keepAlive, false);
    expect(view.container.querySelector("iframe")).toBe(firstFrame);
    expect(view.container.querySelector("[data-interactive-ui-state]")).toHaveAttribute("data-interactive-ui-state", "mounting");

    // 回到视口内并就绪
    notify(keepAlive, true);
    emit(firstFrame, { type: "ui:ready", height: 260 });
    await waitFor(() => expect(view.container.querySelector("[data-interactive-ui-state]")).toHaveAttribute("data-interactive-ui-state", "ready"));

    // 仅离开近视口（仍在远视口保活区内）不卸载 iframe（滞回防抖）
    notify(mount, false);
    expect(view.container.querySelector("iframe")).toBe(firstFrame);

    // 离开远视口保活区 -> 先发送 host:flushState 刷盘，尚未收到回执前不得销毁 iframe
    const postSpy = vi.spyOn(firstFrame.contentWindow!, "postMessage");
    notify(keepAlive, false);
    expect(view.container.querySelector("iframe")).toBe(firstFrame);
    const firstFlushCall = postSpy.mock.calls.find(([msg]) => (msg as { type?: string } | null)?.type === "host:flushState");
    expect(firstFlushCall).toBeDefined();
    const firstFlushId = (firstFlushCall![0] as { flushId: string }).flushId;

    // 刷盘途中用户滚回保活区 -> 取消休眠，迟到的旧 ui:stateFlushed 不得误卸载
    notify(keepAlive, true);
    emit(firstFrame, { type: "ui:stateFlushed", flushId: firstFlushId });
    expect(view.container.querySelector("iframe")).toBe(firstFrame);

    // 再次离开远视口 -> 收到未落盘输入状态的 ui:saveState 与 ui:stateFlushed 后再卸载并保留等高静默占位
    postSpy.mockClear();
    notify(keepAlive, false);
    const secondFlushCall = postSpy.mock.calls.find(([msg]) => (msg as { type?: string } | null)?.type === "host:flushState");
    expect(secondFlushCall).toBeDefined();
    const secondFlushId = (secondFlushCall![0] as { flushId: string }).flushId;
    // 不匹配的 flushId 回执不得提前卸载 iframe
    emit(firstFrame, { type: "ui:stateFlushed", flushId: "wrong-flush-id" });
    expect(view.container.querySelector("iframe")).toBe(firstFrame);
    emit(firstFrame, { type: "ui:saveState", state: { __nb_v: 1, user: null, controls: { tabs: { "idx:0": "b" }, inputs: { "id:note": "edited" } } } });
    emit(firstFrame, { type: "ui:stateFlushed", flushId: secondFlushId });

    expect(view.container.querySelector("iframe")).toBeNull();
    expect(view.container.querySelector("[data-interactive-ui-state]")).toHaveAttribute("data-interactive-ui-state", "ready");
    expect(screen.queryByRole("status")).toBeNull();
    expect(view.container.textContent).toBe("");
    const placeholder = view.container.querySelector<HTMLElement>('[aria-hidden="true"]:not([data-nb-mono-font])');
    expect(placeholder).toHaveStyle({ height: "260px" });

    // 仅回到远视口但不进入近视口时不提前重建
    notify(keepAlive, true);
    expect(view.container.querySelector("iframe")).toBeNull();

    // 重新进入近视口 -> 以记忆高度与休眠前刷盘的最新状态无缝重建
    notify(mount, true);
    const wokenFrame = await frameIn(view.container);
    expect(wokenFrame).not.toBe(firstFrame);
    expect(wokenFrame).toHaveStyle({ height: "260px" });
    expect(wokenFrame.srcdoc).toContain("idx:0");
    expect(wokenFrame.srcdoc).toContain("edited");

    // 新 iframe 尚未 ui:ready 之前收到偏小的 ui:resize 不得塌陷当前高度
    emit(wokenFrame, { type: "ui:resize", height: 30 });
    expect(wokenFrame).toHaveStyle({ height: "260px" });

    // ui:ready 到达后平滑接管并回到 ready
    emit(wokenFrame, { type: "ui:ready", height: 270 });
    await waitFor(() => expect(view.container.querySelector("[data-interactive-ui-state]")).toHaveAttribute("data-interactive-ui-state", "ready"));
    expect(wokenFrame).toHaveStyle({ height: "270px" });

    // 若 iframe 未响应 host:flushState，超时兜底仍会完成休眠卸载
    notify(keepAlive, false);
    expect(view.container.querySelector("iframe")).toBe(wokenFrame);
    await waitFor(() => expect(view.container.querySelector("iframe")).toBeNull(), { timeout: 1500 });

    // 源码变化时断开旧观察器并重建新观察器
    view.rerender(<ThreadCard source="<!-- title: Demo --><p>Updated</p>" />);
    expect(mount.disconnected).toBe(true);
    expect(keepAlive.disconnected).toBe(true);
    const nextObs = latestObservers();
    expect(nextObs.mount).toBeDefined();
    expect(nextObs.keepAlive).toBeDefined();
    expect(nextObs.mount.root).toBe(scrollContainer);
    expect(nextObs.keepAlive.root).toBe(scrollContainer);

    // 卸载时清理当前观察器
    view.unmount();
    expect(nextObs.mount.disconnected).toBe(true);
    expect(nextObs.keepAlive.disconnected).toBe(true);

    // 文件预览滚动容器与通用 overflow-y: auto 祖先同样作为两个观察器的共享 root
    const previewView = render(<div data-file-preview-scroll><Card /></div>);
    const previewObs = latestObservers();
    expect(previewObs.mount.root).toBe(previewView.container.firstElementChild);
    expect(previewObs.keepAlive.root).toBe(previewView.container.firstElementChild);
    previewView.unmount();

    const customScrollView = render(<div style={{ overflowY: "auto" }}><Card /></div>);
    const customObs = latestObservers();
    expect(customObs.mount.root).toBe(customScrollView.container.firstElementChild);
    expect(customObs.keepAlive.root).toBe(customScrollView.container.firstElementChild);
    customScrollView.unmount();

    // failed 态不会被远视口离开误休眠
    const failedView = render(<Card source="" readonly />);
    const failedObs = latestObservers();
    notify(failedObs.mount, true);
    await waitFor(() => expect(failedView.container.querySelector("[data-interactive-ui-state]")).toHaveAttribute("data-interactive-ui-state", "failed"));
    notify(failedObs.keepAlive, false);
    expect(failedView.container.querySelector("[data-interactive-ui-state]")).toHaveAttribute("data-interactive-ui-state", "failed");
    expect(screen.getByRole("status")).toBeInTheDocument();
    failedView.unmount();
  });
});

interface BridgeHostMessage {
  channel: string;
  instanceId: string;
  type: string;
  [key: string]: unknown;
}

function mountCardBridge(cardHtml: string, initialState: unknown = null, beforeDomReady?: (doc: Document, win: Record<string, unknown>) => void) {
  const wrapper = buildInteractiveHtmlDocument({
    html: cardHtml, instanceId: "card-1", submitProof: "proof-1", palette: {}, dark: false, initialState, imageLoadFailed: "Image failed",
  });
  const cardDocument = JSON.parse(/const cardDocument = (.*);/.exec(wrapper)![1]) as string;
  const doc = new DOMParser().parseFromString(cardDocument, "text/html");
  const bridgeScript = doc.head.querySelector("script")!;
  vi.spyOn(doc, "currentScript", "get").mockReturnValue(bridgeScript);

  const docListeners = new Map<string, Array<(event: unknown) => void>>();
  const winListeners = new Map<string, Array<(event: unknown) => void>>();
  const addListener = (map: Map<string, Array<(event: unknown) => void>>) => (type: string, fn: (event: unknown) => void) => {
    const list = map.get(type) ?? [];
    list.push(fn);
    map.set(type, list);
  };
  const docProxy = new Proxy(doc, {
    get(target, prop, receiver) {
      if (prop === "addEventListener") return addListener(docListeners);
      const value = Reflect.get(target, prop, receiver);
      return typeof value === "function" ? value.bind(target) : value;
    },
  });
  const win: Record<string, unknown> = {
    addEventListener: addListener(winListeners),
  };
  const posted: BridgeHostMessage[] = [];
  const parent = { postMessage: (msg: BridgeHostMessage) => posted.push(msg) };
  class FakeResizeObserver {
    observe() {}
    disconnect() {}
  }

  new Function("document", "window", "parent", "ResizeObserver", "requestAnimationFrame", bridgeScript.textContent!)(
    docProxy, win, parent, FakeResizeObserver, (cb: () => void) => cb(),
  );

  // 模拟卡片体内的同步脚本（位于 DOMContentLoaded 之前执行）
  beforeDomReady?.(doc, win);
  const fireDoc = (type: string, event: Record<string, unknown> = {}) => {
    for (const fn of docListeners.get(type) ?? []) fn({ type, eventPhase: 2, preventDefault: vi.fn(), ...event });
  };
  const fireWin = (type: string, event: Record<string, unknown> = {}) => {
    for (const fn of winListeners.get(type) ?? []) fn({ type, ...event });
  };
  fireDoc("DOMContentLoaded");

  return {
    cardDocument, doc, win, posted,
    api: win.nanobot as { fill: (t: string) => void; submit: (t: string) => boolean; copy: (t: string) => void; saveState: (s: unknown) => void; loadState: () => unknown },
    click: (target: Element, isTrusted = true) => fireDoc("click", { target, isTrusted, button: 0 }),
    input: (target: Element, isTrusted = true) => fireDoc("input", { target, isTrusted }),
    change: (target: Element, isTrusted = true) => fireDoc("change", { target, isTrusted }),
    toggle: (target: Element, isTrusted = true) => fireDoc("toggle", { target, isTrusted }),
    pagehide: () => fireWin("pagehide"),
    hostMessage: (data: Record<string, unknown>, source: unknown = parent) =>
      fireWin("message", { source, data: { channel: "nanobot-ui-html", instanceId: "card-1", ...data } }),
    lastSavedState: () => [...posted].reverse().find((m) => m.type === "ui:saveState")?.state,
  };
}

describe("host-template micro-framework enhancements", () => {
  it("provides low-specificity container last-child margin resets, figure defaults and pure CSS primitives", () => {
    const { cardDocument } = mountCardBridge("<p>demo</p>");
    expect(cardDocument).toContain(":where(#nb-root,.nb-card,.nb-callout,.nb-panel,.nb-stack,.nb-split > *,figure,details,.nb-step,.nb-diff) > :is(p,ul,ol,h1,h2,h3,h4,table):last-child { margin-bottom: 0; }");
    expect(cardDocument).toMatch(/(^|\n)figure \{ margin: 0; display: grid;/);
    expect(cardDocument).toMatch(/(^|\n)figcaption \{ color: var\(--nb-muted\);/);
    for (const pattern of [
      /(^|\n)\.nb-split \{/,
      /(^|\n)\.nb-kv \{/,
      /(^|\n)\.nb-kv-row \{/,
      /(^|\n)\.nb-kv-key \{/,
      /(^|\n)\.nb-kv-val \{/,
      /(^|\n)\.nb-diff \{/,
      /(^|\n)\.nb-diff-add \{/,
      /(^|\n)\.nb-diff-del \{/,
      /(^|\n)\.nb-steps \{/,
      /(^|\n)\.nb-step \{/,
      /(^|\n)\.nb-chip \{/,
      /(^|\n)\.nb-chip\[aria-pressed=true\][^{]*\{/,
    ]) {
      expect(cardDocument).toMatch(pattern);
    }
  });

  it("unwraps legacy and v1 envelope states without exposing internal envelope fields and protects user budget", () => {
    const legacy = mountCardBridge("<p>legacy</p>", { hours: "5" });
    expect(legacy.api.loadState()).toEqual({ hours: "5" });
    expect(legacy.win.__NANOBOT_INITIAL_STATE__).toEqual({ hours: "5" });

    const envInput = { __nb_v: 1, user: { plan: "pro" }, controls: { details: { "idx:0": true } } };
    const env = mountCardBridge("<details><summary>More</summary><p>Body</p></details>", envInput);
    expect(env.api.loadState()).toEqual({ plan: "pro" });
    expect(env.win.__NANOBOT_INITIAL_STATE__).toEqual({ plan: "pro" });
    expect(env.doc.querySelector("details")!.open).toBe(true);

    // 卡片保存 user 时保留既有 controls
    env.api.saveState({ plan: "max" });
    expect(env.lastSavedState()).toEqual({ __nb_v: 1, user: { plan: "max" }, controls: { details: { "idx:0": true } } });

    // user + controls 超 32768 字节时先丢弃 controls 保住 user；此时控件更新不得挤掉 user
    const nearLimit = "a".repeat(32720);
    env.api.saveState(nearLimit);
    expect(env.lastSavedState()).toEqual({ __nb_v: 1, user: nearLimit, controls: null });

    const beforeToggleCount = env.posted.filter((m) => m.type === "ui:saveState").length;
    const detailsEl = env.doc.querySelector("details")!;
    detailsEl.open = false;
    env.toggle(detailsEl, true);
    expect(env.posted.filter((m) => m.type === "ui:saveState")).toHaveLength(beforeToggleCount);

    // 预算释放后应采集最新 DOM 控件态，而非复活降级前的旧快照
    env.api.saveState({ plan: "small" });
    expect(env.lastSavedState()).toEqual({ __nb_v: 1, user: { plan: "small" }, controls: { details: { "idx:0": false } } });

    // user 自身超 32768 字节时放弃发送
    const afterRecoverCount = env.posted.filter((m) => m.type === "ui:saveState").length;
    env.api.saveState("b".repeat(32800));
    expect(env.posted.filter((m) => m.type === "ui:saveState")).toHaveLength(afterRecoverCount);
  });

  it("supports scoped and root-fallback declarative filtering with comma/space tags and all/* wildcards", () => {
    const { doc, click } = mountCardBridge(`
      <button id="root-all" class="nb-chip" data-nb-filter="all" aria-pressed="true">Root All</button>
      <button id="root-tech" class="nb-chip" data-nb-filter="tech">Root Tech</button>
      <div id="r1" data-nb-filter-item="tech, ai">Root 1</div>
      <div id="r2" data-nb-filter-item="design">Root 2</div>
      <div data-nb-filter-group="g1">
        <button class="nb-chip" data-nb-filter="ALL" aria-pressed="true">All</button>
        <button class="nb-chip" data-nb-filter="food">Food</button>
        <button class="nb-chip" data-nb-filter="*">Star</button>
        <div id="i1" data-nb-filter-item="food, nature">Item 1</div>
        <div id="i2" data-nb-filter-item="museum  history">Item 2</div>
      </div>
      <div data-nb-filter-group="g2">
        <button class="nb-chip" data-nb-filter="fast">Fast</button>
        <div id="i3" data-nb-filter-item="slow">Item 3</div>
      </div>
    `);
    const rootTech = doc.getElementById("root-tech")!;
    const rootAll = doc.getElementById("root-all")!;
    const r1 = doc.getElementById("r1") as HTMLElement;
    const r2 = doc.getElementById("r2") as HTMLElement;
    const g1Food = doc.querySelector('[data-nb-filter="food"]')!;
    const g1All = doc.querySelector('[data-nb-filter="ALL"]')!;
    const g1Star = doc.querySelector('[data-nb-filter="*"]')!;
    const i1 = doc.getElementById("i1") as HTMLElement;
    const i2 = doc.getElementById("i2") as HTMLElement;
    const i3 = doc.getElementById("i3") as HTMLElement;

    // 根作用域筛选仅作用于未包裹在 data-nb-filter-group 内的按钮与条目
    click(rootTech);
    expect(rootTech.getAttribute("aria-pressed")).toBe("true");
    expect(rootAll.getAttribute("aria-pressed")).toBe("false");
    expect(r1.hidden).toBe(false);
    expect(r2.hidden).toBe(true);
    expect(i1.hidden).toBe(false);
    expect(i2.hidden).toBe(false);
    expect(i3.hidden).toBe(false);

    click(g1Food);
    expect(g1Food.getAttribute("aria-pressed")).toBe("true");
    expect(g1All.getAttribute("aria-pressed")).toBe("false");
    expect(i1.hidden).toBe(false);
    expect(i2.hidden).toBe(true);
    expect(i3.hidden).toBe(false);
    expect(r2.hidden).toBe(true);

    click(g1Star);
    expect(i1.hidden).toBe(false);
    expect(i2.hidden).toBe(false);
  });

  it("syncs declarative bindings via textContent only and enforces data-nb-submit trusted click gate", () => {
    const { doc, posted, input, change, click } = mountCardBridge(`
      <input id="hrs" type="range" min="1" max="10" value="3" data-nb-bind="hours">
      <input id="opt" type="checkbox" data-nb-bind="vip" data-nb-on="VIP" data-nb-off="Standard" checked>
      <input id="r1" type="radio" name="tier" value="lite" data-nb-bind="tier">
      <input id="r2" type="radio" name="tier" value="pro" data-nb-bind="tier" checked>
      <input id="note" type="text" value="<b>safe</b>" data-nb-bind="note">
      <output id="out-plain" data-nb-out="hours"></output>
      <output id="out-tpl" data-nb-out="hours" data-nb-template="{v}h / {vip} / {tier} / {note}"></output>
      <button id="fill-btn" data-nb-fill-template="Draft {hours}h {vip} {tier}">Fill</button>
      <button id="submit-no-gate" data-nb-submit-template="Blocked {hours}">No Gate</button>
      <button id="submit-ok" data-nb-submit="" data-nb-submit-template="Send {hours}h {vip} {tier}">Send</button>
    `);
    const outPlain = doc.getElementById("out-plain")!;
    const outTpl = doc.getElementById("out-tpl")!;
    expect(outPlain.textContent).toBe("3");
    expect(outTpl.textContent).toBe("3h / VIP / pro / <b>safe</b>");
    expect(outTpl.querySelector("b")).toBeNull();

    const hrs = doc.getElementById("hrs") as HTMLInputElement;
    hrs.value = "7";
    input(hrs);
    const opt = doc.getElementById("opt") as HTMLInputElement;
    opt.checked = false;
    change(opt);
    const r1 = doc.getElementById("r1") as HTMLInputElement;
    const r2 = doc.getElementById("r2") as HTMLInputElement;
    r1.checked = true;
    r2.checked = false;
    change(r1);
    expect(outPlain.textContent).toBe("7");
    expect(outTpl.textContent).toBe("7h / Standard / lite / <b>safe</b>");

    click(doc.getElementById("fill-btn")!, true);
    expect(posted.find((m) => m.type === "ui:fill")).toMatchObject({ text: "Draft 7h Standard lite" });

    // 未带 data-nb-submit 绝不可触发提交
    click(doc.getElementById("submit-no-gate")!, true);
    // 带 data-nb-submit 但非真实点击（isTrusted=false）绝不可触发提交
    click(doc.getElementById("submit-ok")!, false);
    expect(posted.filter((m) => m.type === "ui:submit")).toHaveLength(0);

    // 带 data-nb-submit 且真实点击放行提交
    click(doc.getElementById("submit-ok")!, true);
    expect(posted.filter((m) => m.type === "ui:submit")).toEqual([
      expect.objectContaining({ type: "ui:submit", text: "Send 7h Standard lite", proof: "proof-1" }),
    ]);
  });

  it("auto-persists and restores tabs, filters, details and form controls without triggering actions", () => {
    vi.useFakeTimers();
    try {
      const cardMarkup = `
        <div class="nb-tabs" id="t1">
          <button class="nb-tab" data-nb-tab="a" aria-selected="true">A</button>
          <button class="nb-tab" data-nb-tab="b">B</button>
          <section data-nb-panel="a">Panel A</section>
          <section data-nb-panel="b" hidden>Panel B</section>
        </div>
        <div data-nb-filter-group="cat">
          <button class="nb-chip" data-nb-filter="all" aria-pressed="true">All</button>
          <button class="nb-chip" data-nb-filter="dev">Dev</button>
          <div id="fi1" data-nb-filter-item="dev">Dev item</div>
          <div id="fi2" data-nb-filter-item="ops">Ops item</div>
        </div>
        <details id="d1"><summary>Details</summary><p>More</p></details>
        <input id="rng" type="range" min="1" max="10" value="2" data-nb-bind="rng">
        <output id="rng-out" data-nb-out="rng" data-nb-template="val={v}"></output>
        <input id="chk" type="checkbox">
        <select id="sel"><option value="x" selected>X</option><option value="y">Y</option></select>
        <textarea id="txt">init</textarea>
        <input id="pwd" type="password" value="secret">
        <input id="hid" type="hidden" value="token">
      `;
      const first = mountCardBridge(cardMarkup);

      first.click(first.doc.querySelector('[data-nb-tab="b"]')!, true);
      first.click(first.doc.querySelector('[data-nb-filter="dev"]')!, true);
      const det = first.doc.getElementById("d1") as HTMLDetailsElement;
      det.open = true;
      first.toggle(det, true);

      // 高频 input 走防抖
      const rng = first.doc.getElementById("rng") as HTMLInputElement;
      const beforeInputSaves = first.posted.filter((m) => m.type === "ui:saveState").length;
      rng.value = "5";
      first.input(rng, true);
      rng.value = "8";
      first.input(rng, true);
      expect(first.posted.filter((m) => m.type === "ui:saveState")).toHaveLength(beforeInputSaves);
      vi.advanceTimersByTime(150);
      expect(first.posted.filter((m) => m.type === "ui:saveState")).toHaveLength(beforeInputSaves + 1);

      const chk = first.doc.getElementById("chk") as HTMLInputElement;
      chk.checked = true;
      first.change(chk, true);
      const sel = first.doc.getElementById("sel") as HTMLSelectElement;
      sel.value = "y";
      first.change(sel, true);
      const txt = first.doc.getElementById("txt") as HTMLTextAreaElement;
      txt.value = "updated";
      first.change(txt, true);

      const saved = first.lastSavedState() as { __nb_v: number; user: unknown; controls: { inputs: Record<string, unknown> } };
      expect(saved.__nb_v).toBe(1);
      expect(saved.user).toBeNull();
      expect(saved.controls.inputs["id:pwd"]).toBeUndefined();
      expect(saved.controls.inputs["id:hid"]).toBeUndefined();

      // 重建文档并传入上次保存的信封，验证无感恢复与绑定刷新
      const second = mountCardBridge(cardMarkup, saved);
      expect(second.doc.querySelector('[data-nb-tab="b"]')!.getAttribute("aria-selected")).toBe("true");
      expect((second.doc.querySelector('[data-nb-panel="b"]') as HTMLElement).hidden).toBe(false);
      expect((second.doc.querySelector('[data-nb-panel="a"]') as HTMLElement).hidden).toBe(true);
      expect(second.doc.querySelector('[data-nb-filter="dev"]')!.getAttribute("aria-pressed")).toBe("true");
      expect((second.doc.getElementById("fi1") as HTMLElement).hidden).toBe(false);
      expect((second.doc.getElementById("fi2") as HTMLElement).hidden).toBe(true);
      expect((second.doc.getElementById("d1") as HTMLDetailsElement).open).toBe(true);
      expect((second.doc.getElementById("rng") as HTMLInputElement).value).toBe("8");
      expect(second.doc.getElementById("rng-out")!.textContent).toBe("val=8");
      expect((second.doc.getElementById("chk") as HTMLInputElement).checked).toBe(true);
      expect((second.doc.getElementById("sel") as HTMLSelectElement).value).toBe("y");
      expect((second.doc.getElementById("txt") as HTMLTextAreaElement).value).toBe("updated");
      expect(second.posted.filter((m) => m.type === "ui:fill" || m.type === "ui:submit")).toHaveLength(0);
    } finally {
      vi.useRealTimers();
    }
  });

  it("does not overwrite controls already modified by card script when user state is present", () => {
    const markup = `
      <input id="hours" type="range" min="1" max="8" value="2">
      <input id="extra" type="text" value="default">
      <details id="det"><summary>Info</summary><p>Detail</p></details>
    `;
    const envelope = {
      __nb_v: 1,
      user: { hours: "7" },
      controls: {
        details: { "id:det": true },
        inputs: { "id:hours": "4", "id:extra": "restored" },
      },
    };
    const mounted = mountCardBridge(markup, envelope, (doc, win) => {
      const saved = (win.nanobot as { loadState: () => { hours: string } | null }).loadState();
      if (saved) (doc.getElementById("hours") as HTMLInputElement).value = saved.hours;
    });
    expect((mounted.doc.getElementById("hours") as HTMLInputElement).value).toBe("7");
    expect((mounted.doc.getElementById("extra") as HTMLInputElement).value).toBe("restored");
    expect((mounted.doc.getElementById("det") as HTMLDetailsElement).open).toBe(true);

    // 后续脚本 saveState 时，信封内的 controls 应反映当前 DOM 值（7），不得写回过期快照（4）
    mounted.api.saveState({ other: true });
    expect(mounted.lastSavedState()).toEqual({
      __nb_v: 1,
      user: { other: true },
      controls: {
        details: { "id:det": true },
        inputs: { "id:hours": "7", "id:extra": "restored" },
      },
    });
  });

  it("restores single select with disabled leading option or optgroup when user state is present", () => {
    const markup = `
      <select id="disabled-first">
        <option disabled value="none">请选择</option>
        <option value="a">A</option>
        <option value="b">B</option>
      </select>
      <select id="disabled-group">
        <optgroup disabled label="Locked">
          <option value="locked">Locked</option>
        </optgroup>
        <option value="x">X</option>
        <option value="y">Y</option>
      </select>
      <select id="script-owned">
        <option disabled value="none">请选择</option>
        <option value="p">P</option>
        <option value="q">Q</option>
      </select>
      <select id="listbox" size="3">
        <option value="m">M</option>
        <option value="n">N</option>
      </select>
    `;

    // 模拟用户交互并保存非空 user 状态
    const first = mountCardBridge(markup);
    const sel1 = first.doc.getElementById("disabled-first") as HTMLSelectElement;
    const sel2 = first.doc.getElementById("disabled-group") as HTMLSelectElement;
    const sel3 = first.doc.getElementById("script-owned") as HTMLSelectElement;
    const sel4 = first.doc.getElementById("listbox") as HTMLSelectElement;
    sel1.value = "b";
    first.change(sel1, true);
    sel2.value = "y";
    first.change(sel2, true);
    sel3.value = "p";
    first.change(sel3, true);
    sel4.value = "n";
    first.change(sel4, true);
    first.api.saveState({ keep: 1 });
    const saved = first.lastSavedState();

    // 重建：仅 script-owned 被卡片脚本显式修改为 q，其余未被脚本改动的 select 均应按保存值恢复
    const second = mountCardBridge(markup, saved, (doc) => {
      (doc.getElementById("script-owned") as HTMLSelectElement).value = "q";
    });
    expect((second.doc.getElementById("disabled-first") as HTMLSelectElement).value).toBe("b");
    expect((second.doc.getElementById("disabled-group") as HTMLSelectElement).value).toBe("y");
    expect((second.doc.getElementById("script-owned") as HTMLSelectElement).value).toBe("q");
    expect((second.doc.getElementById("listbox") as HTMLSelectElement).value).toBe("n");
  });

  it("flushes debounced control edits immediately before acknowledging host:flushState", () => {
    vi.useFakeTimers();
    try {
      const markup = '<input id="draft" type="text" value="original">';
      const first = mountCardBridge(markup);
      const inputEl = first.doc.getElementById("draft") as HTMLInputElement;

      // 无未落盘编辑时，host:flushState 仅回复 ui:stateFlushed，不发出多余 ui:saveState
      first.hostMessage({ type: "host:flushState", flushId: "idle-flush" });
      expect(first.posted.filter((m) => m.type === "ui:saveState")).toHaveLength(0);
      expect(first.posted.at(-1)).toMatchObject({ type: "ui:stateFlushed", flushId: "idle-flush" });

      // 模拟用户输入 original -> edited 但尚未触发 change，150ms 防抖仍未触发
      inputEl.value = "edited";
      first.input(inputEl, true);
      expect(first.posted.filter((m) => m.type === "ui:saveState")).toHaveLength(0);

      // 非 parent 来源或错误 instanceId 的 host:flushState 必须被忽略
      const countBeforeInvalid = first.posted.length;
      first.hostMessage({ type: "host:flushState", flushId: "bad-source" }, {});
      first.hostMessage({ type: "host:flushState", flushId: "bad-instance", instanceId: "other-card" });
      expect(first.posted).toHaveLength(countBeforeInvalid);

      // 收到宿主刷盘请求时先发出包含 edited 的 ui:saveState，再发 ui:stateFlushed
      const countBefore = first.posted.length;
      first.hostMessage({ type: "host:flushState", flushId: "edit-flush" });
      const emitted = first.posted.slice(countBefore);
      expect(emitted.map((m) => m.type)).toEqual(["ui:saveState", "ui:stateFlushed"]);
      expect(emitted[1]).toMatchObject({ type: "ui:stateFlushed", flushId: "edit-flush" });

      // 已取消原防抖定时器，150ms 后不重复保存
      const saveCountAfterFlush = first.posted.filter((m) => m.type === "ui:saveState").length;
      vi.advanceTimersByTime(200);
      expect(first.posted.filter((m) => m.type === "ui:saveState")).toHaveLength(saveCountAfterFlush);

      // 用刷盘后的信封重建卡片，验证恢复为 edited
      const second = mountCardBridge(markup, first.lastSavedState());
      expect((second.doc.getElementById("draft") as HTMLInputElement).value).toBe("edited");
    } finally {
      vi.useRealTimers();
    }
  });
});
