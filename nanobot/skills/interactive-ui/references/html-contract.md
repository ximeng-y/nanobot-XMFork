# Inline HTML contract

Use this reference when HTML styling, local interaction, or technical details are needed. Native HTML/SVG/CSS/JS can express data, relationships, groups, and local controls; display-only fragments do not need buttons or scripts.

## Fragment format and supported capabilities

Emit inner HTML in a `ui-html` fenced block, relying on the host's default styles and declarative controls first and adding local CSS or scripts only when needed. Optionally start the fragment with `<!-- title: Short title -->` for its accessible name and message-copy placeholder, not a visible heading. The actual limit is 262144 UTF-8 bytes.

Use native HTML/SVG/CSS/JS. Pure display and purely local tabs, filters, collapses, or calculations are welcome; buttons and scripts are optional. No doctype, html/head/body, iframe/object/embed/applet/base/meta wrappers, external scripts, external stylesheets, imports, or non-image external resource loading. Use inline SVG for local visual content, and native links and images for the supported reading capabilities below. Script network APIs such as `fetch`, `XMLHttpRequest`, `WebSocket`, and `EventSource` remain unavailable.

The host presents successful fragments as transparent, frameless inline content without a visible title bar. Do not add a page-like shell, title header, decorative outer border, or default background. Keep visual boundaries inside the content intentional, and use `nb-card` only where a real section needs its own grouped surface; it is not the default wrapper for the whole fragment. Let layouts adapt to available width and remain in the normal answer flow rather than imposing a uniform height limit or internal scrolling on the whole fragment.

## Links, images, and clickable covers

Use ordinary `<a href="https://…">Source</a>` links with valid absolute HTTP/HTTPS URLs. A real user click is passed through the trusted bridge to the WebUI host, which opens a new tab without navigating the chat or either iframe. Do not call `window.open`, simulate a click to open a link, or implement an `openExternal` bridge API. Local `#target` anchors keep their fragment-local meaning. Protocol-relative `//host/path` links are normalized to HTTPS; other relative paths are not host external links. Link URLs are limited to 8192 characters. External link and image URLs must not contain embedded usernames/passwords, control characters, backslashes, or unsupported schemes.

Use native `<img src="https://…" alt="Meaningful description">` for remote images; inline SVG and existing `data:` / `blob:` images remain supported. HTTP images are not automatically upgraded or proxied; choose an HTTPS image source. HTTPS image URLs in local CSS are also supported as image resources, while local SVG references such as `url(#id)` remain valid. All image candidates are subject to the image CSP; a CSS background image uses the browser's normal fallback rather than an image placeholder.

Provide meaningful `alt` text and reserve image space with `width` / `height` or an aspect ratio where practical. Let images adapt to the available width, for example with `width:100%;height:auto;display:block`. Wrap an image in `<a href="https://…"><img …></a>` for a clickable cover; the cover and a text source link use the same host opening path. Use user-provided or verified URLs in real answers, and clearly mark illustrative addresses and event data as examples rather than promising that an example image will load.

Remote images load directly in the user's browser, not through the Python gateway, a proxy, cache, authentication helper, or script-based download. Do not fetch an image and convert it to a blob or force `crossorigin`. The host sets a no-referrer policy for remote image requests; this is image network access, not a fully offline mode or a guarantee that requests carry no existing browser site credentials. Allowing images and user-clicked links does not allow external scripts, stylesheet imports, or arbitrary script network access, and does not change the two `allow-scripts` sandboxes or add popup, same-origin, or navigation permissions.

Slow images do not delay normal card readiness. A failed image, including a 404, network failure, or redirect blocked by image policy, degrades locally to a placeholder with its `alt` description and the host's localized failure text. The containing link remains usable; later successful loading removes that image's placeholder, and the existing ResizeObserver updates the fragment height without rebuilding the card. Keep the original image, source URL, and cover structure when repairing unrelated problems; image-site failure alone is not a reason to rewrite the fragment. Script errors, non-image CSP violations, empty content, and card-document navigation still follow the card failure and repair flow. Links and image viewing are reading capabilities and remain available in read-only history and standalone previews independently of fill, submit, or repair permissions.

## Theme and reusable styles

Reuse host theme variables `--nb-bg`, `--nb-surface`, `--nb-surface-alt`, `--nb-fg`, `--nb-muted`, `--nb-border`, `--nb-accent`, `--nb-accent-fg`, `--nb-link`, `--nb-danger`, `--nb-font-sans`, `--nb-font-mono`, `--nb-radius`.

Host defaults already clear bottom margins on trailing `p`, `ul`, `ol`, `h1`–`h4`, and `table` elements inside `#nb-root`, `.nb-card`, `.nb-callout`, `.nb-panel`, `.nb-stack`, `.nb-split > *`, `figure`, `details`, `.nb-step`, and `.nb-diff`. `<figure>` defaults to a compact grid (`margin: 0; display: grid; gap: 6px;`) and `<figcaption>` uses muted caption typography, so ordinary headings, paragraphs, lists, tables, and figures do not need boilerplate `style="margin:0"` overrides.

Stable classes: `nb-stack`, `nb-row`, `nb-grid`, `nb-split` (two-column comparison that collapses to one column at or below 520px), `nb-card`, `nb-kv` / `nb-kv-row` / `nb-kv-key` / `nb-kv-val` (key-value list rows), `nb-stat` / `nb-stat-label` / `nb-stat-value`, `nb-badge` / `nb-badge-accent` / `nb-badge-danger`, `nb-callout`, `nb-diff` / `nb-diff-add` / `nb-diff-del` (revision container and added/removed highlights; `span.nb-diff` also works inline), `nb-steps` / `nb-step` (responsive step cards; `ol.nb-steps > .nb-step` adds automatic step numbers), `nb-chip` (pill button for filters or toggles; highlights when `aria-pressed="true"`), `nb-btn` / `nb-btn-primary`, `nb-field`, `nb-tabs` / `nb-tab` / `nb-panel`, `nb-table-wrap`, `nb-bar` / `nb-bar-fill` (with `--v: 68%`), `nb-muted`, `nb-divider`. These are conveniences, not fixed templates. Add local layout styles where they help express the content.

## Local controls and the composer bridge

Use `data-nb-tab="panelId"` with `data-nb-panel="panelId"` for local tabs. Place the tab buttons and their panels inside the same `.nb-tabs` group, with unique, matching panel IDs; mark the initial selected button with `aria-selected="true"` and initially hide the other panels. Tab selection updates only the local display.

Use `data-nb-filter="tag"` on buttons (typically styled with `.nb-chip`) and `data-nb-filter-item="tag1 tag2"` on filterable items for script-free local filtering; item tags are case-insensitive and separated by spaces or commas. Wrap an independent filter set in `[data-nb-filter-group]` (optional value or `id` for stable state keys) when a fragment has multiple filter groups; otherwise filters scope to the whole fragment. Mark the initial active button with `aria-pressed="true"` and initially hide any items that do not match it (or default to `"all"` / `"*"`). Filter values `"*"` and `"all"` show all items in the scope.

Use `data-nb-bind="key"` on `input`, `select`, or `textarea` to bind control values without scripts: checkboxes map to `data-nb-on` (default `"true"`) and `data-nb-off` (default `"false"`), radio groups require every radio in the group to share the same nonempty `name` and `data-nb-bind` with distinct `value` attributes (resolving to the checked radio's `value`), and `<select multiple>` joins selected values with `", "`. Display bound values with `data-nb-out="key"`, optionally formatted by `data-nb-template` using `{v}` (the element's own `data-nb-out` value) or any `{key}` placeholder; bound outputs sync on load and on `input` / `change`. Use `data-nb-copy="text"` to copy, and `data-nb-fill="text"`, `data-nb-fill-template="…"`, or `window.nanobot.fill(text)` to fill the composer without sending. Only an explicitly labeled confirmation button with `data-nb-submit` sends: use `data-nb-submit="text"` for static text, combine `data-nb-submit=""` with `data-nb-submit-template="…"` for declarative templated submission, or use `data-nb-submit=""` and synchronously call `window.nanobot.submit(text)` in that button's click handler for custom script logic. Buttons using `data-nb-submit-template` must still carry `data-nb-submit` and explicit confirmation wording, and only respond to a real user click. Never submit on load, a timer, a slider, or an ordinary selection. Do not defer a submit into an asynchronous callback: it must run during the user's confirmation click.

The host automatically saves and restores `.nb-tabs` selection, declarative `[data-nb-filter]` selection, `<details>` open state, and ordinary native form controls (`input`, `select`, `textarea`, excluding `password`, `file`, `hidden`, `button`, `submit`, `reset`, and `image` inputs), then re-syncs `[data-nb-out]` displays. Ordinary cards do not need `<script>` or `window.nanobot.saveState()` / `loadState()` just to keep slider, checkbox, select, tab, filter, or details state; use `saveState(object)` / `loadState()` on `window.nanobot` only when custom script state needs persistence beyond those controls (no external files). `fill` and `submit` accept nonempty text up to 4000 characters; the copy bridge accepts text up to 32000 characters, and total saved JSON state is limited to 32768 UTF-8 bytes.

## Estimate slider example

Use local controls when the user benefits from trying values before sending anything:

```ui-html
<!-- title: Draft an estimate -->
<div class="nb-stack" style="max-width:28rem">
  <label class="nb-field">Hours <input type="range" min="1" max="8" value="2" data-nb-bind="hours"></label>
  <div>Estimate: <output data-nb-out="hours" data-nb-template="{v} hours">2 hours</output></div>
  <div class="nb-row">
    <button class="nb-btn" type="button" data-nb-fill-template="Use an estimate of {hours} hours">Fill draft</button>
    <button class="nb-btn-primary" type="button" data-nb-submit="" data-nb-submit-template="Use an estimate of {hours} hours">Confirm estimate</button>
  </div>
</div>
```

The slider updates the local preview and keeps its value automatically without any `<script>`; “Fill draft” changes the composer, and the labeled confirmation button is the only control that sends. Add `<script>` with `window.nanobot` only when local calculations or state logic go beyond declarative templates.
