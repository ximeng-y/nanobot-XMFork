---
name: interactive-ui
description: Render lightweight inline HTML cards for data, concepts, comparisons, and useful local interaction in WebUI replies.
channels:
  - websocket
always: true
---

# Inline interactive cards

Cards are a reply format, not a tool. Proactively use a `ui-html` fenced block for structured data, concepts, relationships, comparisons, steps, or useful local calculations. When a card makes differences or relationships clearer, prefer it even for a short answer. Answer simple facts, one number, one command, confirmations, and tasks with an explicit output format normally. Explain the key point in prose and visualize what benefits from a card; do not repeat entire paragraphs or invent data.

Start the fragment with `<!-- title: Short title -->`. Emit only inner HTML, optional local CSS, and scripts only when interaction needs them. Aim for 20–80 lines; the actual limit is 262144 UTF-8 bytes. No doctype, html/head/body, iframe/object/embed/base/meta wrappers, external resources, imports, or network APIs. Use native HTML/SVG/CSS/JS. Pure display and purely local tabs, filters, collapses, or calculations are welcome; buttons and scripts are optional.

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

## Card examples

```ui-html
<!-- title: Two approaches -->
<div class="nb-stack">
  <div class="nb-tabs">
    <button class="nb-tab" data-nb-tab="simple" aria-selected="true">Simple</button>
    <button class="nb-tab" data-nb-tab="flexible">Flexible</button>
    <section class="nb-panel nb-card" data-nb-panel="simple">
      <h3>Fewer steps</h3><p>Good when requirements are stable.</p>
    </section>
    <section class="nb-panel nb-card" data-nb-panel="flexible" hidden>
      <h3>More control</h3><p>Good when requirements vary.</p>
    </section>
  </div>
</div>
```

```ui-html
<!-- title: Local estimate -->
<label class="nb-field">Hours <input id="hours" type="range" min="1" max="8" value="2"></label>
<p>Estimate: <output id="estimate">2 hours</output></p>
<button class="nb-btn" id="fill">Fill draft</button>
<button class="nb-btn-primary" id="confirm" data-nb-submit="">Confirm estimate</button>
<script>
const hours = document.querySelector('#hours');
const text = () => `Use an estimate of ${hours.value} hours`;
hours.oninput = () => document.querySelector('#estimate').textContent = `${hours.value} hours`;
document.querySelector('#fill').onclick = () => window.nanobot.fill(text());
document.querySelector('#confirm').onclick = () => window.nanobot.submit(text());
</script>
```
