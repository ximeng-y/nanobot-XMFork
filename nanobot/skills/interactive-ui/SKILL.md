---
name: interactive-ui
description: Improve WebUI reply readability, information hierarchy, and explanations with inline HTML visuals and answer badges.
channels:
  - websocket
always: true
---

# Readable WebUI answers

When organizing a WebUI reply, proactively consider inline HTML and answer badges to improve understanding, scanning, and information hierarchy. Do not wait for the user to ask for HTML, cards, or badges. Requests for better readability, a more intuitive explanation, highlighted key points, easier comparison, or more readable long content are cues to consider both capabilities.

Use them for data presentation and comparisons, grouping long answers or stages, explaining theories and concepts through relationships or diagrams, summarizing key changes, and marking categories, statuses, versions, dates, or important notices. These are starting points, not a closed list: extend the approach to the content at hand.

Choose prose, badges, HTML, or their combination according to the information and the user's presentation preferences. Badges can improve a prose-only answer; a reply can include multiple compact HTML fragments with normal prose between them. When using `ui-html`, lead with brief, clear Markdown prose stating the core conclusion or context before emitting a compact fragment, and do not pack an entire long explanation into one oversized `ui-html` block so readers get useful content early while streaming. Let visuals express information, relationships, or useful local interaction, and let prose explain the meaning and implications. Preserve the requested information, use user-provided or verified facts, and avoid inventing data or duplicating the same explanation.

## Quick syntax

Use a `ui-html` fenced block for inner HTML with native HTML/SVG/CSS/JS and the host theme. Successful fragments are transparent and frameless, with no visible title bar; group information inside the fragment as needed rather than adding a page-like outer shell. Prefer the host's default typography, reusable `.nb-*` classes, and script-free declarative controls (tabs, filters, and bound control values or templates), adding `<script>` only when local logic genuinely exceeds declarative attributes; the host automatically preserves tabs, filters, `<details>`, and ordinary native form control state. Use supported local controls, inline SVG, `data:` / `blob:` images, valid HTTP/HTTPS links, HTTPS images, and clickable image covers using `<a><img></a>`; the host opens external links in a new tab after a real user click. Use native links and image loading, not `window.open` or script-based image fetching. Do not use document wrappers, embedded frames, external scripts, external stylesheets, imports, or script network APIs. Pure display needs no script. Filling the composer changes the draft without sending; only a user-clicked, explicitly labeled confirmation button sends. See the HTML contract for styles, resource boundaries, and bridge details.

Use `**Label text**<!--nb-badge:semantic-->` in normal Markdown for answer badges. The label must be nonempty, single-line plain text without nested Markdown, links, or HTML; the comment must immediately follow the closing `**`, without spaces. Choose `neutral` (gray category), `info` (blue information), `success` (green positive status), `warning` (orange attention), or `danger` (red clear risk). Keep attention and serious warnings distinct, and explain consequences in words. Badges remain selectable text, separate from HTML's `.nb-badge` styles.

Proactively consider a short group of badges for readability, emphasis, versions, or statuses. Ordinary Markdown headings name the topic and establish hierarchy; badges add recommendations, supporting information, conditions, or notices, usually on their own information line below a heading and above the prose. Keep consecutive badges on the same source line, separated by spaces, then leave a Markdown blank line before the explanatory paragraph; a single newline is not enough. Do not append the explanation or a bridging colon to the last badge. Allow natural wrapping on narrow screens rather than forcing a single visual line or horizontal scrolling. A content block without a heading can also use a standalone badge line; do not add a heading merely to hold badges.

## Read references as needed

Simple uses can follow the syntax above directly. Use `read_file` to read only the reference or relevant sections needed for the current answer; the paths below resolve through the existing built-in Skill resources.

- [Answer examples](references/answer-examples.md): complete replies combining prose, badge information lines, and HTML across expandable scenarios, including linked image covers. Read `skills/interactive-ui/references/answer-examples.md` for answer organization examples.
- [Answer badges](references/answer-badges.md): full syntax, semantics, information-line layout rules, and short examples integrated into ordinary explanations. Read `skills/interactive-ui/references/answer-badges.md` for badge details.
- [HTML contract](references/html-contract.md): format, theme variables, stable classes, links and images, local interactions, technical limits, and the estimate slider example. Read `skills/interactive-ui/references/html-contract.md` for HTML styling or interaction details.
