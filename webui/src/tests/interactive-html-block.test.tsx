import { useState } from "react";
import { act, cleanup, fireEvent, render, renderHook, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import InteractiveHtmlBlock from "@/components/markdown-ui/InteractiveHtmlBlock";
import { buildInteractiveHtmlDocument } from "@/components/markdown-ui/host-template";
import { InteractiveUiActionsContext, InteractiveUiMessageContext } from "@/components/markdown-ui/context";
import { MarkdownCodeContext } from "@/components/markdown-diagrams/context";
import { MarkdownCodeBlock } from "@/components/markdown-diagrams/MarkdownCodeBlock";
import MarkdownTextRenderer from "@/components/MarkdownTextRenderer";
import { MessageCopyButton } from "@/components/MessageBubble";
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

function Card({ source = html, readonly = false, completed = true }: { source?: string; readonly?: boolean; completed?: boolean }) {
  return <InteractiveUiActionsContext.Provider value={actions}>
    <InteractiveUiMessageContext.Provider value={{ messageId: "message", nodeId: completed ? "node" : undefined, turnId: "turn", rawContent: markdown(source), readonly, completed }}>
      <MarkdownCodeContext.Provider value={{ streaming: false, highlight: false, documentReadOnly: false }}>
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
});
