import type { InteractiveUiPalette } from "./types";

export const INTERACTIVE_UI_CSP = "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src https: data: blob:; font-src data:; connect-src 'none'; form-action 'none'; base-uri 'none'; frame-ancestors 'none';";

const THEME = {
  "--nb-bg": "--card", "--nb-surface": "--muted", "--nb-surface-alt": "--secondary",
  "--nb-fg": "--foreground", "--nb-muted": "--muted-foreground", "--nb-border": "--border",
  "--nb-accent": "--primary", "--nb-accent-fg": "--primary-foreground", "--nb-danger": "--destructive",
};

export function readInteractiveUiPalette(element: HTMLElement): { palette: InteractiveUiPalette; dark: boolean } {
  const style = getComputedStyle(element);
  const palette: InteractiveUiPalette = Object.fromEntries(
    Object.entries(THEME).map(([name, host]) => [name, `hsl(${style.getPropertyValue(host).trim()})`]),
  );
  palette["--nb-link"] = style.getPropertyValue("--content-link").trim() || palette["--nb-accent"];
  palette["--nb-font-sans"] = style.fontFamily || "system-ui, sans-serif";
  const mono = element.querySelector<HTMLElement>("[data-nb-mono-font]");
  palette["--nb-font-mono"] = mono ? getComputedStyle(mono).fontFamily : "ui-monospace, SFMono-Regular, Consolas, monospace";
  palette["--nb-radius"] = "10px";
  return { palette, dark: document.documentElement.classList.contains("dark") };
}

const CSS = `
* { box-sizing: border-box; }
body { margin: 0; padding: 0; background: transparent; color: var(--nb-fg); font-family: var(--nb-font-sans); font-size: 14px; line-height: 1.6; overflow-wrap: anywhere; }
#nb-root { display: flow-root; }
h1,h2,h3,h4 { line-height: 1.3; margin: 0 0 10px; font-weight: 650; }
h1 { font-size: 1.5em; } h2 { font-size: 1.25em; } h3 { font-size: 1.1em; }
p,ul,ol { margin: 0 0 10px; } ul,ol { padding-left: 1.5em; }
table { border-collapse: collapse; width: 100%; font-size: .9em; }
th,td { padding: 8px 10px; border-bottom: 1px solid var(--nb-border); text-align: left; }
th { background: var(--nb-surface-alt); font-weight: 600; }
button,input,select,textarea { font: inherit; }
button { cursor: pointer; } button:disabled { opacity: .5; cursor: default; }
a[href] { color: var(--nb-link); text-decoration: underline; text-underline-offset: 2px; }
a[href]:focus-visible { outline: 2px solid var(--nb-link); outline-offset: 2px; }
input:not([type=range]):not([type=checkbox]):not([type=radio]),select,textarea { max-width: 100%; padding: 6px 9px; border: 1px solid var(--nb-border); border-radius: 6px; color: var(--nb-fg); background: var(--nb-bg); }
input[type=range] { width: 100%; accent-color: var(--nb-accent); }
button:focus-visible,input:focus-visible,select:focus-visible,textarea:focus-visible,summary:focus-visible { outline: 2px solid var(--nb-accent); outline-offset: 2px; }
button,.nb-btn,.nb-tab { border: 1px solid var(--nb-border); border-radius: 7px; padding: 5px 10px; background: var(--nb-surface); color: var(--nb-fg); }
button:hover:not(:disabled) { filter: brightness(.96); }
details { padding: 8px 0; } summary { cursor: pointer; font-weight: 600; }
hr,.nb-divider { border: 0; height: 1px; background: var(--nb-border); margin: 12px 0; }
code { font-family: var(--nb-font-mono); font-size: .9em; padding: 1px 4px; background: var(--nb-surface); border-radius: 4px; }
svg,img,canvas { max-width: 100%; }
.nb-image-failed { display: inline-flex; flex-direction: column; align-items: center; justify-content: center; gap: 4px; max-width: 100%; min-height: 80px; padding: 12px; vertical-align: middle; color: var(--nb-muted); background: var(--nb-surface); border-radius: var(--nb-radius); text-align: center; }
[hidden] { display: none !important; }
.nb-stack { display: flex; flex-direction: column; gap: 12px; }
.nb-row { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.nb-grid { display: grid; grid-template-columns: repeat(auto-fit,minmax(min(160px,100%),1fr)); gap: 10px; }
.nb-card { background: var(--nb-surface); border: 1px solid var(--nb-border); border-radius: var(--nb-radius); padding: 12px; }
.nb-stat { display: flex; flex-direction: column; gap: 4px; }
.nb-stat-label,.nb-muted { color: var(--nb-muted); font-size: .875em; }
.nb-stat-value { font-family: var(--nb-font-mono); font-size: 1.6em; font-weight: 700; color: var(--nb-link); }
.nb-badge { display: inline-block; border-radius: 999px; padding: 1px 8px; font-size: .8em; background: var(--nb-surface-alt); }
.nb-badge-accent { color: var(--nb-accent-fg); background: var(--nb-accent); }
.nb-badge-danger { color: var(--nb-danger); border: 1px solid currentColor; }
.nb-callout { border-left: 3px solid var(--nb-accent); padding: 8px 12px; background: var(--nb-surface); border-radius: 0 6px 6px 0; }
.nb-btn-primary { background: var(--nb-accent); color: var(--nb-accent-fg); border-color: var(--nb-accent); }
.nb-field { display: flex; flex-direction: column; gap: 5px; }
.nb-tabs { display: flex; flex-wrap: wrap; gap: 6px; }
.nb-tab[aria-selected=true] { background: var(--nb-accent); color: var(--nb-accent-fg); }
.nb-panel { flex-basis: 100%; margin-top: 6px; }
.nb-table-wrap { overflow-x: auto; }
.nb-bar { height: 9px; border-radius: 99px; background: var(--nb-surface-alt); overflow: hidden; }
.nb-bar-fill { height: 100%; width: clamp(0%,var(--v,0%),100%); background: var(--nb-accent); border-radius: inherit; }
`;

function scriptJson(value: unknown): string {
  return JSON.stringify(value ?? null).replace(/</g, "\\u003c").replace(/\u2028/g, "\\u2028").replace(/\u2029/g, "\\u2029");
}

function normalizeImageSources(html: string): string {
  const template = document.createElement("template");
  template.innerHTML = html;
  const cssImages = (css: string) => css.replace(/url\(\s*(?:"([^"]*)"|'([^']*)'|([^)]*))\s*\)/gi, (match, double, single, unquoted) => {
    const value = (double ?? single ?? unquoted).trim();
    if (!value.startsWith("//")) return match;
    const quote = double !== undefined ? '"' : single !== undefined ? "'" : "";
    return `url(${quote}https:${value}${quote})`;
  });
  const visit = (fragment: DocumentFragment) => {
    for (const element of fragment.querySelectorAll("*")) {
      const tag = element.localName.toLowerCase();
      if (element instanceof HTMLTemplateElement) visit(element.content);
      for (const attribute of element.attributes) {
        const name = attribute.name.toLowerCase();
        if ((tag === "img" && name === "src")
          || (tag === "image" && ["href", "xlink:href"].includes(name)) || name === "poster") {
          const value = attribute.value.trim();
          if (value.startsWith("//")) element.setAttribute(attribute.name, "https:" + value);
        } else if (name === "style") element.setAttribute(attribute.name, cssImages(attribute.value));
      }
      if (tag === "style") element.textContent = cssImages(element.textContent ?? "");
    }
  };
  // 只规范化渲染文档中的图像地址；inert template 不加载资源，也不改写原始回答。
  visit(template.content);
  return template.innerHTML;
}

export function buildInteractiveHtmlDocument(params: {
  html: string; instanceId: string; submitProof: string; palette: InteractiveUiPalette; dark: boolean; initialState: unknown; imageLoadFailed: string;
}): string {
  const { html, palette, dark, initialState, instanceId, submitProof, imageLoadFailed } = params;
  const cardHtml = normalizeImageSources(html);
  // 先安装桥接，随即移除携带私有凭据的节点；卡片只能使用公开 API。
  const bridge = `
(() => {
  const channel = "nanobot-ui-html", instanceId = ${scriptJson(instanceId)}, proof = ${scriptJson(submitProof)};
  const send = parent.postMessage.bind(parent);
  const initial = ${scriptJson(initialState)};
  const imageLoadFailed = ${scriptJson(imageLoadFailed)};
  document.currentScript.remove();
  let activeClick = null, submitted = false;
  const post = (type, extra) => send({ channel, instanceId, type, ...extra }, "*");
  const validText = text => typeof text === "string" && text.trim() && text.length <= 4000;
  const api = Object.freeze({
    fill(text) { if (validText(text)) post("ui:fill", { text }); },
    submit(text) {
      if (!activeClick || activeClick.eventPhase === 0 || !activeClick.isTrusted || submitted || !validText(text)) return false;
      submitted = true; post("ui:submit", { text, proof }); return true;
    },
    copy(text) { if (typeof text === "string" && text.length <= 32000) post("ui:copy", { text }); },
    saveState(state) { try { const json = JSON.stringify(state); if (new TextEncoder().encode(json).length <= 32768) post("ui:saveState", { state }); } catch {} },
    loadState() { return initial; }
  });
  Object.defineProperty(window, "nanobot", { value: api, writable: false, configurable: false });
  window.__NANOBOT_INITIAL_STATE__ = initial;
  const linkClick = event => {
    const link = event.target instanceof Element ? event.target.closest("a[href],a[xlink\\\\:href]") : null;
    if (!link) return false;
    event.preventDefault();
    if (!event.isTrusted || (event.type === "auxclick" ? event.button !== 1 : event.button !== 0)) return true;
    let value = (link.getAttribute("href") ?? link.getAttribute("xlink:href") ?? "").trim();
    if (value.length > 8192 || value.includes("\\\\") || /[\\u0000-\\u0020\\u007f]/.test(value)) return true;
    if (value.startsWith("#")) {
      try {
        const id = decodeURIComponent(value.slice(1));
        const target = document.getElementById(id);
        if (target) target.scrollIntoView();
      } catch {}
      return true;
    }
    if (value.startsWith("//")) value = "https:" + value;
    try {
      const url = new URL(value);
      if (/^https?:$/.test(url.protocol) && !url.username && !url.password) post("ui:openExternal", { url: url.href, proof });
    } catch {}
    return true;
  };
  document.addEventListener("auxclick", linkClick, true);
  document.addEventListener("click", event => {
    if (linkClick(event)) { activeClick = null; submitted = false; return; }
    const target = event.target instanceof Element ? event.target.closest("button") : null;
    activeClick = event.isTrusted && target && target.hasAttribute("data-nb-submit") ? event : null;
    submitted = false;
    if (!target) return;
    const tab = target.getAttribute("data-nb-tab");
    if (tab) {
      const group = target.closest(".nb-tabs");
      if (group) {
        group.querySelectorAll("[data-nb-tab]").forEach(button => button.setAttribute("aria-selected", String(button === target)));
        group.querySelectorAll("[data-nb-panel]").forEach(panel => panel.hidden = panel.getAttribute("data-nb-panel") !== tab);
      }
    }
    const fill = target.getAttribute("data-nb-fill"); if (fill !== null) api.fill(fill);
    const copy = target.getAttribute("data-nb-copy");
    if (copy !== null) { api.copy(copy); const label = target.textContent; target.textContent = "✓"; setTimeout(() => target.textContent = label, 1000); }
    const text = target.getAttribute("data-nb-submit"); if (text) api.submit(text);
  }, true);
  const theme = (palette, dark) => {
    Object.entries(palette).forEach(([key,value]) => { if (key.startsWith("--nb-") && typeof value === "string") document.documentElement.style.setProperty(key, value); });
    document.documentElement.style.colorScheme = dark ? "dark" : "light";
  };
  theme(${scriptJson(palette)}, ${dark});
  window.addEventListener("message", event => {
    const data = event.data;
    if (event.source === parent && data && data.channel === channel && data.instanceId === instanceId && data.type === "host:theme") theme(data.palette, data.dark);
  });
  const failedImages = new WeakMap();
  const failImage = image => {
    if (failedImages.has(image)) return;
    const box = image.getBoundingClientRect();
    const placeholder = document.createElement("span");
    placeholder.className = "nb-image-failed";
    placeholder.hidden = image.hidden;
    if (box.width || image.width) placeholder.style.width = Math.ceil(box.width || image.width) + "px";
    if (box.height || image.height) placeholder.style.minHeight = Math.ceil(box.height || image.height) + "px";
    if (image.alt) {
      const alt = document.createElement("span");
      alt.textContent = image.alt;
      placeholder.append(alt);
    }
    const label = document.createElement("span");
    label.textContent = imageLoadFailed;
    placeholder.append(label);
    failedImages.set(image, { placeholder, display: image.style.getPropertyValue("display"), priority: image.style.getPropertyPriority("display") });
    image.after(placeholder);
    image.style.setProperty("display", "none", "important");
  };
  window.addEventListener("error", event => {
    if (event.target instanceof HTMLImageElement) { failImage(event.target); return; }
    if (event.target instanceof SVGImageElement) return;
    post("ui:error", { kind: "error", message: event.message || "Resource failed to load", line: event.lineno, column: event.colno });
  }, true);
  document.addEventListener("load", event => {
    if (!(event.target instanceof HTMLImageElement)) return;
    const failed = failedImages.get(event.target);
    if (!failed) return;
    failed.placeholder.remove();
    if (failed.display) event.target.style.setProperty("display", failed.display, failed.priority);
    else event.target.style.removeProperty("display");
    failedImages.delete(event.target);
  }, true);
  window.addEventListener("unhandledrejection", event => post("ui:error", { kind: "rejection", message: String(event.reason) }));
  document.addEventListener("securitypolicyviolation", event => {
    if (event.effectiveDirective === "img-src") return;
    post("ui:error", { kind: "csp", message: "Blocked by CSP: " + event.violatedDirective });
  });
  document.addEventListener("DOMContentLoaded", () => {
    const root = document.getElementById("nb-root");
    if (!root) return post("ui:error", { kind: "blank", message: "Card root is missing" });
    root.querySelectorAll("img").forEach(image => { if (image.complete && !image.naturalWidth) failImage(image); });
    const height = () => Math.ceil(Math.max(root.getBoundingClientRect().height, root.scrollHeight));
    new ResizeObserver(() => post("ui:resize", { height: height() })).observe(root);
    requestAnimationFrame(() => {
      if (!root.innerText.trim() && !root.querySelector("svg,canvas,img,input,button,table") && root.scrollHeight < 8) post("ui:error", { kind: "blank", message: "Card rendered empty content" });
      else post("ui:ready", { height: height() });
    });
  });
})();`;
  const cardDocument = `<!doctype html><html><head><meta http-equiv="Content-Security-Policy" content="${INTERACTIVE_UI_CSP}"><meta name="referrer" content="no-referrer"><meta name="viewport" content="width=device-width, initial-scale=1"><style>${CSS}</style><script>${bridge}</script></head><body><div id="nb-root">${cardHtml}</div></body></html>`;
  // srcdoc 可在 frame-src 'none' 下加载；后续文档导航由可信父框架的 CSP 阻止。
  // 两层均使用不透明来源，卡片不能修改父框架的策略或读取桥接私有凭据。
  return `<!doctype html><html><head><meta http-equiv="Content-Security-Policy" content="${INTERACTIVE_UI_CSP} frame-src 'none';"><style>html,body{margin:0;width:100%;height:100%;overflow:hidden}iframe{display:block;border:0;width:100%;height:100%}</style></head><body><script>
(() => {
  const cardDocument = ${scriptJson(cardDocument)};
  const instanceId = ${scriptJson(instanceId)};
  const frame = document.createElement("iframe");
  const theme = dark => {
    const scheme = dark ? "dark" : "light";
    document.documentElement.style.colorScheme = scheme;
    frame.style.colorScheme = scheme;
  };
  theme(${dark});
  frame.setAttribute("sandbox", "allow-scripts");
  frame.title = "Card content";
  frame.srcdoc = cardDocument;
  const send = parent.postMessage.bind(parent);
  let loaded = false;
  frame.addEventListener("load", () => {
    if (loaded) send({ channel: "nanobot-ui-html", instanceId, type: "ui:error", kind: "navigation", message: "Card document navigation is blocked" }, "*");
    loaded = true;
  });
  window.addEventListener("message", event => {
    if (event.source === frame.contentWindow) send(event.data, "*");
    else if (event.source === parent) {
      const data = event.data;
      if (data && data.channel === "nanobot-ui-html" && data.instanceId === instanceId && data.type === "host:theme") theme(data.dark);
      frame.contentWindow?.postMessage(data, "*");
    }
  });
  document.currentScript.remove();
  document.body.append(frame);
})();
</script></body></html>`;
}
