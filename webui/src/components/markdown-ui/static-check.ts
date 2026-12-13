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

function hasForbiddenResources(fragment: DocumentFragment): boolean {
  for (const element of fragment.querySelectorAll("*")) {
    const tag = element.localName.toLowerCase();
    if (element instanceof HTMLTemplateElement && hasForbiddenResources(element.content)) return true;
    if (hasForbiddenCssResource(element.getAttribute("style") ?? "")
      || (tag === "style" && hasForbiddenCssResource(element.textContent ?? ""))) return true;
    if (tag === "script") {
      const script = (element.textContent ?? "").replace(/\/\*[\s\S]*?\*\/|^\s*\/\/[^\n]*/gm, "");
      if (/\b(?:fetch|XMLHttpRequest|WebSocket|EventSource)\b/.test(script)) return true;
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
  if (["script", "style"].some((tag) =>
    (source.match(new RegExp(`<${tag}\\b`, "gi"))?.length ?? 0)
      !== (source.match(new RegExp(`</${tag}\\s*>`, "gi"))?.length ?? 0))) {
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
