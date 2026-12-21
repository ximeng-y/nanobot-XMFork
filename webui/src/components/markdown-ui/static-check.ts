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
const SCRIPT_CLOSE_OPEN_RE = /<\/script(?=[ \t\n\f\r/>])/iy;
const SCRIPT_OPEN_IN_ESCAPED_RE = /<script(?=[ \t\n\f\r/>])/iy;
const HTML_OPEN_TAG_RE = /<[a-zA-Z][^ \t\n\f\r/>]*(?=[ \t\n\f\r/>])/y;
const HTML_CLOSE_TAG_RE = /<\/([a-zA-Z][^ \t\n\f\r/>]*)(?=[ \t\n\f\r/>])/y;
const HTML_RAW_RCDATA_TAGS = new Set([
  "script", "style", "textarea", "title", "xmp", "iframe", "noembed", "noframes", "plaintext",
]);
const HTML_VOID_TAGS = new Set([
  "area", "base", "br", "col", "embed", "hr", "img", "input",
  "link", "meta", "param", "source", "track", "wbr",
]);
const FOREIGN_BREAKOUT_TAGS = new Set([
  "b", "big", "blockquote", "body", "br", "center", "code", "dd", "div", "dl", "dt", "em",
  "embed", "h1", "h2", "h3", "h4", "h5", "h6", "head", "hr", "i", "img", "li", "listing",
  "menu", "meta", "nobr", "ol", "p", "pre", "ruby", "s", "small", "span", "strong", "strike",
  "sub", "sup", "table", "tt", "u", "ul", "var",
]);
const SVG_HTML_INTEGRATION_TAGS = new Set(["foreignobject", "desc", "title"]);
const MATHML_TEXT_INTEGRATION_TAGS = new Set(["mi", "mo", "mn", "ms", "mtext"]);
const RAW_OR_RCDATA_CLOSE_OPEN_RE: Record<string, RegExp> = {
  style: /<\/style(?=[ \t\n\f\r/>])/gi,
  textarea: /<\/textarea(?=[ \t\n\f\r/>])/gi,
  title: /<\/title(?=[ \t\n\f\r/>])/gi,
  xmp: /<\/xmp(?=[ \t\n\f\r/>])/gi,
  iframe: /<\/iframe(?=[ \t\n\f\r/>])/gi,
  noembed: /<\/noembed(?=[ \t\n\f\r/>])/gi,
  noframes: /<\/noframes(?=[ \t\n\f\r/>])/gi,
};
const JS_REGEX_PREFIX_KEYWORDS = new Set([
  "return", "case", "default", "throw", "in", "instanceof", "typeof",
  "void", "delete", "new",
]);
const JS_REGEX_PREFIX_PUNCT = "([,{;:?=!&|^~+-*%<>";

interface JsFrame {
  kind: "root" | "paren" | "bracket" | "brace" | "template";
  parenRole: "expr" | "stmt" | "for" | "block_stmt" | "fn_stmt" | "fn_expr";
  forOfOk: boolean;
  fnAsync: boolean;
  fnGen: boolean;
  maybeAsyncArrow: boolean;
  closeAsExpr: boolean;
  isStmtScope: boolean;
  isClassBody: boolean;
  inClassFieldInit: boolean;
  isAsync: boolean;
  isGen: boolean;
  outerAsync: boolean;
  outerGen: boolean;
  arrowScopes: Array<[boolean, boolean, number]>;
  methodAsync: boolean;
  methodGen: boolean;
  expectMethodParen: boolean;
  isComputedMemberName: boolean;
  ternaryDepth: number;
  pendingClasses: Array<"stmt" | "expr">;
}

function makeJsFrame(partial: Partial<JsFrame> & { kind: JsFrame["kind"] }): JsFrame {
  return {
    parenRole: "expr",
    forOfOk: false,
    fnAsync: false,
    fnGen: false,
    maybeAsyncArrow: false,
    closeAsExpr: false,
    isStmtScope: false,
    isClassBody: false,
    inClassFieldInit: false,
    isAsync: false,
    isGen: false,
    outerAsync: false,
    outerGen: false,
    arrowScopes: [],
    methodAsync: false,
    methodGen: false,
    expectMethodParen: false,
    isComputedMemberName: false,
    ternaryDepth: 0,
    pendingClasses: [],
    ...partial,
  };
}

const JS_SPACES = new Set(
  " \t\n\f\r\v\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005"
  + "\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff",
);

function isAsiBreak(source: string, i: number, ch: string, next: string | undefined): boolean {
  // 上一行以值结束时，判断下一行首 token 是否必然触发 ASI（不能延续前一条表达式）。
  if ((ch === "+" && next === "+") || (ch === "-" && next === "-")) return true;
  if (ch === "." && next !== undefined && next >= "0" && next <= "9") return true;
  if (".([`?:+-*/%=<>&|^,;])}".includes(ch)) return false;
  if (isJsIdentStart(ch)) {
    const end = scanJsIdentEnd(source, i);
    const word = source.slice(i, end);
    return word !== "in" && word !== "instanceof";
  }
  return true;
}

function isAsciiLetter(ch: string): boolean {
  return (ch >= "a" && ch <= "z") || (ch >= "A" && ch <= "Z");
}

function isAsciiHex(ch: string): boolean {
  return (ch >= "0" && ch <= "9") || (ch >= "a" && ch <= "f") || (ch >= "A" && ch <= "F");
}

function isJsIdentStart(ch: string): boolean {
  return isAsciiLetter(ch) || ch === "_" || ch === "$" || (ch.charCodeAt(0) >= 0x80 && !JS_SPACES.has(ch));
}

function isJsIdentPart(ch: string): boolean {
  return isJsIdentStart(ch) || (ch >= "0" && ch <= "9");
}

function scanJsUnicodeEscape(source: string, start: number): number {
  const n = source.length;
  if (start + 1 >= n || source[start] !== "\\" || source[start + 1] !== "u") return -1;
  if (start + 2 < n && source[start + 2] === "{") {
    let j = start + 3;
    while (j < n && isAsciiHex(source[j])) j++;
    return j > start + 3 && j < n && source[j] === "}" ? j + 1 : -1;
  }
  if (start + 6 <= n) {
    for (let k = start + 2; k < start + 6; k++) {
      if (!isAsciiHex(source[k])) return -1;
    }
    return start + 6;
  }
  return -1;
}

function scanJsIdentEnd(source: string, start: number): number {
  const n = source.length;
  if (start >= n) return start;
  let i: number;
  if (isJsIdentStart(source[start])) {
    i = start + 1;
  } else {
    const escEnd = scanJsUnicodeEscape(source, start);
    if (escEnd === -1) return start;
    i = escEnd;
  }
  while (i < n) {
    if (isJsIdentPart(source[i])) {
      i++;
      continue;
    }
    const escEnd = scanJsUnicodeEscape(source, i);
    if (escEnd !== -1) {
      i = escEnd;
      continue;
    }
    break;
  }
  return i;
}

function scanJsNumberEnd(source: string, start: number): number {
  const n = source.length;
  let i = start;
  if (source[i] === ".") {
    i++;
    while (i < n && ((source[i] >= "0" && source[i] <= "9") || source[i] === "_")) i++;
  } else {
    if (source[i] === "0" && i + 1 < n && "xXbBoO".includes(source[i + 1])) {
      i += 2;
      while (i < n && isJsIdentPart(source[i])) i++;
      return i;
    }
    while (i < n && ((source[i] >= "0" && source[i] <= "9") || source[i] === "_")) i++;
    if (i < n && source[i] === ".") {
      i++;
      while (i < n && ((source[i] >= "0" && source[i] <= "9") || source[i] === "_")) i++;
    }
  }
  if (i < n && (source[i] === "e" || source[i] === "E")) {
    let expI = i + 1;
    if (expI < n && (source[expI] === "+" || source[expI] === "-")) expI++;
    if (expI < n && source[expI] >= "0" && source[expI] <= "9") {
      i = expI + 1;
      while (i < n && ((source[i] >= "0" && source[i] <= "9") || source[i] === "_")) i++;
    }
  }
  if (i < n && source[i] === "n") i++;
  return i;
}

function isHtmlSpace(ch: string): boolean {
  return ch === " " || ch === "\t" || ch === "\n" || ch === "\f" || ch === "\r";
}

function isJsLineTerminator(ch: string): boolean {
  return ch === "\n" || ch === "\r" || ch === "\u2028" || ch === "\u2029";
}

function isJsSpace(ch: string): boolean {
  return JS_SPACES.has(ch);
}

function scanJsRegexLiteralEnd(source: string, start: number): number {
  let i = start + 1;
  const n = source.length;
  let inClass = false;
  while (i < n) {
    const ch = source[i];
    if (isJsLineTerminator(ch)) return -1;
    if (ch === "\\") {
      if (i + 1 >= n || isJsLineTerminator(source[i + 1])) return -1;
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

function isMemberNamePos(top: JsFrame, prevToken: string, sameLineAsync: boolean): boolean {
  return top.kind === "brace"
    && !top.isStmtScope
    && !top.inClassFieldInit
    && top.pendingClasses.length === 0
    && (
      prevToken === "member_start"
      || prevToken === "static"
      || prevToken === "gen_star"
      || prevToken === "accessor"
      || (sameLineAsync && top.methodAsync)
    );
}

function stripJsNonExecutable(source: string): string {
  // 剥离注释、字符串、正则字面量与模板字面量纯文本，仅保留可执行代码与模板插值表达式。
  const out: string[] = [];
  const stack: JsFrame[] = [makeJsFrame({ kind: "root", isStmtScope: true })];
  let inTemplate = false;
  let canStartRegex = true;
  let stmtStart = true;
  let afterDot = false;
  let prevToken = "";
  let seenNewline = false;
  let asyncStmtStart = false;
  let pendingFnRole: "fn_stmt" | "fn_expr" | null = null;
  let pendingFnAsync = false;
  let pendingFnGen = false;
  let nextBrace: [boolean, boolean, boolean, boolean] | null = null;
  let arrowAsync = false;
  let i = 0;
  const n = source.length;
  while (i < n) {
    const ch = source[i];
    const top = stack[stack.length - 1];
    if (inTemplate) {
      if (ch === "\\") {
        i += 2;
        continue;
      }
      if (ch === "`") {
        inTemplate = false;
        canStartRegex = false;
        stmtStart = false;
        afterDot = false;
        prevToken = "value_end";
        seenNewline = false;
        out.push(" ");
        i++;
        continue;
      }
      if (ch === "$" && source[i + 1] === "{") {
        const activeScope = top.arrowScopes.length > 0 ? top.arrowScopes[top.arrowScopes.length - 1] : null;
        const curAsync = activeScope ? activeScope[0] : top.isAsync;
        const curGen = activeScope ? activeScope[1] : top.isGen;
        stack.push(makeJsFrame({
          kind: "template",
          isAsync: curAsync,
          isGen: curGen,
        }));
        inTemplate = false;
        canStartRegex = true;
        stmtStart = false;
        afterDot = false;
        prevToken = "";
        seenNewline = false;
        pendingFnRole = null;
        nextBrace = null;
        arrowAsync = false;
        out.push(" ");
        i += 2;
        continue;
      }
      i++;
      continue;
    }
    if (isJsSpace(ch)) {
      if (isJsLineTerminator(ch)) seenNewline = true;
      out.push(ch);
      i++;
      continue;
    }
    const next = source[i + 1];
    if (ch === "/" && next === "/") {
      out.push(" ");
      i += 2;
      while (i < n && !isJsLineTerminator(source[i])) i++;
      continue;
    }
    if (ch === "/" && next === "*") {
      out.push(" ");
      i += 2;
      while (i < n && !(source[i] === "*" && source[i + 1] === "/")) {
        if (isJsLineTerminator(source[i])) seenNewline = true;
        i++;
      }
      if (i < n) i += 2;
      continue;
    }
    if (seenNewline && (prevToken === "return" || prevToken === "yield") && top.isStmtScope) {
      top.arrowScopes.length = 0;
      top.ternaryDepth = 0;
      stmtStart = true;
      canStartRegex = true;
      prevToken = "";
    }
    if (seenNewline && !canStartRegex) {
      const asiBreak = isAsiBreak(source, i, ch, next);
      if (asiBreak && top.arrowScopes.length > 0) top.arrowScopes.length = 0;
      if (
        asiBreak
        && top.isStmtScope
        && top.pendingClasses.length === 0
        && pendingFnRole === null
        && nextBrace === null
        && prevToken !== "if"
        && prevToken !== "while"
        && prevToken !== "for"
        && prevToken !== "with"
        && prevToken !== "switch"
        && prevToken !== "catch"
        && prevToken !== "decl"
        && prevToken !== "extends"
      ) {
        stmtStart = true;
        canStartRegex = true;
        prevToken = "";
        top.ternaryDepth = 0;
      }
      if (
        top.isClassBody
        && top.pendingClasses.length === 0
        && pendingFnRole === null
        && nextBrace === null
        && (asiBreak || (!top.inClassFieldInit && (ch === "*" || ch === "[")))
      ) {
        prevToken = "member_start";
        top.inClassFieldInit = false;
        top.methodAsync = false;
        top.methodGen = false;
        top.expectMethodParen = false;
        top.ternaryDepth = 0;
      }
    }
    const activeScope = top.arrowScopes.length > 0 ? top.arrowScopes[top.arrowScopes.length - 1] : null;
    const curAsync = activeScope ? activeScope[0] : top.isAsync;
    const curGen = activeScope ? activeScope[1] : top.isGen;
    if (ch === "/" && canStartRegex) {
      const regexEnd = scanJsRegexLiteralEnd(source, i);
      if (regexEnd !== -1) {
        out.push(" ");
        i = regexEnd;
        top.expectMethodParen = false;
        canStartRegex = false;
        stmtStart = false;
        afterDot = false;
        prevToken = "value_end";
        seenNewline = false;
        pendingFnRole = null;
        nextBrace = null;
        arrowAsync = false;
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
      const sameLineAsync = prevToken === "async" && !seenNewline;
      const inMemberContainer = top.kind === "brace" && !top.isStmtScope;
      const inMemberName = isMemberNamePos(top, prevToken, sameLineAsync);
      if (inMemberContainer && !inMemberName) {
        top.methodAsync = false;
        top.methodGen = false;
      }
      top.expectMethodParen = inMemberName;
      canStartRegex = false;
      stmtStart = false;
      afterDot = false;
      prevToken = "value_end";
      seenNewline = false;
      pendingFnRole = null;
      nextBrace = null;
      arrowAsync = false;
      continue;
    }
    if (ch === "`") {
      out.push(" ");
      inTemplate = true;
      top.expectMethodParen = false;
      seenNewline = false;
      pendingFnRole = null;
      nextBrace = null;
      arrowAsync = false;
      i++;
      continue;
    }
    if ((ch >= "0" && ch <= "9") || (ch === "." && next !== undefined && next >= "0" && next <= "9")) {
      const start = i;
      i = scanJsNumberEnd(source, start);
      out.push(source.slice(start, i));
      const sameLineAsync = prevToken === "async" && !seenNewline;
      const inMemberContainer = top.kind === "brace" && !top.isStmtScope;
      const inMemberName = isMemberNamePos(top, prevToken, sameLineAsync);
      if (inMemberContainer && !inMemberName) {
        top.methodAsync = false;
        top.methodGen = false;
      }
      top.expectMethodParen = inMemberName;
      canStartRegex = false;
      stmtStart = false;
      afterDot = false;
      prevToken = "value_end";
      seenNewline = false;
      pendingFnRole = null;
      nextBrace = null;
      arrowAsync = false;
      continue;
    }
    if (ch === "#" && i + 1 < n) {
      const privEnd = scanJsIdentEnd(source, i + 1);
      if (privEnd > i + 1) {
        const start = i;
        i = privEnd;
        out.push(source.slice(start, i));
        const sameLineAsync = prevToken === "async" && !seenNewline;
        seenNewline = false;
        const inMemberContainer = top.kind === "brace" && !top.isStmtScope;
        const inMemberName = isMemberNamePos(top, prevToken, sameLineAsync);
        if (inMemberContainer && !inMemberName) {
          top.methodAsync = false;
          top.methodGen = false;
        }
        top.expectMethodParen = inMemberName;
        canStartRegex = false;
        stmtStart = false;
        afterDot = false;
        prevToken = "ident";
        pendingFnRole = null;
        nextBrace = null;
        arrowAsync = false;
        continue;
      }
    }
    const identEnd = scanJsIdentEnd(source, i);
    if (identEnd > i) {
      const start = i;
      i = identEnd;
      const word = source.slice(start, i);
      out.push(word);
      const sameLineAsync = prevToken === "async" && !seenNewline;
      seenNewline = false;
      if (afterDot) {
        top.expectMethodParen = false;
        canStartRegex = false;
        stmtStart = false;
        afterDot = false;
        prevToken = "ident";
        pendingFnRole = null;
        nextBrace = null;
        arrowAsync = false;
        continue;
      }
      if (pendingFnRole !== null) {
        top.expectMethodParen = false;
        canStartRegex = false;
        stmtStart = false;
        prevToken = "ident";
        nextBrace = null;
        arrowAsync = false;
        continue;
      }
      const inMemberContainer = top.kind === "brace" && !top.isStmtScope;
      const inMemberName = isMemberNamePos(top, prevToken, sameLineAsync);
      if (inMemberName) {
        if (word === "async" && (prevToken === "member_start" || prevToken === "static")) {
          asyncStmtStart = stmtStart;
          top.methodAsync = true;
          top.expectMethodParen = true;
          canStartRegex = false;
          stmtStart = false;
          prevToken = "async";
          nextBrace = null;
          arrowAsync = false;
          continue;
        }
        if (word === "static" && top.isClassBody && prevToken === "member_start") {
          top.expectMethodParen = true;
          canStartRegex = false;
          stmtStart = false;
          prevToken = "static";
          nextBrace = null;
          arrowAsync = false;
          continue;
        }
        if ((word === "get" || word === "set") && (prevToken === "member_start" || prevToken === "static")) {
          top.expectMethodParen = true;
          canStartRegex = false;
          stmtStart = false;
          prevToken = "accessor";
          nextBrace = null;
          arrowAsync = false;
          continue;
        }
        // 对象/类成员名允许任意 IdentifierName（含 if/catch/switch/function 等保留字）。
        top.expectMethodParen = true;
        canStartRegex = false;
        stmtStart = false;
        prevToken = "ident";
        nextBrace = null;
        arrowAsync = false;
        continue;
      }
      top.expectMethodParen = false;
      if (word === "async") {
        asyncStmtStart = stmtStart;
        canStartRegex = false;
        stmtStart = false;
        prevToken = "async";
        nextBrace = null;
        arrowAsync = false;
      } else if (word === "function") {
        const isAsyncFn = sameLineAsync;
        const fnIsStmt = isAsyncFn ? asyncStmtStart : stmtStart;
        pendingFnRole = fnIsStmt ? "fn_stmt" : "fn_expr";
        pendingFnAsync = isAsyncFn;
        pendingFnGen = false;
        top.methodAsync = false;
        top.methodGen = false;
        canStartRegex = false;
        stmtStart = false;
        prevToken = "";
        nextBrace = null;
        arrowAsync = false;
      } else if (word === "class") {
        top.pendingClasses.push(stmtStart ? "stmt" : "expr");
        top.methodAsync = false;
        top.methodGen = false;
        canStartRegex = false;
        stmtStart = false;
        prevToken = "";
        nextBrace = null;
        arrowAsync = false;
      } else if (word === "extends") {
        canStartRegex = true;
        stmtStart = false;
        prevToken = "extends";
        nextBrace = null;
        arrowAsync = false;
      } else if (word === "if" || word === "while" || word === "for" || word === "with" || word === "switch") {
        canStartRegex = false;
        stmtStart = false;
        prevToken = word;
        nextBrace = null;
        arrowAsync = false;
      } else if (word === "catch") {
        canStartRegex = false;
        stmtStart = true;
        prevToken = "catch";
        nextBrace = null;
        arrowAsync = false;
      } else if (word === "try" || word === "finally") {
        canStartRegex = false;
        stmtStart = true;
        prevToken = "";
        nextBrace = null;
        arrowAsync = false;
      } else if (word === "do" || word === "else") {
        canStartRegex = true;
        stmtStart = true;
        prevToken = "";
        nextBrace = null;
        arrowAsync = false;
      } else if (word === "return") {
        canStartRegex = true;
        stmtStart = false;
        prevToken = "return";
        nextBrace = null;
        arrowAsync = false;
      } else if (JS_REGEX_PREFIX_KEYWORDS.has(word)) {
        canStartRegex = true;
        stmtStart = false;
        prevToken = "";
        nextBrace = null;
        arrowAsync = false;
      } else if (word === "const" || word === "let" || word === "var") {
        canStartRegex = false;
        stmtStart = false;
        prevToken = "decl";
        nextBrace = null;
        arrowAsync = false;
      } else if (word === "of") {
        const isForOf = top.kind === "paren"
          && top.parenRole === "for"
          && top.forOfOk
          && (prevToken === "ident" || prevToken === "value_end");
        canStartRegex = isForOf;
        stmtStart = false;
        prevToken = isForOf ? "" : "ident";
        nextBrace = null;
        arrowAsync = false;
      } else if (word === "await") {
        if (prevToken === "for") {
          canStartRegex = false;
          stmtStart = false;
          prevToken = "for";
        } else {
          canStartRegex = curAsync;
          stmtStart = false;
          prevToken = curAsync ? "" : "ident";
        }
        nextBrace = null;
        arrowAsync = false;
      } else if (word === "yield") {
        canStartRegex = curGen;
        stmtStart = false;
        prevToken = curGen ? "yield" : "ident";
        nextBrace = null;
        arrowAsync = false;
      } else {
        if (inMemberContainer && !sameLineAsync && !top.methodGen) {
          top.methodAsync = false;
        }
        canStartRegex = false;
        stmtStart = false;
        prevToken = "ident";
        nextBrace = null;
        arrowAsync = sameLineAsync;
      }
      continue;
    }
    if (ch === "=" && next === ">") {
      out.push("=>");
      i += 2;
      top.expectMethodParen = false;
      canStartRegex = true;
      stmtStart = false;
      afterDot = false;
      prevToken = "arrow";
      seenNewline = false;
      pendingFnRole = null;
      nextBrace = [false, true, arrowAsync, false];
      top.arrowScopes.push([arrowAsync, false, top.ternaryDepth]);
      arrowAsync = false;
      continue;
    }
    if ((ch === "+" && next === "+") || (ch === "-" && next === "-")) {
      out.push(ch, next);
      i += 2;
      top.expectMethodParen = false;
      stmtStart = false;
      afterDot = false;
      prevToken = "";
      seenNewline = false;
      pendingFnRole = null;
      nextBrace = null;
      arrowAsync = false;
      continue;
    }
    if (ch === "?" && next === "?") {
      out.push("??");
      i += 2;
      top.expectMethodParen = false;
      canStartRegex = true;
      stmtStart = false;
      afterDot = false;
      prevToken = "";
      seenNewline = false;
      pendingFnRole = null;
      nextBrace = null;
      arrowAsync = false;
      continue;
    }
    if (ch === "?" && next === "." && !(i + 2 < n && source[i + 2] >= "0" && source[i + 2] <= "9")) {
      out.push("?.");
      i += 2;
      top.expectMethodParen = false;
      canStartRegex = false;
      stmtStart = false;
      afterDot = true;
      prevToken = "";
      seenNewline = false;
      pendingFnRole = null;
      nextBrace = null;
      arrowAsync = false;
      continue;
    }
    if (ch === "(") {
      out.push("(");
      i++;
      let parenRole: JsFrame["parenRole"];
      let fnAsync = false;
      let fnGen = false;
      let maybeAsyncArrow = false;
      let paramAsync = curAsync;
      let paramGen = curGen;
      if (pendingFnRole !== null) {
        parenRole = pendingFnRole;
        fnAsync = pendingFnAsync;
        fnGen = pendingFnGen;
        paramAsync = fnAsync;
        paramGen = fnGen;
        top.expectMethodParen = false;
      } else if (top.kind === "brace" && !top.isStmtScope && top.expectMethodParen) {
        parenRole = "fn_stmt";
        if (prevToken !== "async") {
          fnAsync = top.methodAsync;
          fnGen = top.methodGen;
        }
        paramAsync = fnAsync;
        paramGen = fnGen;
        top.methodAsync = false;
        top.methodGen = false;
        top.expectMethodParen = false;
      } else if (prevToken === "if" || prevToken === "while" || prevToken === "with") {
        parenRole = "stmt";
        top.expectMethodParen = false;
      } else if (prevToken === "for") {
        parenRole = "for";
        top.expectMethodParen = false;
      } else if (prevToken === "switch" || prevToken === "catch") {
        parenRole = "block_stmt";
        top.expectMethodParen = false;
      } else {
        parenRole = "expr";
        if (prevToken === "async") {
          maybeAsyncArrow = !seenNewline;
        }
        top.methodAsync = false;
        top.methodGen = false;
        top.expectMethodParen = false;
      }
      stack.push(makeJsFrame({
        kind: "paren",
        parenRole,
        forOfOk: parenRole === "for",
        fnAsync,
        fnGen,
        maybeAsyncArrow,
        isAsync: paramAsync,
        isGen: paramGen,
      }));
      canStartRegex = true;
      stmtStart = false;
      afterDot = false;
      prevToken = "";
      seenNewline = false;
      pendingFnRole = null;
      nextBrace = null;
      arrowAsync = false;
      continue;
    }
    if (ch === ")") {
      out.push(")");
      i++;
      if (stack.length > 1 && stack[stack.length - 1].kind === "paren") {
        const closed = stack.pop()!;
        const parent = stack[stack.length - 1];
        const parentScope = parent.arrowScopes.length > 0 ? parent.arrowScopes[parent.arrowScopes.length - 1] : null;
        const parentAsync = parentScope ? parentScope[0] : parent.isAsync;
        const parentGen = parentScope ? parentScope[1] : parent.isGen;
        if (closed.parenRole === "stmt" || closed.parenRole === "for") {
          canStartRegex = true;
          stmtStart = true;
          prevToken = "";
          nextBrace = null;
          arrowAsync = false;
        } else if (closed.parenRole === "block_stmt") {
          canStartRegex = false;
          stmtStart = false;
          prevToken = "";
          nextBrace = [false, true, parentAsync, parentGen];
          arrowAsync = false;
        } else if (closed.parenRole === "fn_stmt") {
          canStartRegex = false;
          stmtStart = false;
          prevToken = "";
          nextBrace = [false, true, closed.fnAsync, closed.fnGen];
          arrowAsync = false;
        } else if (closed.parenRole === "fn_expr") {
          canStartRegex = false;
          stmtStart = false;
          prevToken = "";
          nextBrace = [true, true, closed.fnAsync, closed.fnGen];
          arrowAsync = false;
        } else {
          canStartRegex = false;
          stmtStart = false;
          prevToken = "value_end";
          nextBrace = null;
          arrowAsync = closed.maybeAsyncArrow;
        }
      } else {
        canStartRegex = false;
        stmtStart = false;
        prevToken = "value_end";
        nextBrace = null;
        arrowAsync = false;
      }
      afterDot = false;
      seenNewline = false;
      pendingFnRole = null;
      continue;
    }
    if (ch === "[") {
      out.push("[");
      i++;
      const sameLineAsync = prevToken === "async" && !seenNewline;
      if (top.kind === "brace" && !top.isStmtScope && prevToken === "async" && seenNewline) {
        top.methodAsync = false;
      }
      const isComputedMemberName = isMemberNamePos(top, prevToken, sameLineAsync);
      top.expectMethodParen = false;
      const bracketAsync = isComputedMemberName && top.isClassBody ? top.outerAsync : curAsync;
      const bracketGen = isComputedMemberName && top.isClassBody ? top.outerGen : curGen;
      stack.push(makeJsFrame({
        kind: "bracket",
        isComputedMemberName,
        isAsync: bracketAsync,
        isGen: bracketGen,
      }));
      canStartRegex = true;
      stmtStart = false;
      afterDot = false;
      prevToken = "";
      seenNewline = false;
      pendingFnRole = null;
      nextBrace = null;
      arrowAsync = false;
      continue;
    }
    if (ch === "]") {
      out.push("]");
      i++;
      if (stack.length > 1 && stack[stack.length - 1].kind === "bracket") {
        const closed = stack.pop()!;
        if (closed.isComputedMemberName) stack[stack.length - 1].expectMethodParen = true;
      }
      canStartRegex = false;
      stmtStart = false;
      afterDot = false;
      prevToken = "value_end";
      seenNewline = false;
      pendingFnRole = null;
      nextBrace = null;
      arrowAsync = false;
      continue;
    }
    if (ch === "{") {
      out.push("{");
      i++;
      top.expectMethodParen = false;
      let closeAsExpr: boolean;
      let isStmtScope: boolean;
      let isClassBody = false;
      let fnAsync: boolean;
      let fnGen: boolean;
      if (nextBrace !== null) {
        [closeAsExpr, isStmtScope, fnAsync, fnGen] = nextBrace;
        if (prevToken === "arrow" && top.arrowScopes.length > 0) top.arrowScopes.pop();
      } else if (top.pendingClasses.length > 0 && !canStartRegex && prevToken !== "extends") {
        closeAsExpr = top.pendingClasses.pop() === "expr";
        isStmtScope = false;
        isClassBody = true;
        fnAsync = false;
        fnGen = false;
      } else if (prevToken === "decl") {
        closeAsExpr = true;
        isStmtScope = false;
        fnAsync = curAsync;
        fnGen = curGen;
      } else if (stmtStart || !canStartRegex) {
        closeAsExpr = false;
        isStmtScope = true;
        fnAsync = curAsync;
        fnGen = curGen;
      } else {
        closeAsExpr = true;
        isStmtScope = false;
        fnAsync = curAsync;
        fnGen = curGen;
      }
      stack.push(makeJsFrame({
        kind: "brace",
        closeAsExpr,
        isStmtScope,
        isClassBody,
        isAsync: fnAsync,
        isGen: fnGen,
        outerAsync: isClassBody ? curAsync : false,
        outerGen: isClassBody ? curGen : false,
      }));
      canStartRegex = true;
      stmtStart = isStmtScope;
      afterDot = false;
      prevToken = isStmtScope ? "" : "member_start";
      seenNewline = false;
      pendingFnRole = null;
      nextBrace = null;
      arrowAsync = false;
      continue;
    }
    if (ch === "}") {
      if (stack.length > 1 && stack[stack.length - 1].kind === "template") {
        stack.pop();
        inTemplate = true;
        seenNewline = false;
        pendingFnRole = null;
        nextBrace = null;
        arrowAsync = false;
        out.push(" ");
        i++;
        continue;
      }
      out.push("}");
      i++;
      if (stack.length > 1 && stack[stack.length - 1].kind === "brace") {
        const closed = stack.pop()!;
        const parent = stack[stack.length - 1];
        parent.expectMethodParen = false;
        canStartRegex = !closed.closeAsExpr;
        stmtStart = !closed.closeAsExpr;
        if (parent.kind === "brace" && !parent.isStmtScope && !closed.closeAsExpr) {
          prevToken = "member_start";
          parent.inClassFieldInit = false;
          parent.methodAsync = false;
          parent.methodGen = false;
        } else {
          prevToken = closed.closeAsExpr ? "value_end" : "";
        }
      } else {
        canStartRegex = false;
        stmtStart = false;
        prevToken = "";
      }
      afterDot = false;
      seenNewline = false;
      pendingFnRole = null;
      nextBrace = null;
      arrowAsync = false;
      continue;
    }
    if (ch === "*") {
      out.push("*");
      i++;
      top.expectMethodParen = false;
      if (pendingFnRole !== null) {
        pendingFnGen = true;
        afterDot = false;
        seenNewline = false;
        continue;
      }
      if (top.kind === "brace" && !top.isStmtScope && (
        prevToken === "member_start" || prevToken === "static" || (prevToken === "async" && !seenNewline)
      )) {
        top.methodGen = true;
        canStartRegex = false;
        stmtStart = false;
        afterDot = false;
        prevToken = "gen_star";
        seenNewline = false;
        nextBrace = null;
        arrowAsync = false;
        continue;
      }
      canStartRegex = true;
      stmtStart = false;
      afterDot = false;
      prevToken = "";
      seenNewline = false;
      nextBrace = null;
      arrowAsync = false;
      continue;
    }
    if (ch === "." && next === "." && i + 2 < n && source[i + 2] === ".") {
      out.push("...");
      i += 3;
      top.expectMethodParen = false;
      canStartRegex = true;
      stmtStart = false;
      afterDot = false;
      prevToken = "";
      seenNewline = false;
      pendingFnRole = null;
      nextBrace = null;
      arrowAsync = false;
      continue;
    }
    if (ch === ".") {
      out.push(".");
      i++;
      top.expectMethodParen = false;
      canStartRegex = false;
      stmtStart = false;
      afterDot = true;
      prevToken = "";
      seenNewline = false;
      pendingFnRole = null;
      nextBrace = null;
      arrowAsync = false;
      continue;
    }
    if (ch === ";") {
      out.push(";");
      i++;
      if (top.kind === "paren" && top.parenRole === "for") top.forOfOk = false;
      top.ternaryDepth = 0;
      top.pendingClasses.length = 0;
      top.arrowScopes.length = 0;
      top.inClassFieldInit = false;
      top.methodAsync = false;
      top.methodGen = false;
      top.expectMethodParen = false;
      canStartRegex = true;
      stmtStart = true;
      afterDot = false;
      prevToken = top.kind === "brace" && !top.isStmtScope ? "member_start" : "";
      seenNewline = false;
      pendingFnRole = null;
      nextBrace = null;
      arrowAsync = false;
      continue;
    }
    if (ch === ",") {
      out.push(",");
      i++;
      top.arrowScopes.length = 0;
      top.methodAsync = false;
      top.methodGen = false;
      top.expectMethodParen = false;
      canStartRegex = true;
      stmtStart = false;
      afterDot = false;
      prevToken = top.kind === "brace" && !top.isStmtScope ? "member_start" : "";
      seenNewline = false;
      pendingFnRole = null;
      nextBrace = null;
      arrowAsync = false;
      continue;
    }
    if (ch === "?") {
      out.push("?");
      i++;
      top.ternaryDepth++;
      top.expectMethodParen = false;
      canStartRegex = true;
      stmtStart = false;
      afterDot = false;
      prevToken = "";
      seenNewline = false;
      pendingFnRole = null;
      nextBrace = null;
      arrowAsync = false;
      continue;
    }
    if (ch === ":") {
      out.push(":");
      i++;
      if (top.ternaryDepth > 0) {
        top.ternaryDepth--;
        stmtStart = false;
        while (top.arrowScopes.length > 0 && top.ternaryDepth < top.arrowScopes[top.arrowScopes.length - 1][2]) {
          top.arrowScopes.pop();
        }
      } else {
        stmtStart = top.isStmtScope;
        top.arrowScopes.length = 0;
      }
      top.methodAsync = false;
      top.methodGen = false;
      top.expectMethodParen = false;
      canStartRegex = true;
      afterDot = false;
      prevToken = "";
      seenNewline = false;
      pendingFnRole = null;
      nextBrace = null;
      arrowAsync = false;
      continue;
    }
    if (ch === "=") {
      out.push("=");
      i++;
      if (top.kind === "paren" && top.parenRole === "for") top.forOfOk = false;
      if (top.isClassBody) top.inClassFieldInit = true;
      top.methodAsync = false;
      top.methodGen = false;
      top.expectMethodParen = false;
      canStartRegex = true;
      stmtStart = false;
      afterDot = false;
      prevToken = "";
      seenNewline = false;
      pendingFnRole = null;
      nextBrace = null;
      arrowAsync = false;
      continue;
    }
    out.push(ch);
    top.expectMethodParen = false;
    canStartRegex = ch === "/" || JS_REGEX_PREFIX_PUNCT.includes(ch);
    stmtStart = false;
    afterDot = false;
    prevToken = "";
    seenNewline = false;
    pendingFnRole = null;
    nextBrace = null;
    arrowAsync = false;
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

const HTML_NAMED_ENTITIES: Record<string, string> = {
  excl: "!", QUOT: "\"", quot: "\"", num: "#", dollar: "$", percnt: "%", AMP: "&", amp: "&",
  apos: "'", lpar: "(", rpar: ")", ast: "*", midast: "*", plus: "+", comma: ",", period: ".",
  sol: "/", colon: ":", semi: ";", LT: "<", lt: "<", equals: "=", GT: ">", gt: ">", quest: "?",
  commat: "@", lbrack: "[", lsqb: "[", bsol: "\\", rbrack: "]", rsqb: "]", Hat: "^",
  lowbar: "_", UnderBar: "_", DiacriticalGrave: "`", grave: "`", lbrace: "{", lcub: "{",
  verbar: "|", vert: "|", VerticalLine: "|", rbrace: "}", rcub: "}",
};
const HTML_LEGACY_ENTITIES: Record<string, string> = {
  amp: "&", AMP: "&", lt: "<", LT: "<", gt: ">", GT: ">", quot: "\"", QUOT: "\"",
};

function decodeHtmlAttributeValue(value: string): string {
  if (!value.includes("&")) return value;
  let result = "";
  let i = 0;
  while (i < value.length) {
    const amp = value.indexOf("&", i);
    if (amp === -1) {
      result += value.slice(i);
      break;
    }
    result += value.slice(i, amp);
    i = amp + 1;
    if (value[i] === "#") {
      const numeric = /^(?:[xX]([0-9a-fA-F]+)|([0-9]+));?/.exec(value.slice(i + 1));
      if (numeric) {
        const codePoint = numeric[1] !== undefined ? Number.parseInt(numeric[1], 16) : Number.parseInt(numeric[2], 10);
        result += (codePoint === 0 || codePoint > 0x10ffff || (codePoint >= 0xd800 && codePoint <= 0xdfff))
          ? "\ufffd"
          : String.fromCodePoint(codePoint);
        i += 1 + numeric[0].length;
        continue;
      }
    } else {
      const named = /^([A-Za-z][A-Za-z0-9]*)(;?)/.exec(value.slice(i));
      if (named) {
        const entity = named[2] === ";"
          ? HTML_NAMED_ENTITIES[named[1]]
          : HTML_LEGACY_ENTITIES[named[1]];
        if (entity !== undefined) {
          result += entity;
          i += named[0].length;
          continue;
        }
      }
    }
    result += "&";
  }
  return result;
}

function parseHtmlTagSyntax(html: string, start: number, end: number): { attrs: Map<string, string>; selfClosing: boolean } {
  // 解析开始标签属性与自闭合标记，用于命名空间与集成点判定。
  const attrs = new Map<string, string>();
  let selfClosing = false;
  let i = start;
  while (i < end) {
    const ch = html[i];
    if (isHtmlSpace(ch)) {
      i++;
      continue;
    }
    if (ch === ">") break;
    if (ch === "/") {
      if (i + 1 === end) selfClosing = true;
      i++;
      continue;
    }
    const nameStart = i;
    while (i < end && !isHtmlSpace(html[i]) && !"/=>".includes(html[i])) i++;
    const name = html.slice(nameStart, i).toLowerCase();
    if (!name) {
      i++;
      continue;
    }
    while (i < end && isHtmlSpace(html[i])) i++;
    let value = "";
    if (i < end && html[i] === "=") {
      i++;
      while (i < end && isHtmlSpace(html[i])) i++;
      if (i < end && (html[i] === "\"" || html[i] === "'")) {
        const quote = html[i];
        i++;
        const valueStart = i;
        while (i < end && html[i] !== quote) i++;
        value = html.slice(valueStart, i);
        if (i < end) i++;
      } else {
        const valueStart = i;
        while (i < end && !isHtmlSpace(html[i]) && html[i] !== ">") i++;
        value = html.slice(valueStart, i);
      }
    }
    if (!attrs.has(name)) attrs.set(name, decodeHtmlAttributeValue(value));
  }
  return { attrs, selfClosing };
}

interface HtmlOpenElement {
  tag: string;
  namespace: "html" | "svg" | "math";
  htmlIntegration: boolean;
  mathTextIntegration: boolean;
  textChunks: string[] | null;
}

class HtmlContextTracker {
  // 按 HTML5 片段解析规则跟踪命名空间、集成点与外源内容 breakout 边界。
  private stack: HtmlOpenElement[] = [];
  private readonly onPop: ((element: HtmlOpenElement) => void) | null;

  constructor(onPop: ((element: HtmlOpenElement) => void) | null = null) {
    this.onPop = onPop;
  }

  private isIntegrationPoint(element: HtmlOpenElement): boolean {
    return element.htmlIntegration || element.mathTextIntegration;
  }

  private popTo(index: number): void {
    while (this.stack.length > index) {
      const element = this.stack.pop()!;
      if (this.onPop) this.onPop(element);
    }
  }

  private popForeignToHtmlContext(): void {
    while (this.stack.length > 0) {
      const top = this.stack[this.stack.length - 1];
      if (top.namespace === "html" || this.isIntegrationPoint(top)) break;
      this.popTo(this.stack.length - 1);
    }
  }

  isHtmlCurrent(): boolean {
    return this.stack.length === 0 || this.stack[this.stack.length - 1].namespace === "html";
  }

  isForeignNamespaceCurrent(): boolean {
    return this.stack.length > 0 && this.stack[this.stack.length - 1].namespace !== "html";
  }

  isHtmlStart(tag: string, attrs: Map<string, string>): boolean {
    if (this.stack.length === 0) return true;
    const top = this.stack[this.stack.length - 1];
    if (top.namespace === "html") return true;
    if (top.mathTextIntegration && tag !== "mglyph" && tag !== "malignmark") return true;
    if (top.namespace === "math" && top.tag === "annotation-xml" && tag === "svg") return true;
    if (top.htmlIntegration) return true;
    if (FOREIGN_BREAKOUT_TAGS.has(tag)
      || (tag === "font" && (attrs.has("color") || attrs.has("face") || attrs.has("size")))) {
      this.popForeignToHtmlContext();
      return true;
    }
    return false;
  }

  enterHtmlStart(tag: string, selfClosing = false): void {
    if (tag === "svg" || tag === "math") {
      if (!selfClosing) {
        this.stack.push({
          tag,
          namespace: tag === "svg" ? "svg" : "math",
          htmlIntegration: false,
          mathTextIntegration: false,
          textChunks: null,
        });
      }
      return;
    }
    if (!HTML_VOID_TAGS.has(tag)) {
      this.stack.push({
        tag,
        namespace: "html",
        htmlIntegration: false,
        mathTextIntegration: false,
        textChunks: null,
      });
    }
  }

  enterForeignStart(tag: string, attrs: Map<string, string>, selfClosing = false): void {
    if (this.stack.length === 0 || selfClosing) return;
    const parentNamespace = this.stack[this.stack.length - 1].namespace;
    const namespace = parentNamespace;
    const htmlIntegration = (namespace === "svg" && SVG_HTML_INTEGRATION_TAGS.has(tag))
      || (namespace === "math"
        && tag === "annotation-xml"
        && ["text/html", "application/xhtml+xml"].includes((attrs.get("encoding") ?? "").toLowerCase()));
    this.stack.push({
      tag,
      namespace,
      htmlIntegration,
      mathTextIntegration: namespace === "math" && MATHML_TEXT_INTEGRATION_TAGS.has(tag),
      textChunks: tag === "script" || tag === "style" ? [] : null,
    });
  }

  endElement(tag: string): void {
    if (this.isForeignNamespaceCurrent() && (tag === "p" || tag === "br")) {
      this.popForeignToHtmlContext();
    }
    if (this.stack.length > 0 && this.stack[this.stack.length - 1].namespace !== "html") {
      for (let index = this.stack.length - 1; index >= 0; index--) {
        const element = this.stack[index];
        if (element.namespace === "html") break;
        if (element.tag === tag) {
          this.popTo(index);
          return;
        }
      }
    }
    for (let index = this.stack.length - 1; index >= 0; index--) {
      if (this.stack[index].tag === tag) {
        this.popTo(index);
        return;
      }
    }
  }

  addText(text: string): void {
    if (!text || this.stack.length === 0) return;
    const top = this.stack[this.stack.length - 1];
    if (top.textChunks !== null) top.textChunks.push(text);
  }

  hasOpenCriticalElement(): boolean {
    return this.stack.some((element) => element.tag === "script" || element.tag === "style");
  }

  finish(): void {
    this.popTo(0);
  }
}

function findScriptEnd(html: string, contentStart: number): [number, number] | null {
  // 按 WHATWG HTML5 script data / escaped / double-escaped 状态机定位真正的 </script>。
  let state = 0; // 0: DATA, 1: ESCAPED, 2: DOUBLE_ESCAPED
  let dashes = 0;
  let i = contentStart;
  const n = html.length;
  while (i < n) {
    const ch = html[i];
    if (state === 0) {
      if (html.startsWith("<!--", i)) {
        state = 1;
        dashes = 2;
        i += 4;
        continue;
      }
      SCRIPT_CLOSE_OPEN_RE.lastIndex = i;
      if (SCRIPT_CLOSE_OPEN_RE.exec(html)) {
        const tagEnd = findHtmlTagEnd(html, i + 8);
        if (tagEnd === -1) return null;
        return [i, tagEnd + 1];
      }
      i++;
      continue;
    }
    if (ch === "-") {
      dashes = Math.min(dashes + 1, 2);
      i++;
      continue;
    }
    if (ch === ">" && dashes >= 2) {
      state = 0;
      dashes = 0;
      i++;
      continue;
    }
    dashes = 0;
    if (state === 1) {
      SCRIPT_CLOSE_OPEN_RE.lastIndex = i;
      if (SCRIPT_CLOSE_OPEN_RE.exec(html)) {
        const tagEnd = findHtmlTagEnd(html, i + 8);
        if (tagEnd === -1) return null;
        return [i, tagEnd + 1];
      }
      SCRIPT_OPEN_IN_ESCAPED_RE.lastIndex = i;
      if (SCRIPT_OPEN_IN_ESCAPED_RE.exec(html)) {
        state = 2;
        i += 8;
        continue;
      }
    } else {
      SCRIPT_CLOSE_OPEN_RE.lastIndex = i;
      if (SCRIPT_CLOSE_OPEN_RE.exec(html)) {
        state = 1;
        i += 9;
        continue;
      }
    }
    i++;
  }
  return null;
}

function findHtmlCommentEnd(html: string, start: number): number {
  // 按 HTML5 注释规则定位结束位置（支持 <!-->、<!--->、-->、--!>），未闭合返回 -1。
  const n = html.length;
  let i = start + 4;
  if (i < n && html[i] === ">") return i + 1;
  if (i + 1 < n && html[i] === "-" && html[i + 1] === ">") return i + 2;
  let dashes = 0;
  let bang = false;
  while (i < n) {
    const ch = html[i];
    if (bang) {
      if (ch === ">") return i + 1;
      if (ch === "-") {
        dashes = 1;
        bang = false;
      } else {
        dashes = 0;
        bang = false;
      }
    } else if (ch === "-") {
      dashes = Math.min(dashes + 1, 2);
    } else if (ch === ">" && dashes >= 2) {
      return i + 1;
    } else if (ch === "!" && dashes >= 2) {
      bang = true;
    } else {
      dashes = 0;
    }
    i++;
  }
  return -1;
}

function scanHtmlScripts(html: string): { sanitizedHtml: string; scripts: string[]; styles: string[]; hasUnclosedCritical: boolean } {
  // 按 HTML5 命名空间、原始文本/RCDATA 与集成点语义顺序扫描：检查关键标签闭合，提取真实脚本体与样式文本，并输出清洗后的 HTML 供 DOM 检查复用。
  const parts: string[] = [];
  const scripts: string[] = [];
  const styles: string[] = [];
  let hasUnclosedCritical = false;
  const tracker = new HtmlContextTracker((element) => {
    if (element.textChunks === null) return;
    if (element.tag === "script") scripts.push(element.textChunks.join(""));
    else if (element.tag === "style") styles.push(element.textChunks.join(""));
  });
  let i = 0;
  while (i < html.length) {
    const lt = html.indexOf("<", i);
    if (lt === -1) {
      const text = html.slice(i);
      parts.push(text);
      tracker.addText(text);
      break;
    }
    if (lt > i) {
      const text = html.slice(i, lt);
      parts.push(text);
      tracker.addText(text);
    }
    i = lt;
    if (html.startsWith("<!--", i)) {
      const commentEnd = findHtmlCommentEnd(html, i);
      if (commentEnd === -1) {
        parts.push(html.slice(i));
        break;
      }
      parts.push(html.slice(i, commentEnd));
      i = commentEnd;
      continue;
    }
    if (tracker.isForeignNamespaceCurrent() && html.startsWith("<![CDATA[", i)) {
      const cdataEnd = html.indexOf("]]>", i + 9);
      if (cdataEnd === -1) {
        parts.push(html.slice(i));
        tracker.addText(html.slice(i + 9));
        break;
      }
      parts.push(html.slice(i, cdataEnd + 3));
      tracker.addText(html.slice(i + 9, cdataEnd));
      i = cdataEnd + 3;
      continue;
    }
    if (html[i + 1] === "!") {
      // 跳过 DOCTYPE 或 HTML5 bogus comment（如 <!<script>...>），直到最近的 '>'。
      const gt = html.indexOf(">", i + 2);
      if (gt === -1) {
        parts.push(html.slice(i));
        break;
      }
      parts.push(html.slice(i, gt + 1));
      i = gt + 1;
      continue;
    }
    HTML_CLOSE_TAG_RE.lastIndex = i;
    const closeMatch = HTML_CLOSE_TAG_RE.exec(html);
    if (closeMatch) {
      const tag = closeMatch[1].toLowerCase();
      const tagEnd = findHtmlTagEnd(html, i + closeMatch[0].length);
      if (tagEnd !== -1) {
        if ((tag === "script" || tag === "style") && tracker.isHtmlCurrent()) {
          hasUnclosedCritical = true;
        }
        tracker.endElement(tag);
        parts.push(html.slice(i, tagEnd + 1));
        i = tagEnd + 1;
        continue;
      }
    }
    HTML_OPEN_TAG_RE.lastIndex = i;
    const openMatch = HTML_OPEN_TAG_RE.exec(html);
    if (openMatch) {
      const tag = openMatch[0].slice(1).toLowerCase();
      const tagEnd = findHtmlTagEnd(html, i + openMatch[0].length);
      if (tagEnd === -1 && HTML_RAW_RCDATA_TAGS.has(tag) && tracker.isHtmlStart(tag, new Map())) {
        if (tag === "script" || tag === "style") hasUnclosedCritical = true;
        parts.push(html.slice(i));
        break;
      }
      if (tagEnd !== -1) {
        const { attrs, selfClosing } = parseHtmlTagSyntax(html, i + openMatch[0].length, tagEnd);
        if (tracker.isHtmlStart(tag, attrs)) {
          if (HTML_RAW_RCDATA_TAGS.has(tag)) {
            // HTML 命名空间下原始文本/RCDATA 标签忽略自闭合标记，清洗时归一化为普通开始标签。
            const openTagText = selfClosing
              ? html.slice(i, tagEnd - 1) + ">"
              : html.slice(i, tagEnd + 1);
            if (tag === "script") {
              const scriptEnd = findScriptEnd(html, tagEnd + 1);
              parts.push(openTagText);
              if (!scriptEnd) {
                hasUnclosedCritical = true;
                scripts.push(html.slice(tagEnd + 1));
                break;
              }
              scripts.push(html.slice(tagEnd + 1, scriptEnd[0]));
              parts.push("</script>");
              i = scriptEnd[1];
              continue;
            }
            if (tag === "plaintext") {
              parts.push(openTagText);
              break;
            }
            const closeRe = RAW_OR_RCDATA_CLOSE_OPEN_RE[tag];
            if (closeRe) {
              const isCritical = tag === "style";
              closeRe.lastIndex = tagEnd + 1;
              const closeMatchRaw = closeRe.exec(html);
              if (!closeMatchRaw) {
                if (isCritical) {
                  hasUnclosedCritical = true;
                  parts.push(openTagText);
                  parts.push(html.slice(tagEnd + 1));
                  styles.push(html.slice(tagEnd + 1));
                } else {
                  parts.push(openTagText);
                }
                break;
              }
              const closeTagEnd = findHtmlTagEnd(html, closeMatchRaw.index + closeMatchRaw[0].length);
              if (closeTagEnd === -1) {
                if (isCritical) {
                  hasUnclosedCritical = true;
                  parts.push(openTagText);
                  parts.push(html.slice(tagEnd + 1));
                  styles.push(html.slice(tagEnd + 1));
                } else {
                  parts.push(openTagText);
                }
                break;
              }
              if (isCritical) {
                const styleText = html.slice(tagEnd + 1, closeMatchRaw.index);
                styles.push(styleText);
                parts.push(openTagText);
                parts.push(styleText);
                parts.push("</style>");
              } else {
                parts.push(openTagText);
                parts.push(`</${tag}>`);
              }
              i = closeTagEnd + 1;
              continue;
            }
          }
          tracker.enterHtmlStart(tag, selfClosing);
          parts.push(html.slice(i, tagEnd + 1));
          i = tagEnd + 1;
          continue;
        }
        tracker.enterForeignStart(tag, attrs, selfClosing);
        parts.push(html.slice(i, tagEnd + 1));
        i = tagEnd + 1;
        continue;
      }
    }
    parts.push("<");
    i++;
  }
  if (tracker.hasOpenCriticalElement()) hasUnclosedCritical = true;
  tracker.finish();
  return { sanitizedHtml: parts.join(""), scripts, styles, hasUnclosedCritical };
}

function hasForbiddenResources(fragment: DocumentFragment): boolean {
  for (const element of fragment.querySelectorAll("*")) {
    const tag = element.localName.toLowerCase();
    if (element instanceof HTMLTemplateElement && hasForbiddenResources(element.content)) return true;
    if (hasForbiddenCssResource(element.getAttribute("style") ?? "")
      || (tag === "style" && hasForbiddenCssResource(element.textContent ?? ""))) return true;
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
  const { sanitizedHtml, scripts, styles, hasUnclosedCritical } = scanHtmlScripts(html);
  // template 的内容保持 inert，静态检查不会在宿主中执行脚本或加载图片。
  const template = document.createElement("template");
  template.innerHTML = sanitizedHtml;
  const hasForbiddenScript = scripts.some((script) => NETWORK_API_RE.test(stripJsNonExecutable(script)));
  const hasForbiddenStyle = styles.some((style) => hasForbiddenCssResource(style));
  if (hasForbiddenResources(template.content) || hasForbiddenScript || hasForbiddenStyle) {
    issues.push({ code: "external_resource", message: "Only HTTP/HTTPS links and HTTPS, data: or blob: images are allowed; external scripts, styles and network APIs are blocked." });
  }
  if (hasUnclosedCritical) {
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
