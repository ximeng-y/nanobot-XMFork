import { parseWebLink } from "@/components/WebLink";

export const MAX_INTERACTIVE_HTML_BYTES = 262_144;
export const MAX_AUTO_REPAIR_ATTEMPTS = 3;

export interface UiHtmlBlock {
  index: number;
  start: number;
  end: number;
  bodyStart: number;
  bodyEnd: number;
  html: string;
  closed: boolean;
}

export function findUiHtmlBlocks(markdown: string): UiHtmlBlock[] {
  const blocks: UiHtmlBlock[] = [];
  let opened: { start: number; bodyStart: number; fence: string; info: string } | null = null;
  let offset = 0;
  for (const line of markdown.match(/[^\n]*(?:\n|$)/g) ?? []) {
    if (!line) continue;
    if (!opened) {
      const match = /^ {0,3}(`{3,}|~{3,})([^\r\n]*)/.exec(line);
      if (match && !(match[1][0] === "`" && match[2].includes("`"))) {
        opened = { start: offset, bodyStart: offset + line.length, fence: match[1], info: match[2].trim() };
      }
    } else {
      const marker = opened.fence[0] === "`" ? "`" : "~";
      if (new RegExp(`^ {0,3}${marker}{${opened.fence.length},}[ \\t]*(?:\\r?\\n)?$`).test(line)) {
        let bodyEnd = offset;
        if (bodyEnd > opened.bodyStart && markdown[bodyEnd - 1] === "\n") {
          bodyEnd--;
          if (bodyEnd > opened.bodyStart && markdown[bodyEnd - 1] === "\r") bodyEnd--;
        }
        if (opened.info.toLowerCase() === "ui-html") {
          blocks.push({
            index: blocks.length, start: opened.start, end: offset + line.length,
            bodyStart: opened.bodyStart, bodyEnd, html: markdown.slice(opened.bodyStart, bodyEnd), closed: true,
          });
        }
        opened = null;
      }
    }
    offset += line.length;
  }
  if (opened?.info.toLowerCase() === "ui-html") {
    blocks.push({
      index: blocks.length, start: opened.start, end: markdown.length,
      bodyStart: opened.bodyStart, bodyEnd: markdown.length, html: markdown.slice(opened.bodyStart), closed: false,
    });
  }
  return blocks;
}

export function extractUiHtmlTitle(html: string): string | null {
  const title = /^\s*<!--\s*title:\s*([^\r\n]*?)\s*-->/i.exec(html)?.[1]
    ?? /\bdata-nb-title\s*=\s*["']([^"']+)["']/i.exec(html)?.[1];
  return title?.trim().slice(0, 120) || null;
}

export function replaceUiHtmlBlock(markdown: string, index: number, replacement: string): string {
  const block = findUiHtmlBlocks(markdown)[index];
  if (!block) throw new Error("Card source changed.");
  const opening = markdown.slice(block.start, block.bodyStart);
  const newline = opening.includes("\r\n") ? "\r\n" : "\n";
  const fence = /^ {0,3}(`{3,}|~{3,})/.exec(opening)![1];
  const prefix = markdown.slice(0, block.bodyStart) + (!block.closed && !opening.endsWith("\n") ? newline : "");
  const suffix = block.closed ? markdown.slice(block.bodyEnd) : newline + fence;
  const separator = block.closed && block.bodyEnd === block.bodyStart && replacement && !/^\r?\n/.test(suffix) ? newline : "";
  return prefix + replacement + separator + suffix;
}

export function hashUiHtmlBlock(input: string): string {
  let hash = 0x811c9dc5;
  for (const byte of new TextEncoder().encode(input.replace(/\r\n/g, "\n"))) {
    hash = Math.imul(hash ^ byte, 0x01000193) >>> 0;
  }
  return hash.toString(16).padStart(8, "0");
}

function normalizeResourceUrl(value: string): string {
  const trimmed = value.trim();
  return trimmed.startsWith("//") ? "https:" + trimmed : trimmed;
}

function isLocalResource(value: string): boolean {
  return value.startsWith("#") && !value.includes("\\")
    && !Array.from(value).some((char) => char.charCodeAt(0) <= 32 || char.charCodeAt(0) === 127);
}

function isImageResource(value: string): boolean {
  if (/^(?:data|blob):/i.test(value)) return true;
  return parseWebLink(value)?.protocol === "https:";
}

function hasForbiddenCssResource(css: string): boolean {
  const source = css.replace(/\/\*[\s\S]*?\*\//g, "");
  if (/@import\b/i.test(source)) return true;
  return [...source.matchAll(/url\(\s*(?:"([^"]*)"|'([^']*)'|([^)]*))\s*\)/gi)].some((match) => {
    const value = normalizeResourceUrl(match[1] ?? match[2] ?? match[3]);
    return !isLocalResource(value) && !isImageResource(value);
  });
}

const NETWORK_API_RE = /\b(?:fetch|XMLHttpRequest|WebSocket|EventSource)\b/;
const RAW_OR_RCDATA_OPEN_RE = /<(script|style|textarea|title)(?=[ \t\n\f\r>/]|$)/iy;
const CRITICAL_CLOSE_HERE_RE = /<\/(?:script|style)[ \t\n\f\r]*>/iy;
const HTML_OPEN_TAG_RE = /<[a-zA-Z][^ \t\n\f\r/>]*(?=[ \t\n\f\r/>])/y;
const RAW_OR_RCDATA_CLOSE_RE: Record<string, RegExp> = {
  script: /<\/script[ \t\n\f\r]*>/gi,
  style: /<\/style[ \t\n\f\r]*>/gi,
  textarea: /<\/textarea[ \t\n\f\r]*>/gi,
  title: /<\/title[ \t\n\f\r]*>/gi,
};
const JS_REGEX_PREFIX_KEYWORDS = new Set([
  "return", "case", "throw", "in", "instanceof", "typeof",
  "void", "delete", "new", "do", "else", "of", "yield", "await",
]);
const JS_REGEX_PREFIX_PUNCT = "([{},;:?=!&|^~+-*%<>";

function isAsciiLetter(ch: string): boolean {
  return (ch >= "a" && ch <= "z") || (ch >= "A" && ch <= "Z");
}

function isJsIdentStart(ch: string): boolean {
  return isAsciiLetter(ch) || ch === "_" || ch === "$";
}

function isJsIdentPart(ch: string): boolean {
  return isJsIdentStart(ch) || (ch >= "0" && ch <= "9");
}

function isHtmlSpace(ch: string): boolean {
  return ch === " " || ch === "\t" || ch === "\n" || ch === "\f" || ch === "\r";
}

function isJsSpace(ch: string): boolean {
  return isHtmlSpace(ch) || ch === "\v" || ch === "\u00a0" || ch === "\ufeff";
}

function scanJsRegexLiteralEnd(source: string, start: number): number {
  let i = start + 1;
  const n = source.length;
  let inClass = false;
  while (i < n) {
    const ch = source[i];
    if (ch === "\n" || ch === "\r") return -1;
    if (ch === "\\") {
      if (i + 1 >= n || source[i + 1] === "\n" || source[i + 1] === "\r") return -1;
      i += 2;
      continue;
    }
    if (inClass) {
      if (ch === "]") inClass = false;
      i++;
      continue;
    }
    if (ch === "[") {
      inClass = true;
      i++;
      continue;
    }
    if (ch === "/") {
      i++;
      while (i < n && isAsciiLetter(source[i])) i++;
      return i;
    }
    i++;
  }
  return -1;
}

function stripJsNonExecutable(source: string): string {
  // 剥离注释、字符串、正则字面量与模板字面量纯文本，仅保留可执行代码与模板插值表达式。
  const out: string[] = [];
  const templateBraces: number[] = [];
  let inTemplate = false;
  let canStartRegex = true;
  let afterDot = false;
  let i = 0;
  const n = source.length;
  while (i < n) {
    const ch = source[i];
    if (inTemplate) {
      if (ch === "\\") {
        i += 2;
        continue;
      }
      if (ch === "`") {
        inTemplate = false;
        canStartRegex = false;
        afterDot = false;
        out.push(" ");
        i++;
        continue;
      }
      if (ch === "$" && source[i + 1] === "{") {
        templateBraces.push(0);
        inTemplate = false;
        canStartRegex = true;
        afterDot = false;
        out.push(" ");
        i += 2;
        continue;
      }
      i++;
      continue;
    }
    if (isJsSpace(ch)) {
      out.push(ch);
      i++;
      continue;
    }
    const next = source[i + 1];
    if (ch === "/" && next === "/") {
      out.push(" ");
      i += 2;
      while (i < n && source[i] !== "\n" && source[i] !== "\r") i++;
      continue;
    }
    if (ch === "/" && next === "*") {
      out.push(" ");
      i += 2;
      while (i < n && !(source[i] === "*" && source[i + 1] === "/")) i++;
      if (i < n) i += 2;
      continue;
    }
    if (ch === "/" && canStartRegex) {
      const regexEnd = scanJsRegexLiteralEnd(source, i);
      if (regexEnd !== -1) {
        out.push(" ");
        i = regexEnd;
        canStartRegex = false;
        afterDot = false;
        continue;
      }
    }
    if (ch === "'" || ch === "\"") {
      const quote = ch;
      out.push(" ");
      i++;
      while (i < n) {
        const cur = source[i];
        if (cur === "\\") {
          i += source[i + 1] === "\r" && source[i + 2] === "\n" ? 3 : 2;
          continue;
        }
        if (cur === quote) {
          i++;
          break;
        }
        if (cur === "\n" || cur === "\r") break;
        i++;
      }
      canStartRegex = false;
      afterDot = false;
      continue;
    }
    if (ch === "`") {
      out.push(" ");
      inTemplate = true;
      i++;
      continue;
    }
    if (templateBraces.length > 0) {
      if (ch === "{") {
        templateBraces[templateBraces.length - 1]++;
      } else if (ch === "}") {
        if (templateBraces[templateBraces.length - 1] === 0) {
          templateBraces.pop();
          inTemplate = true;
          out.push(" ");
          i++;
          continue;
        }
        templateBraces[templateBraces.length - 1]--;
      }
    }
    if (isJsIdentStart(ch)) {
      const start = i;
      i++;
      while (i < n && isJsIdentPart(source[i])) i++;
      const word = source.slice(start, i);
      out.push(word);
      canStartRegex = !afterDot && JS_REGEX_PREFIX_KEYWORDS.has(word);
      afterDot = false;
      continue;
    }
    if ((ch === "+" && next === "+") || (ch === "-" && next === "-")) {
      out.push(ch, next);
      i += 2;
      afterDot = false;
      continue;
    }
    if (ch === ".") {
      out.push(ch);
      i++;
      canStartRegex = false;
      afterDot = true;
      continue;
    }
    out.push(ch);
    canStartRegex = ch === "/" || JS_REGEX_PREFIX_PUNCT.includes(ch);
    afterDot = false;
    i++;
  }
  return out.join("");
}

function findHtmlTagEnd(html: string, start: number): number {
  let i = start;
  let expectAttrValue = false;
  while (i < html.length) {
    const ch = html[i];
    if (expectAttrValue && (ch === "\"" || ch === "'")) {
      const endQuote = html.indexOf(ch, i + 1);
      if (endQuote === -1) return -1;
      i = endQuote + 1;
      expectAttrValue = false;
      continue;
    }
    if (ch === ">") return i;
    if (ch === "=") {
      expectAttrValue = true;
    } else if (!isHtmlSpace(ch)) {
      expectAttrValue = false;
    }
    i++;
  }
  return -1;
}

function hasUnclosedCriticalTag(html: string): boolean {
  // 按 HTML 原始文本/RCDATA 语义顺序扫描，避免误计注释、textarea/title 或脚本字面量内的标签。
  let i = 0;
  while (i < html.length) {
    const lt = html.indexOf("<", i);
    if (lt === -1) return false;
    i = lt;
    if (html.startsWith("<!--", i)) {
      const commentEnd = html.indexOf("-->", i + 4);
      if (commentEnd === -1) return false;
      i = commentEnd + 3;
      continue;
    }
    RAW_OR_RCDATA_OPEN_RE.lastIndex = i;
    const openMatch = RAW_OR_RCDATA_OPEN_RE.exec(html);
    if (openMatch) {
      const tag = openMatch[1].toLowerCase();
      const isCritical = tag === "script" || tag === "style";
      const tagEnd = findHtmlTagEnd(html, i + openMatch[0].length);
      if (tagEnd === -1) return isCritical;
      const closeRe = RAW_OR_RCDATA_CLOSE_RE[tag];
      closeRe.lastIndex = tagEnd + 1;
      const closeMatch = closeRe.exec(html);
      if (!closeMatch) return isCritical;
      i = closeMatch.index + closeMatch[0].length;
      continue;
    }
    CRITICAL_CLOSE_HERE_RE.lastIndex = i;
    if (CRITICAL_CLOSE_HERE_RE.exec(html)) return true;
    HTML_OPEN_TAG_RE.lastIndex = i;
    const tagMatch = HTML_OPEN_TAG_RE.exec(html);
    if (tagMatch) {
      const tagEnd = findHtmlTagEnd(html, i + tagMatch[0].length);
      if (tagEnd !== -1) {
        i = tagEnd + 1;
        continue;
      }
    }
    i++;
  }
  return false;
}

function hasForbiddenResources(fragment: DocumentFragment): boolean {
  for (const element of fragment.querySelectorAll("*")) {
    const tag = element.localName.toLowerCase();
    if (element instanceof HTMLTemplateElement && hasForbiddenResources(element.content)) return true;
    if (hasForbiddenCssResource(element.getAttribute("style") ?? "")
      || (tag === "style" && hasForbiddenCssResource(element.textContent ?? ""))) return true;
    if (tag === "script") {
      if (NETWORK_API_RE.test(stripJsNonExecutable(element.textContent ?? ""))) return true;
    }
    for (const attribute of element.attributes) {
      const name = attribute.name.toLowerCase();
      if (!["src", "href", "xlink:href", "action", "formaction", "poster"].includes(name)) continue;
      const value = normalizeResourceUrl(attribute.value);
      if (tag === "a" && ["href", "xlink:href"].includes(name)) {
        if (isLocalResource(value) || parseWebLink(value)) continue;
      } else if ((tag === "img" && name === "src")
        || (tag === "image" && ["href", "xlink:href"].includes(name)) || name === "poster") {
        if (isImageResource(value)) continue;
      } else if (isLocalResource(value)) continue;
      return true;
    }
  }
  return false;
}

export function validateUiHtmlClient(html: string): Array<{ code: string; message: string }> {
  const issues: Array<{ code: string; message: string }> = [];
  if (!html.trim()) issues.push({ code: "empty", message: "Card source is empty." });
  const size = new TextEncoder().encode(html).length;
  if (size > MAX_INTERACTIVE_HTML_BYTES) issues.push({ code: "too_large", message: `Card is ${size} bytes; limit is ${MAX_INTERACTIVE_HTML_BYTES}.` });
  const source = html.replace(/<!--[\s\S]*?-->/g, "");
  if (/<!doctype\b|<(?:html|head|body|base)\b|<meta\b[^>]*http-equiv/i.test(source)) {
    issues.push({ code: "forbidden_wrapper", message: "Use inner HTML without document wrappers." });
  }
  if (/<(?:iframe|object|embed|applet)\b/i.test(source)) issues.push({ code: "forbidden_tag", message: "Embedded frames and plugins are not allowed." });
  // template 的内容保持 inert，静态检查不会在宿主中执行脚本或加载图片。
  const template = document.createElement("template");
  template.innerHTML = html;
  if (hasForbiddenResources(template.content)) {
    issues.push({ code: "external_resource", message: "Only HTTP/HTTPS links and HTTPS, data: or blob: images are allowed; external scripts, styles and network APIs are blocked." });
  }
  if (hasUnclosedCriticalTag(html)) {
    issues.push({ code: "unclosed_critical_tag", message: "Close all script and style tags." });
  }
  return issues;
}

export function stripInteractiveUiForCopy(markdown: string, placeholder: (title: string | null) => string): string {
  let result = markdown;
  for (const block of findUiHtmlBlocks(markdown).reverse()) {
    const trailing = markdown.slice(block.start, block.end).endsWith("\n") ? "\n" : "";
    result = result.slice(0, block.start) + placeholder(extractUiHtmlTitle(block.html)) + trailing + result.slice(block.end);
  }
  return result;
}
