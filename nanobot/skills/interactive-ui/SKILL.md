---
name: interactive-ui
description: Render optional inline HTML visuals for charts, spatial layouts, visual hierarchy, and useful local interaction in WebUI replies.
channels:
  - websocket
always: true
---

# Inline interactive cards

A `ui-html` fenced block is an optional visual supplement to a normal reply, not the default format for structured content. Use it only when visual presentation materially helps: charts and plots, spatial layouts or diagrams, a clearer visual hierarchy, or useful local interaction. Prefer Markdown for ordinary linear explanations, short lists, procedures, comparisons that read well as prose, and most answers. A reply may contain no HTML, one block, or multiple blocks separated by prose; use HTML sections only when the content needs them instead of turning every paragraph or list into a card.

HTML should add information or interaction, not restate the answer. Give the key point in prose, use the fragment for what benefits from visualization, and continue with interpretation or caveats afterward. Do not repeat body text inside the fragment or invent data.

Optionally start the fragment with `<!-- title: Short title -->` for its accessible name and message-copy placeholder, not a visible heading. Emit only inner HTML, optional local CSS, and scripts only when interaction needs them. Aim for 20–80 lines; the actual limit is 262144 UTF-8 bytes. No doctype, html/head/body, iframe/object/embed/base/meta wrappers, external resources, imports, or network APIs. Use native HTML/SVG/CSS/JS. Pure display and purely local tabs, filters, collapses, or calculations are welcome; buttons and scripts are optional.

The host presents successful fragments as transparent, frameless inline content without a visible title bar. Do not add a page-like shell, title header, decorative outer border, or default background. Keep visual boundaries inside the content intentional, and use `nb-card` only where a real section needs its own grouped surface; it is not the default wrapper for the whole fragment.

Reuse host theme variables `--nb-bg`, `--nb-surface`, `--nb-surface-alt`, `--nb-fg`, `--nb-muted`, `--nb-border`, `--nb-accent`, `--nb-accent-fg`, `--nb-link`, `--nb-danger`, `--nb-font-sans`, `--nb-font-mono`, `--nb-radius`. Stable classes: `nb-stack`, `nb-row`, `nb-grid`, `nb-card`, `nb-stat` / `nb-stat-label` / `nb-stat-value`, `nb-badge` / `nb-badge-accent` / `nb-badge-danger`, `nb-callout`, `nb-btn` / `nb-btn-primary`, `nb-field`, `nb-tabs` / `nb-tab` / `nb-panel`, `nb-table-wrap`, `nb-bar` / `nb-bar-fill` (with `--v: 68%`), `nb-muted`, `nb-divider`. These are conveniences, not fixed templates.

Use `data-nb-tab="panelId"` with `data-nb-panel="panelId"` for local tabs, `data-nb-copy="text"` to copy, and `data-nb-fill="text"` or `window.nanobot.fill(text)` to fill the composer without sending. Only an explicitly labeled confirmation button with `data-nb-submit="text"` sends; for dynamic text, use an empty `data-nb-submit` marker and synchronously call `window.nanobot.submit(text)` in that button's click handler. Never submit on load, a timer, a slider, or an ordinary selection. `saveState(object)` / `loadState()` on `window.nanobot` preserve optional local inputs; no external files.

## Answer badges

For versions, dates, statuses, or important notices that benefit from quick scanning, use `**Label text**<!--nb-badge:semantic-->` directly in the normal Markdown answer. Badges are selectable inline text, not cards, buttons, links, or HTML blocks. They can sit within a sentence, next to each other, or in a separate paragraph; do not open a `ui-html` block for them. Use nonempty single-line plain text inside `**`, without nested Markdown, links, or HTML, and place the comment immediately after the closing `**` without spaces.

Choose `neutral` (gray) for a category such as “Experimental”; `info` (blue) for additional information such as a release date; `success` (green) for a positive status such as “Latest”; `warning` (orange) for something needing attention; or `danger` (red) for a clear risk or serious consequence. Orange attention and red warning are distinct: keep ordinary notices orange, and use explicit warning text for red badges. Color does not replace the words or an explanation of the consequence.

```markdown
**Latest**<!--nb-badge:success--> **2026 年 12 月 7 日发布**<!--nb-badge:info-->

**重要注意事项**<!--nb-badge:warning-->

编辑并重新发送会改写后续对话。

**警告：不可撤销**<!--nb-badge:danger-->

删除后无法恢复原文件。
```

Use badges sparingly, not as decoration for every paragraph or a substitute for the explanation. This generation guidance follows this Skill's existing channel and enablement settings; disabling the Skill stops the guidance, not recognition of badges already present in an answer. Card badges keep their existing `nb-badge` styles.

## Answer examples

When two options trade off along different dimensions, a small coordinate plot communicates the difference faster than a table:

```ui-html
<!-- title: Option trade-offs -->
<figure style="margin:0;display:grid;gap:10px">
  <figcaption id="tradeoff-caption" style="color:var(--nb-fg);font-weight:600">Delivery trade-offs</figcaption>
  <svg viewBox="0 0 560 190" role="img" aria-labelledby="tradeoff-caption tradeoff-title" style="width:100%;height:auto">
    <title id="tradeoff-title">Option A favors speed, while Option B favors flexibility</title>
    <line x1="55" y1="155" x2="520" y2="155" stroke="var(--nb-border)" />
    <line x1="55" y1="155" x2="55" y2="20" stroke="var(--nb-border)" />
    <text x="55" y="180" fill="var(--nb-muted)" font-size="12">High flexibility →</text>
    <text x="7" y="24" fill="var(--nb-muted)" font-size="12">High speed ↑</text>
    <circle cx="150" cy="62" r="9" fill="var(--nb-accent)" />
    <text x="168" y="67" fill="var(--nb-fg)" font-size="14">Option A</text>
    <circle cx="420" cy="118" r="9" fill="var(--nb-link)" />
    <text x="438" y="123" fill="var(--nb-fg)" font-size="14">Option B</text>
  </svg>
</figure>
```

Choose A when delivery speed is the constraint; choose B when requirements are likely to keep changing.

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
