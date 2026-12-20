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
const CRITICAL_CLOSE_OPEN_RE = /<\/(?:script|style)(?=[ \t\n\f\r/>])/iy;
const SCRIPT_CLOSE_OPEN_RE = /<\/script(?=[ \t\n\f\r/>])/iy;
const SCRIPT_OPEN_IN_ESCAPED_RE = /<script(?=[ \t\n\f\r/>])/iy;
const HTML_OPEN_TAG_RE = /<[a-zA-Z][^ \t\n\f\r/>]*(?=[ \t\n\f\r/>])/y;
const RAW_OR_RCDATA_CLOSE_RE: Record<string, RegExp> = {
  style: /<\/style[ \t\n\f\r]*>/gi,
  textarea: /<\/textarea[ \t\n\f\r]*>/gi,
  title: /<\/title[ \t\n\f\r]*>/gi,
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
  arrowScopes: Array<[boolean, boolean, number]>;
  methodAsync: boolean;
  methodGen: boolean;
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
    arrowScopes: [],
    methodAsync: false,
    methodGen: false,
    ternaryDepth: 0,
    pendingClasses: [],
    ...partial,
  };
}

function isAsiBreak(source: string, i: number, ch: string, next: string | undefined): boolean {
  // 上一行以值结束时，判断下一行首 token 是否必然触发 ASI（不能延续前一条表达式）。
  if ((ch === "+" && next === "+") || (ch === "-" && next === "-")) return true;
  if (".([`?:+-*/%=<>&|^,;])}".includes(ch)) return false;
  if (isJsIdentStart(ch)) {
    let end = i + 1;
    const n = source.length;
    while (end < n && isJsIdentPart(source[end])) end++;
    const word = source.slice(i, end);
    return word !== "in" && word !== "instanceof";
  }
  return true;
}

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

function isJsLineTerminator(ch: string): boolean {
  return ch === "\n" || ch === "\r" || ch === "\u2028" || ch === "\u2029";
}

function isJsSpace(ch: string): boolean {
  return isHtmlSpace(ch) || ch === "\v" || ch === "\u00a0" || ch === "\ufeff" || ch === "\u2028" || ch === "\u2029";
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
    if (seenNewline && !canStartRegex) {
      const asiBreak = isAsiBreak(source, i, ch, next);
      if (asiBreak && top.arrowScopes.length > 0) top.arrowScopes.length = 0;
      if (
        top.isClassBody
        && top.pendingClasses.length === 0
        && pendingFnRole === null
        && nextBrace === null
        && (asiBreak || (!top.inClassFieldInit && ch === "*"))
      ) {
        prevToken = "member_start";
        top.inClassFieldInit = false;
        top.methodAsync = false;
        top.methodGen = false;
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
      seenNewline = false;
      pendingFnRole = null;
      nextBrace = null;
      arrowAsync = false;
      i++;
      continue;
    }
    if (ch === "#" && i + 1 < n && isJsIdentStart(source[i + 1])) {
      const start = i;
      i += 2;
      while (i < n && isJsIdentPart(source[i])) i++;
      out.push(source.slice(start, i));
      const sameLineAsync = prevToken === "async" && !seenNewline;
      seenNewline = false;
      const inMemberContainer = top.kind === "brace" && !top.isStmtScope;
      const inMemberName = inMemberContainer && (
        prevToken === "member_start"
        || prevToken === "static"
        || prevToken === "gen_star"
        || prevToken === "accessor"
        || (sameLineAsync && top.methodAsync)
      );
      if (inMemberContainer && !inMemberName) {
        top.methodAsync = false;
        top.methodGen = false;
      }
      canStartRegex = false;
      stmtStart = false;
      afterDot = false;
      prevToken = "ident";
      pendingFnRole = null;
      nextBrace = null;
      arrowAsync = false;
      continue;
    }
    if (isJsIdentStart(ch)) {
      const start = i;
      i++;
      while (i < n && isJsIdentPart(source[i])) i++;
      const word = source.slice(start, i);
      out.push(word);
      const sameLineAsync = prevToken === "async" && !seenNewline;
      seenNewline = false;
      if (afterDot) {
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
        canStartRegex = false;
        stmtStart = false;
        prevToken = "ident";
        nextBrace = null;
        arrowAsync = false;
        continue;
      }
      const inMemberContainer = top.kind === "brace" && !top.isStmtScope;
      const inMemberName = inMemberContainer && (
        prevToken === "member_start"
        || prevToken === "static"
        || prevToken === "gen_star"
        || prevToken === "accessor"
        || (sameLineAsync && top.methodAsync)
      );
      if (inMemberName) {
        if (word === "async" && (prevToken === "member_start" || prevToken === "static")) {
          asyncStmtStart = stmtStart;
          top.methodAsync = true;
          canStartRegex = false;
          stmtStart = false;
          prevToken = "async";
          nextBrace = null;
          arrowAsync = false;
          continue;
        }
        if (word === "static" && top.isClassBody && prevToken === "member_start") {
          canStartRegex = false;
          stmtStart = false;
          prevToken = "static";
          nextBrace = null;
          arrowAsync = false;
          continue;
        }
        if ((word === "get" || word === "set") && (prevToken === "member_start" || prevToken === "static")) {
          canStartRegex = false;
          stmtStart = false;
          prevToken = "accessor";
          nextBrace = null;
          arrowAsync = false;
          continue;
        }
        // 对象/类成员名允许任意 IdentifierName（含 if/catch/switch/function 等保留字）。
        canStartRegex = false;
        stmtStart = false;
        prevToken = "ident";
        nextBrace = null;
        arrowAsync = false;
        continue;
      }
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
        prevToken = curGen ? "" : "ident";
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
      if (pendingFnRole !== null) {
        parenRole = pendingFnRole;
        fnAsync = pendingFnAsync;
        fnGen = pendingFnGen;
      } else if (prevToken === "if" || prevToken === "while" || prevToken === "with") {
        parenRole = "stmt";
      } else if (prevToken === "for") {
        parenRole = "for";
      } else if (prevToken === "switch" || prevToken === "catch") {
        parenRole = "block_stmt";
      } else {
        parenRole = "expr";
        if (prevToken === "async") {
          // 名为 async() 的普通方法不是异步方法；仅允许作为 async () => 箭头参数。
          maybeAsyncArrow = !seenNewline;
          top.methodAsync = false;
        } else if (top.kind === "brace" && !top.isStmtScope) {
          fnAsync = top.methodAsync;
          fnGen = top.methodGen;
        }
        top.methodAsync = false;
        top.methodGen = false;
      }
      stack.push(makeJsFrame({
        kind: "paren",
        parenRole,
        forOfOk: parenRole === "for",
        fnAsync,
        fnGen,
        maybeAsyncArrow,
        isAsync: curAsync,
        isGen: curGen,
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
          // 仅对象/类体成员方法 m() { ... } 生成独立方法体；避免抢占 class extends foo() {} 的类体。
          if (parent.kind === "brace" && !parent.isStmtScope && parent.pendingClasses.length === 0) {
            nextBrace = [false, true, closed.fnAsync, closed.fnGen];
          } else {
            nextBrace = null;
          }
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
      if (top.kind === "brace" && !top.isStmtScope && prevToken === "async" && seenNewline) {
        top.methodAsync = false;
      }
      stack.push(makeJsFrame({
        kind: "bracket",
        isAsync: curAsync,
        isGen: curGen,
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
      if (stack.length > 1 && stack[stack.length - 1].kind === "bracket") stack.pop();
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
    if (ch === ".") {
      out.push(".");
      i++;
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

function scanHtmlScripts(html: string): { scripts: string[]; hasUnclosedCritical: boolean } {
  // 按 HTML5 原始文本/RCDATA 语义顺序扫描：检查关键标签闭合，并提取真实脚本体供网络 API 校验复用。
  const scripts: string[] = [];
  let hasUnclosedCritical = false;
  let i = 0;
  while (i < html.length) {
    const lt = html.indexOf("<", i);
    if (lt === -1) break;
    i = lt;
    if (html.startsWith("<!--", i)) {
      const commentEnd = findHtmlCommentEnd(html, i);
      if (commentEnd === -1) break;
      i = commentEnd;
      continue;
    }
    if (html[i + 1] === "!") {
      // 跳过 DOCTYPE 或 HTML5 bogus comment（如 <!<script>...>），直到最近的 '>'。
      const gt = html.indexOf(">", i + 2);
      if (gt === -1) break;
      i = gt + 1;
      continue;
    }
    RAW_OR_RCDATA_OPEN_RE.lastIndex = i;
    const openMatch = RAW_OR_RCDATA_OPEN_RE.exec(html);
    if (openMatch) {
      const tag = openMatch[1].toLowerCase();
      if (tag === "script") {
        const tagEnd = findHtmlTagEnd(html, i + openMatch[0].length);
        if (tagEnd === -1) {
          hasUnclosedCritical = true;
          break;
        }
        const scriptEnd = findScriptEnd(html, tagEnd + 1);
        if (!scriptEnd) {
          hasUnclosedCritical = true;
          scripts.push(html.slice(tagEnd + 1));
          break;
        }
        scripts.push(html.slice(tagEnd + 1, scriptEnd[0]));
        i = scriptEnd[1];
        continue;
      }
      const closeRe = RAW_OR_RCDATA_CLOSE_RE[tag];
      if (closeRe) {
        const isCritical = tag === "style";
        const tagEnd = findHtmlTagEnd(html, i + openMatch[0].length);
        if (tagEnd === -1) {
          if (isCritical) hasUnclosedCritical = true;
          break;
        }
        closeRe.lastIndex = tagEnd + 1;
        const closeMatch = closeRe.exec(html);
        if (!closeMatch) {
          if (isCritical) hasUnclosedCritical = true;
          break;
        }
        i = closeMatch.index + closeMatch[0].length;
        continue;
      }
    }
    CRITICAL_CLOSE_OPEN_RE.lastIndex = i;
    const closeOpen = CRITICAL_CLOSE_OPEN_RE.exec(html);
    if (closeOpen) {
      const tagEnd = findHtmlTagEnd(html, i + closeOpen[0].length);
      if (tagEnd !== -1) {
        hasUnclosedCritical = true;
        i = tagEnd + 1;
        continue;
      }
    }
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
  return { scripts, hasUnclosedCritical };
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
  const { scripts, hasUnclosedCritical } = scanHtmlScripts(html);
  // template 的内容保持 inert，静态检查不会在宿主中执行脚本或加载图片。
  const template = document.createElement("template");
  template.innerHTML = html;
  const hasForbiddenScript = scripts.some((script) => NETWORK_API_RE.test(stripJsNonExecutable(script)));
  if (hasForbiddenResources(template.content) || hasForbiddenScript) {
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
