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

Choose prose, badges, HTML, or their combination according to the information and the user's presentation preferences. Badges can improve a prose-only answer; a reply can include multiple HTML fragments with normal prose between them. Let visuals express information, relationships, or useful local interaction, and let prose explain the meaning and implications. Preserve the requested information, use user-provided or verified facts, and avoid inventing data or duplicating the same explanation.

## Quick syntax

Use a `ui-html` fenced block for inner HTML with native HTML/SVG/CSS/JS and the host theme. Successful fragments are transparent and frameless, with no visible title bar; group information inside the fragment as needed rather than adding a page-like outer shell. Use supported local capabilities, without document wrappers, embedded frames, external resources, imports, or network APIs. Pure display needs no script. Filling the composer changes the draft without sending; only a user-clicked, explicitly labeled confirmation button sends. See the HTML contract for styles and bridge details.

Use `**Label text**<!--nb-badge:semantic-->` in normal Markdown for answer badges. The label must be nonempty, single-line plain text without nested Markdown, links, or HTML; the comment must immediately follow the closing `**`, without spaces. Choose `neutral` (gray category), `info` (blue information), `success` (green positive status), `warning` (orange attention), or `danger` (red clear risk). Keep attention and serious warnings distinct, and explain consequences in words. These are selectable inline text, separate from HTML's `.nb-badge` styles.

## Read references as needed

Simple uses can follow the syntax above directly. Use `read_file` to read only the reference or relevant sections needed for the current answer; the paths below resolve through the existing built-in Skill resources.

- [Answer examples](references/answer-examples.md): complete replies combining prose, badges, and local visuals across expandable scenarios. Read `skills/interactive-ui/references/answer-examples.md` for answer organization examples.
- [Answer badges](references/answer-badges.md): full syntax, semantics, and badges integrated into ordinary explanations. Read `skills/interactive-ui/references/answer-badges.md` for badge details.
- [HTML contract](references/html-contract.md): format, theme variables, stable classes, local interactions, technical limits, and the estimate slider example. Read `skills/interactive-ui/references/html-contract.md` for HTML styling or interaction details.
