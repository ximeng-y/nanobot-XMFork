# Inline HTML contract

Use this reference when HTML styling, local interaction, or technical details are needed. Native HTML/SVG/CSS/JS can express data, relationships, groups, and local controls; display-only fragments do not need buttons or scripts.

## Fragment format and supported capabilities

Emit inner HTML in a `ui-html` fenced block, with optional local CSS and scripts when interaction needs them. Optionally start the fragment with `<!-- title: Short title -->` for its accessible name and message-copy placeholder, not a visible heading. The actual limit is 262144 UTF-8 bytes.

Use native HTML/SVG/CSS/JS. Pure display and purely local tabs, filters, collapses, or calculations are welcome; buttons and scripts are optional. No doctype, html/head/body, iframe/object/embed/applet/base/meta wrappers, external resources, imports, or network APIs. External images and hyperlinks inside the fragment are not supported; put source links in normal Markdown prose outside it. Use inline SVG for local visual content. Network APIs such as `fetch`, `XMLHttpRequest`, `WebSocket`, and `EventSource` are unavailable.

The host presents successful fragments as transparent, frameless inline content without a visible title bar. Do not add a page-like shell, title header, decorative outer border, or default background. Keep visual boundaries inside the content intentional, and use `nb-card` only where a real section needs its own grouped surface; it is not the default wrapper for the whole fragment. Let layouts adapt to available width and remain in the normal answer flow rather than imposing a uniform height limit or internal scrolling on the whole fragment.

## Theme and reusable styles

Reuse host theme variables `--nb-bg`, `--nb-surface`, `--nb-surface-alt`, `--nb-fg`, `--nb-muted`, `--nb-border`, `--nb-accent`, `--nb-accent-fg`, `--nb-link`, `--nb-danger`, `--nb-font-sans`, `--nb-font-mono`, `--nb-radius`.

Stable classes: `nb-stack`, `nb-row`, `nb-grid`, `nb-card`, `nb-stat` / `nb-stat-label` / `nb-stat-value`, `nb-badge` / `nb-badge-accent` / `nb-badge-danger`, `nb-callout`, `nb-btn` / `nb-btn-primary`, `nb-field`, `nb-tabs` / `nb-tab` / `nb-panel`, `nb-table-wrap`, `nb-bar` / `nb-bar-fill` (with `--v: 68%`), `nb-muted`, `nb-divider`. These are conveniences, not fixed templates. Add local layout styles where they help express the content.

## Local controls and the composer bridge

Use `data-nb-tab="panelId"` with `data-nb-panel="panelId"` for local tabs. Place the tab buttons and their panels inside the same `.nb-tabs` group, with unique, matching panel IDs; mark the initial selected button with `aria-selected="true"` and initially hide the other panels. Tab selection updates only the local display.

Use `data-nb-copy="text"` to copy, and `data-nb-fill="text"` or `window.nanobot.fill(text)` to fill the composer without sending. Only an explicitly labeled confirmation button with `data-nb-submit="text"` sends; for dynamic text, use an empty `data-nb-submit` marker and synchronously call `window.nanobot.submit(text)` in that button's click handler. Never submit on load, a timer, a slider, or an ordinary selection. Do not defer a submit into an asynchronous callback: it must run during the user's confirmation click.

`saveState(object)` / `loadState()` on `window.nanobot` preserve optional local inputs; no external files. `fill` and `submit` accept nonempty text up to 4000 characters; the copy bridge accepts text up to 32000 characters, and saved JSON state is limited to 32768 UTF-8 bytes.

## Estimate slider example

Use local controls when the user benefits from trying values before sending anything:

```ui-html
<!-- title: Draft an estimate -->
<div style="display:grid;gap:10px;max-width:28rem">
  <label class="nb-field">Hours <input id="hours" type="range" min="1" max="8" value="2"></label>
  <p style="margin:0">Estimate: <output id="estimate">2 hours</output></p>
  <div class="nb-row">
    <button class="nb-btn" id="fill">Fill draft</button>
    <button class="nb-btn-primary" id="confirm" data-nb-submit="">Confirm estimate</button>
  </div>
</div>
<script>
const hours = document.querySelector('#hours');
const text = () => `Use an estimate of ${hours.value} hours`;
hours.oninput = () => document.querySelector('#estimate').textContent = `${hours.value} hours`;
document.querySelector('#fill').onclick = () => window.nanobot.fill(text());
document.querySelector('#confirm').onclick = () => window.nanobot.submit(text());
</script>
```

The slider only updates the local preview; “Fill draft” changes the composer, and the labeled confirmation button is the only control that sends.
