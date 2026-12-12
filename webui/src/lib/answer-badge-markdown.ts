import type { Nodes, Root, Strong } from "mdast";
import remarkCjkFriendly from "remark-cjk-friendly/parseOnly";
import remarkGfm from "remark-gfm";
import remarkMath from "remark-math";
import remarkParse from "remark-parse";
import { unified } from "unified";

import { remarkTexMath } from "@/lib/remark-tex-math";
import { remarkCjkAutolinks } from "@/lib/remark-cjk-autolinks";

const markerPrefix = "<!--nb-badge:";
const markerPattern = /^<!--nb-badge:([a-z][a-z0-9-]*)-->$/;
const badgeClasses: Readonly<Record<string, string>> = {
  neutral: "nb-answer-badge-neutral",
  info: "nb-answer-badge-info",
  success: "nb-answer-badge-success",
  warning: "nb-answer-badge-warning",
  danger: "nb-answer-badge-danger",
};
const badgeParser = unified()
  .use(remarkParse)
  .use(remarkCjkFriendly)
  .use(remarkGfm, { singleTilde: false })
  .use(remarkCjkAutolinks)
  .use(remarkMath, { singleDollarTextMath: false })
  .use(remarkTexMath, { allowUnclosedFlow: true })
  .freeze();

type BadgeMatch = {
  parent: Nodes & { children: Nodes[] };
  index: number;
  strong: Strong;
  semantic: string;
  start: number;
  end: number;
};

function isBadgeText(node: Nodes, source: string): node is Strong {
  if (node.type !== "strong" || node.children.length !== 1 || node.children[0].type !== "text") return false;
  const text = node.children[0].value;
  const start = node.position?.start.offset;
  const end = node.position?.end.offset;
  if (start === undefined || end === undefined || !text.trim() || /[\r\n]/.test(text)) return false;
  const raw = source.slice(start, end);
  return raw.startsWith("**") && raw.endsWith("**") && !/[\r\n]/.test(raw);
}

// 用节点及源码位置配对，代码、链接和数学节点中的示例不参与识别。
function visitBadgeText(tree: Nodes, source: string, visit: (parent: Nodes & { children: Nodes[] }, index: number, strong: Strong) => void) {
  if (["code", "inlineCode", "html", "link", "linkReference", "math", "inlineMath"].includes(tree.type)
    || !("children" in tree)) return;
  for (let index = 0; index < tree.children.length; index++) {
    const child = tree.children[index];
    if (isBadgeText(child, source)) visit(tree, index, child);
    else visitBadgeText(child, source, visit);
  }
}

function findBadges(tree: Root, source: string): BadgeMatch[] {
  const matches: BadgeMatch[] = [];
  visitBadgeText(tree, source, (parent, index, strong) => {
    const marker = parent.children[index + 1];
    if (marker?.type !== "html") return;
    const semantic = markerPattern.exec(marker.value)?.[1];
    const start = marker.position?.start.offset;
    const end = marker.position?.end.offset;
    if (!semantic || start === undefined || end === undefined || strong.position?.end.offset !== start) return;
    matches.push({ parent, index, strong, semantic, start, end });
  });
  return matches;
}

function parseBadges(source: string): Root {
  return badgeParser.runSync(badgeParser.parse(source));
}

/** 只剪掉有效配对的保留注释，保留原 Markdown 字节和粗体语法。 */
export function stripAnswerBadgeMarkers(source: string): string {
  if (!source.includes(markerPrefix)) return source;
  const matches = findBadges(parseBadges(source), source);
  let projected = source;
  for (const match of matches.reverse()) {
    projected = projected.slice(0, match.start) + projected.slice(match.end);
  }
  return projected;
}

/** 仅流式整条消息尾部的可识别标记前缀暂不展示，不修改历史原文。 */
export function hideStreamingAnswerBadgeTail(source: string, streaming: boolean): string {
  if (!streaming || !source.includes("<")) return source;
  let tailStart = source.length;
  visitBadgeText(parseBadges(source), source, (_parent, _index, strong) => {
    const end = strong.position?.end.offset;
    if (end === undefined) return;
    const tail = source.slice(end);
    if (tail && (markerPrefix.startsWith(tail) || /^<!--nb-badge:[a-z][a-z0-9-]*$/.test(tail))) tailStart = end;
  });
  return source.slice(0, tailStart);
}

export function projectAnswerBadgeText(source: string, streaming: boolean): string {
  return stripAnswerBadgeMarkers(hideStreamingAnswerBadgeTail(source, streaming));
}

/** 颜色和属性仅由封闭映射提供，原始 HTML 不作为标签入口。 */
export function remarkAnswerBadges() {
  return (tree: Root, file: { value: unknown }) => {
    const source = String(file.value);
    for (const match of findBadges(tree, source).reverse()) {
      const style = Object.hasOwn(badgeClasses, match.semantic) ? badgeClasses[match.semantic] : undefined;
      if (style) {
        match.strong.data = {
          ...match.strong.data,
          hName: "span",
          hProperties: { className: ["nb-answer-badge", style] },
        };
      }
      match.parent.children.splice(match.index + 1, 1);
    }
  };
}
