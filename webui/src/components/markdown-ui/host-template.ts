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
figure { margin: 0; display: grid; gap: 6px; }
figcaption { color: var(--nb-muted); font-size: .85em; line-height: 1.4; }
:where(#nb-root,.nb-card,.nb-callout,.nb-panel,.nb-stack,.nb-split > *,figure,details,.nb-step,.nb-diff) > :is(p,ul,ol,h1,h2,h3,h4,table):last-child { margin-bottom: 0; }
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
.nb-split { display: grid; grid-template-columns: repeat(2,minmax(0,1fr)); gap: 12px; }
.nb-split > * { min-width: 0; }
@media (max-width: 520px) { .nb-split { grid-template-columns: 1fr; } }
.nb-kv { display: flex; flex-direction: column; }
.nb-kv-row { display: flex; justify-content: space-between; align-items: baseline; flex-wrap: wrap; gap: 4px 12px; padding: 6px 0; border-bottom: 1px solid var(--nb-border); }
.nb-kv-row:first-child { padding-top: 0; }
.nb-kv-row:last-child { border-bottom: 0; padding-bottom: 0; }
.nb-kv-key { color: var(--nb-muted); font-size: .875em; flex-shrink: 0; }
.nb-kv-val { color: var(--nb-fg); font-weight: 500; text-align: right; min-width: 0; }
.nb-diff { background: var(--nb-surface); border: 1px solid var(--nb-border); border-radius: var(--nb-radius); padding: 8px 10px; }
span.nb-diff { padding: 1px 4px; border-radius: 6px; }
.nb-diff-add,.nb-diff-del { border-radius: 4px; padding: 1px 5px; }
.nb-diff-add { background: color-mix(in srgb,var(--nb-accent) 16%,transparent); color: var(--nb-fg); text-decoration: none; }
.nb-diff-del { background: color-mix(in srgb,var(--nb-danger) 16%,transparent); color: var(--nb-fg); text-decoration: line-through; }
.nb-diff > :is(.nb-diff-add,.nb-diff-del) + :is(.nb-diff-add,.nb-diff-del) { margin-top: 4px; }
.nb-steps { display: grid; grid-template-columns: repeat(auto-fit,minmax(min(150px,100%),1fr)); gap: 8px; list-style: none; padding: 0; margin: 0; counter-reset: nb-step; }
.nb-step { min-width: 0; display: flex; flex-direction: column; gap: 4px; padding: 10px 12px; background: var(--nb-surface); border: 1px solid var(--nb-border); border-top: 2px solid var(--nb-accent); border-radius: var(--nb-radius); }
ol.nb-steps > .nb-step::before { counter-increment: nb-step; content: counter(nb-step); display: inline-flex; align-items: center; justify-content: center; width: 20px; height: 20px; border-radius: 999px; font-size: .75em; font-weight: 700; background: var(--nb-accent); color: var(--nb-accent-fg); }
.nb-chip { display: inline-flex; align-items: center; gap: 4px; border: 1px solid var(--nb-border); border-radius: 999px; padding: 3px 10px; font-size: .875em; background: var(--nb-surface); color: var(--nb-fg); }
.nb-chip[aria-pressed=true],[data-nb-filter][aria-pressed=true] { background: var(--nb-accent); color: var(--nb-accent-fg); border-color: var(--nb-accent); }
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
  const rawInitial = ${scriptJson(initialState)};
  const imageLoadFailed = ${scriptJson(imageLoadFailed)};
  document.currentScript.remove();
  const isPlain = v => !!v && typeof v === "object" && !Array.isArray(v);
  const isEnvelope = isPlain(rawInitial) && rawInitial.__nb_v === 1;
  const initialUser = isEnvelope ? (Object.prototype.hasOwnProperty.call(rawInitial, "user") ? rawInitial.user : null) : rawInitial;
  const initialControls = isEnvelope && isPlain(rawInitial.controls) ? rawInitial.controls : null;
  let userState = initialUser, controlsTracked = initialControls !== null, domReady = false, lastControlsJson = "", saveTimer = 0, restoring = false;
  let activeClick = null, submitted = false;
  const post = (type, extra) => send({ channel, instanceId, type, ...extra }, "*");
  const encoder = new TextEncoder();
  const byteSize = value => { try { const json = JSON.stringify(value); return typeof json === "string" ? encoder.encode(json).length : Infinity; } catch { return Infinity; } };
  const currentControls = () => {
    if (!controlsTracked) return null;
    if (!domReady) return initialControls;
    const root = getRoot();
    return root ? captureControls(root) : null;
  };
  const persistState = (fromUser, controlsOverride) => {
    const controls = controlsOverride !== undefined ? controlsOverride : currentControls();
    const full = { __nb_v: 1, user: userState, controls };
    if (byteSize(full) <= 32768) {
      post("ui:saveState", { state: full });
      if (domReady && controlsTracked) lastControlsJson = JSON.stringify(controls);
      return true;
    }
    if (fromUser) {
      const userOnly = { __nb_v: 1, user: userState, controls: null };
      if (byteSize(userOnly) <= 32768) {
        post("ui:saveState", { state: userOnly });
        if (domReady) lastControlsJson = "null";
        return true;
      }
    }
    return false;
  };
  const validText = text => typeof text === "string" && text.trim() && text.length <= 4000;
  const api = Object.freeze({
    fill(text) { if (validText(text)) post("ui:fill", { text }); },
    submit(text) {
      if (!activeClick || activeClick.eventPhase === 0 || !activeClick.isTrusted || submitted || !validText(text)) return false;
      submitted = true; post("ui:submit", { text, proof }); return true;
    },
    copy(text) { if (typeof text === "string" && text.length <= 32000) post("ui:copy", { text }); },
    saveState(state) {
      const next = state === undefined ? null : state;
      if (byteSize({ __nb_v: 1, user: next, controls: null }) > 32768) return;
      userState = next;
      persistState(true);
    },
    loadState() { return initialUser; }
  });
  Object.defineProperty(window, "nanobot", { value: api, writable: false, configurable: false });
  window.__NANOBOT_INITIAL_STATE__ = initialUser;
  const getRoot = () => document.getElementById("nb-root");
  const filterScopeOf = (el, root) => el.closest("[data-nb-filter-group]") || root;
  const applyTab = (group, tab, activeButton) => {
    const buttons = Array.from(group.querySelectorAll("[data-nb-tab]")).filter(el => el.closest(".nb-tabs") === group);
    const matched = activeButton || buttons.find(b => b.getAttribute("data-nb-tab") === tab);
    if (!matched) return false;
    buttons.forEach(button => button.setAttribute("aria-selected", String(button === matched)));
    Array.from(group.querySelectorAll("[data-nb-panel]")).filter(el => el.closest(".nb-tabs") === group)
      .forEach(panel => { panel.hidden = panel.getAttribute("data-nb-panel") !== tab; });
    return true;
  };
  const applyFilter = (scope, tag, root, activeButton) => {
    const norm = String(tag ?? "").trim().toLowerCase();
    if (!norm) return false;
    const buttons = Array.from(scope.querySelectorAll("[data-nb-filter]")).filter(el => filterScopeOf(el, root) === scope);
    const matched = activeButton || buttons.find(b => (b.getAttribute("data-nb-filter") ?? "").trim().toLowerCase() === norm);
    if (!matched) return false;
    buttons.forEach(button => button.setAttribute("aria-pressed", String(button === matched)));
    const showAll = norm === "*" || norm === "all";
    Array.from(scope.querySelectorAll("[data-nb-filter-item]")).filter(el => filterScopeOf(el, root) === scope).forEach(item => {
      if (showAll) { item.hidden = false; return; }
      const tags = (item.getAttribute("data-nb-filter-item") ?? "").split(/[\\s,]+/).map(s => s.trim().toLowerCase()).filter(Boolean);
      item.hidden = !tags.includes(norm);
    });
    return true;
  };
  const collectBindings = root => {
    const values = Object.create(null);
    if (!root) return values;
    root.querySelectorAll("input[data-nb-bind],select[data-nb-bind],textarea[data-nb-bind]").forEach(el => {
      const key = (el.getAttribute("data-nb-bind") || "").trim();
      if (!key) return;
      if (el.tagName === "INPUT") {
        const type = (el.type || "text").toLowerCase();
        if (type === "checkbox") {
          values[key] = el.checked ? (el.getAttribute("data-nb-on") ?? "true") : (el.getAttribute("data-nb-off") ?? "false");
          return;
        }
        if (type === "radio") {
          if (el.checked) values[key] = el.value;
          else if (!Object.prototype.hasOwnProperty.call(values, key)) values[key] = "";
          return;
        }
      }
      if (el.tagName === "SELECT" && el.multiple) {
        values[key] = Array.from(el.selectedOptions).map(opt => opt.value).join(", ");
        return;
      }
      values[key] = el.value;
    });
    return values;
  };
  const renderTemplate = (tpl, values, selfVal) => tpl.replace(/\\{([^{}\\s]+)\\}/g, (match, token) => {
    if (token === "v" && selfVal !== undefined) return selfVal;
    if (Object.prototype.hasOwnProperty.call(values, token)) return values[token];
    return match;
  });
  const syncBindings = root => {
    if (!root) return;
    const values = collectBindings(root);
    root.querySelectorAll("[data-nb-out]").forEach(out => {
      const key = (out.getAttribute("data-nb-out") || "").trim();
      const hasSelf = key !== "" && Object.prototype.hasOwnProperty.call(values, key);
      const tpl = out.getAttribute("data-nb-template");
      if (tpl !== null) out.textContent = renderTemplate(tpl, values, hasSelf ? values[key] : undefined);
      else if (hasSelf) out.textContent = values[key];
    });
  };
  const EXCLUDED_INPUT_TYPES = new Set(["password", "file", "hidden", "button", "submit", "reset", "image"]);
  const isPersistableControl = el => {
    if (el.tagName === "SELECT" || el.tagName === "TEXTAREA") return true;
    if (el.tagName === "INPUT") return !EXCLUDED_INPUT_TYPES.has((el.type || "text").toLowerCase());
    return false;
  };
  const assignKeys = (elements, baseKey) => {
    const counts = Object.create(null);
    return elements.map((el, idx) => {
      const base = baseKey(el, idx);
      const seen = counts[base] || 0;
      counts[base] = seen + 1;
      return [seen ? base + "#" + seen : base, el];
    });
  };
  const filterScopes = root => {
    const scopes = [];
    if (Array.from(root.querySelectorAll("[data-nb-filter]")).some(el => filterScopeOf(el, root) === root)) scopes.push(["root", root]);
    const groups = Array.from(root.querySelectorAll("[data-nb-filter-group]"));
    assignKeys(groups, (el, idx) => el.id ? "id:" + el.id : (el.getAttribute("data-nb-filter-group") ? "grp:" + el.getAttribute("data-nb-filter-group") : "idx:" + idx))
      .forEach(entry => scopes.push(entry));
    return scopes;
  };
  const persistableControls = root => assignKeys(
    Array.from(root.querySelectorAll("input,select,textarea")).filter(isPersistableControl),
    el => {
      if (el.id) return "id:" + el.id;
      const kind = el.tagName === "INPUT" ? (el.type || "text").toLowerCase() : el.tagName.toLowerCase();
      const bind = (el.getAttribute("data-nb-bind") || "").trim();
      if (bind) return "bind:" + bind + ":" + kind + (kind === "radio" ? ":" + el.value : "");
      const name = (el.getAttribute("name") || "").trim();
      if (name) return "name:" + name + ":" + kind + (kind === "radio" ? ":" + el.value : "");
      return "idx:" + kind;
    }
  );
  const captureControls = root => {
    const tabs = Object.create(null);
    assignKeys(Array.from(root.querySelectorAll(".nb-tabs")), (el, idx) => el.id ? "id:" + el.id : "idx:" + idx).forEach(([key, group]) => {
      const active = Array.from(group.querySelectorAll('[data-nb-tab][aria-selected="true"]')).find(el => el.closest(".nb-tabs") === group);
      if (active) tabs[key] = active.getAttribute("data-nb-tab") || "";
    });
    const filters = Object.create(null);
    filterScopes(root).forEach(([key, scope]) => {
      const active = Array.from(scope.querySelectorAll('[data-nb-filter][aria-pressed="true"]')).find(el => filterScopeOf(el, root) === scope);
      if (active) filters[key] = active.getAttribute("data-nb-filter") || "";
    });
    const details = Object.create(null);
    assignKeys(Array.from(root.querySelectorAll("details")), (el, idx) => el.id ? "id:" + el.id : (el.getAttribute("name") ? "name:" + el.getAttribute("name") : "idx:" + idx)).forEach(([key, el]) => {
      details[key] = Boolean(el.open);
    });
    const inputs = Object.create(null);
    persistableControls(root).forEach(([key, el]) => {
      if (el.tagName === "INPUT") {
        const type = (el.type || "text").toLowerCase();
        if (type === "checkbox" || type === "radio") { inputs[key] = Boolean(el.checked); return; }
      }
      if (el.tagName === "SELECT" && el.multiple) {
        inputs[key] = Array.from(el.selectedOptions).map(opt => opt.value);
        return;
      }
      inputs[key] = el.value;
    });
    const snap = {};
    if (Object.keys(tabs).length) snap.tabs = { ...tabs };
    if (Object.keys(filters).length) snap.filters = { ...filters };
    if (Object.keys(details).length) snap.details = { ...details };
    if (Object.keys(inputs).length) snap.inputs = { ...inputs };
    return Object.keys(snap).length ? snap : null;
  };
  const isControlModified = (el, root) => {
    if (el.tagName === "INPUT") {
      const type = (el.type || "text").toLowerCase();
      if (type === "checkbox") return el.checked !== el.defaultChecked;
      if (type === "radio") {
        if (el.name) return Array.from(root.querySelectorAll('input[type="radio"]')).some(r => r.name === el.name && r.checked !== r.defaultChecked);
        return el.checked !== el.defaultChecked;
      }
      if (type === "range" && !el.hasAttribute("value")) {
        const probe = document.createElement("input");
        probe.type = "range";
        if (el.hasAttribute("min")) probe.min = el.min;
        if (el.hasAttribute("max")) probe.max = el.max;
        if (el.hasAttribute("step")) probe.step = el.step;
        return el.value !== probe.value;
      }
      if (type === "color" && !el.hasAttribute("value")) return el.value.toLowerCase() !== "#000000";
      return el.value !== el.defaultValue;
    }
    if (el.tagName === "TEXTAREA") return el.value !== el.defaultValue;
    if (el.tagName === "SELECT") {
      const opts = Array.from(el.options);
      const isDefaultSelected = o => typeof o.defaultSelected === "boolean" ? o.defaultSelected : o.hasAttribute("selected");
      if (el.multiple) return opts.some(o => o.selected !== isDefaultSelected(o));
      const isOptDisabled = o => o.disabled || (o.parentElement && o.parentElement.tagName === "OPTGROUP" && o.parentElement.disabled);
      let defIdx = -1;
      for (let i = opts.length - 1; i >= 0; i--) {
        if (isDefaultSelected(opts[i])) { defIdx = i; break; }
      }
      const rawSize = typeof el.size === "number" ? el.size : Number.parseInt(el.getAttribute("size") || "", 10);
      const displaySize = Number.isFinite(rawSize) && rawSize > 0 ? rawSize : 0;
      if (defIdx === -1 && displaySize <= 1) {
        defIdx = opts.findIndex(o => !isOptDisabled(o));
      }
      return el.selectedIndex !== defIdx;
    }
    return false;
  };
  const restoreControls = root => {
    if (!initialControls) return;
    const hasUser = initialUser !== null && initialUser !== undefined;
    restoring = true;
    try {
      if (isPlain(initialControls.tabs)) {
        assignKeys(Array.from(root.querySelectorAll(".nb-tabs")), (el, idx) => el.id ? "id:" + el.id : "idx:" + idx).forEach(([key, group]) => {
          if (Object.prototype.hasOwnProperty.call(initialControls.tabs, key) && typeof initialControls.tabs[key] === "string") {
            applyTab(group, initialControls.tabs[key]);
          }
        });
      }
      if (isPlain(initialControls.filters)) {
        filterScopes(root).forEach(([key, scope]) => {
          if (Object.prototype.hasOwnProperty.call(initialControls.filters, key) && typeof initialControls.filters[key] === "string") {
            applyFilter(scope, initialControls.filters[key], root);
          }
        });
      }
      if (isPlain(initialControls.details)) {
        assignKeys(Array.from(root.querySelectorAll("details")), (el, idx) => el.id ? "id:" + el.id : (el.getAttribute("name") ? "name:" + el.getAttribute("name") : "idx:" + idx)).forEach(([key, el]) => {
          if (Object.prototype.hasOwnProperty.call(initialControls.details, key) && typeof initialControls.details[key] === "boolean") {
            el.open = initialControls.details[key];
          }
        });
      }
      if (isPlain(initialControls.inputs)) {
        const entries = persistableControls(root);
        const skip = new Set();
        if (hasUser) entries.forEach(([, el]) => { if (isControlModified(el, root)) skip.add(el); });
        entries.forEach(([key, el]) => {
          if (skip.has(el) || !Object.prototype.hasOwnProperty.call(initialControls.inputs, key)) return;
          const val = initialControls.inputs[key];
          if (el.tagName === "INPUT") {
            const type = (el.type || "text").toLowerCase();
            if (type === "checkbox" || type === "radio") { if (typeof val === "boolean") el.checked = val; return; }
            if (typeof val === "string") el.value = val;
            return;
          }
          if (el.tagName === "TEXTAREA") { if (typeof val === "string") el.value = val; return; }
          if (el.tagName === "SELECT") {
            if (el.multiple && Array.isArray(val)) {
              Array.from(el.options).forEach(opt => { opt.selected = val.includes(opt.value); });
            } else if (!el.multiple && typeof val === "string" && Array.from(el.options).some(opt => opt.value === val)) {
              el.value = val;
            }
          }
        });
      }
    } finally { restoring = false; }
  };
  const saveControlsNow = () => {
    if (saveTimer) { clearTimeout(saveTimer); saveTimer = 0; }
    if (restoring) return;
    const root = getRoot();
    if (!root) return;
    const next = captureControls(root);
    const nextJson = JSON.stringify(next);
    if (nextJson === lastControlsJson) return;
    controlsTracked = true;
    persistState(false, next);
  };
  const saveControlsDebounced = () => {
    if (restoring) return;
    if (saveTimer) clearTimeout(saveTimer);
    saveTimer = setTimeout(() => { saveTimer = 0; saveControlsNow(); }, 150);
  };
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
      if (group && applyTab(group, tab, target) && event.isTrusted) saveControlsNow();
    }
    const filter = target.getAttribute("data-nb-filter");
    if (filter !== null) {
      const root = getRoot();
      if (root) {
        const scope = filterScopeOf(target, root);
        if (applyFilter(scope, filter, root, target) && event.isTrusted) saveControlsNow();
      }
    }
    const fill = target.getAttribute("data-nb-fill"); if (fill !== null) api.fill(fill);
    const fillTpl = target.getAttribute("data-nb-fill-template");
    if (fillTpl !== null) api.fill(renderTemplate(fillTpl, collectBindings(getRoot())));
    const copy = target.getAttribute("data-nb-copy");
    if (copy !== null) { api.copy(copy); const label = target.textContent; target.textContent = "✓"; setTimeout(() => target.textContent = label, 1000); }
    if (target.hasAttribute("data-nb-submit")) {
      const submitTpl = target.getAttribute("data-nb-submit-template");
      if (submitTpl !== null) api.submit(renderTemplate(submitTpl, collectBindings(getRoot())));
      else {
        const text = target.getAttribute("data-nb-submit");
        if (text) api.submit(text);
      }
    }
  }, true);
  document.addEventListener("input", event => {
    const el = event.target;
    if (!(el instanceof Element)) return;
    const root = getRoot();
    if (!root || !root.contains(el)) return;
    if (el.hasAttribute("data-nb-bind")) syncBindings(root);
    if (event.isTrusted && isPersistableControl(el)) saveControlsDebounced();
  }, true);
  document.addEventListener("change", event => {
    const el = event.target;
    if (!(el instanceof Element)) return;
    const root = getRoot();
    if (!root || !root.contains(el)) return;
    if (el.hasAttribute("data-nb-bind")) syncBindings(root);
    if (event.isTrusted && isPersistableControl(el)) saveControlsNow();
  }, true);
  document.addEventListener("toggle", event => {
    const el = event.target;
    if (!(el instanceof Element) || el.tagName !== "DETAILS") return;
    const root = getRoot();
    if (!root || !root.contains(el)) return;
    if (event.isTrusted) saveControlsNow();
  }, true);
  window.addEventListener("pagehide", () => { if (saveTimer) saveControlsNow(); });
  const theme = (palette, dark) => {
    Object.entries(palette).forEach(([key,value]) => { if (key.startsWith("--nb-") && typeof value === "string") document.documentElement.style.setProperty(key, value); });
    document.documentElement.style.colorScheme = dark ? "dark" : "light";
  };
  theme(${scriptJson(palette)}, ${dark});
  window.addEventListener("message", event => {
    const data = event.data;
    if (event.source !== parent || !data || data.channel !== channel || data.instanceId !== instanceId) return;
    if (data.type === "host:theme") theme(data.palette, data.dark);
    else if (data.type === "host:flushState" && typeof data.flushId === "string") {
      if (saveTimer) saveControlsNow();
      post("ui:stateFlushed", { flushId: data.flushId });
    }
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
    const root = getRoot();
    if (!root) return post("ui:error", { kind: "blank", message: "Card root is missing" });
    restoreControls(root);
    domReady = true;
    lastControlsJson = JSON.stringify(captureControls(root));
    syncBindings(root);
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
