import { useCallback, useContext, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { CodeBlock } from "@/components/CodeBlock";
import { parseWebLink } from "@/components/WebLink";
import { useToast } from "@/components/ui/toast";
import { MarkdownCodeContext, useDiagramScope } from "@/components/markdown-diagrams/context";
import { DiffViewportContext } from "@/components/thread/activity/DiffViewportContext";
import { copyTextToClipboard } from "@/lib/clipboard";
import { InteractiveUiActionsContext, InteractiveUiMessageContext } from "./context";
import { buildInteractiveHtmlDocument, readInteractiveUiPalette } from "./host-template";
import { extractUiHtmlTitle, hashUiHtmlBlock, MAX_AUTO_REPAIR_ATTEMPTS, validateUiHtmlClient } from "./static-check";
import type { IframeToHostMessage } from "./types";

const EXHAUSTED_PREFIX = "nanobot:ui-html:repair-exhausted:v2:";
const STATE_PREFIX = "nanobot:ui-html:state:";
const HEIGHT_PREFIX = "nanobot:ui-html:height:";
const DEFAULT_HEIGHT = 80;
const MAX_CACHED_HEIGHT = 100_000;
const HEIGHT_CACHE_MAX = 200;
const MOUNT_ROOT_MARGIN = "200px";
const KEEP_ALIVE_ROOT_MARGIN = "1600px 0px";
const HEIGHT_PERSIST_DELAY_MS = 200;
const HIBERNATE_FLUSH_TIMEOUT_MS = 500;

function findScrollRoot(element: HTMLElement, viewportScroller?: HTMLElement | null): Element | null {
  if (viewportScroller && viewportScroller.contains(element)) return viewportScroller;
  const known = element.closest(".thread-message-viewport, [data-file-preview-scroll]");
  if (known) return known;
  for (let node = element.parentElement; node && node !== document.body && node !== document.documentElement; node = node.parentElement) {
    const overflowY = getComputedStyle(node).overflowY;
    if (overflowY === "auto" || overflowY === "scroll" || overflowY === "overlay") return node;
  }
  return null;
}

const heightCache = new Map<string, number>();

/** 仅供测试重置模块级高度内存缓存。 */
export function clearInteractiveHtmlHeightCache() {
  heightCache.clear();
}

function readStorage(key: string): unknown {
  try { return JSON.parse(localStorage.getItem(key) ?? "null"); } catch { return null; }
}

function writeStorage(key: string, value: unknown, prefix: string) {
  try {
    localStorage.setItem(key, JSON.stringify({ time: Date.now(), value }));
    const keys = Object.keys(localStorage).filter((item) => item.startsWith(prefix));
    keys.sort((a, b) => Number((readStorage(a) as { time?: number } | null)?.time ?? 0)
      - Number((readStorage(b) as { time?: number } | null)?.time ?? 0));
    for (const old of keys.slice(0, Math.max(0, keys.length - 100))) localStorage.removeItem(old);
  } catch { /* 浏览器存储不可用不影响当前预览。 */ }
}

function isValidCachedHeight(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value > 0 && value <= MAX_CACHED_HEIGHT;
}

function cacheHeight(key: string, value: number) {
  if (heightCache.has(key)) heightCache.delete(key);
  heightCache.set(key, value);
  if (heightCache.size > HEIGHT_CACHE_MAX) {
    const oldest = heightCache.keys().next().value;
    if (oldest !== undefined) heightCache.delete(oldest);
  }
}

function readCachedHeight(key: string): number {
  const cached = heightCache.get(key);
  if (isValidCachedHeight(cached)) return cached;
  const stored = readStorage(key) as { value?: unknown } | null;
  if (isValidCachedHeight(stored?.value)) {
    cacheHeight(key, stored.value);
    return stored.value;
  }
  return DEFAULT_HEIGHT;
}

function writeCachedHeight(key: string, value: number, persist: boolean) {
  if (typeof value !== "number" || !Number.isFinite(value) || value <= 0) return;
  const measured = Math.ceil(value);
  if (!isValidCachedHeight(measured)) return;
  cacheHeight(key, measured);
  if (persist) writeStorage(key, measured, HEIGHT_PREFIX);
}

export default function InteractiveHtmlBlock({ source, blockIndex }: { source: string; blockIndex: number }) {
  const { t } = useTranslation();
  const toast = useToast();
  const actions = useContext(InteractiveUiActionsContext);
  const meta = useContext(InteractiveUiMessageContext);
  const codeContext = useContext(MarkdownCodeContext);
  const viewport = useContext(DiffViewportContext);
  const scope = useDiagramScope();
  const container = useRef<HTMLDivElement>(null);
  const iframe = useRef<HTMLIFrameElement>(null);
  const hibernateControllerRef = useRef<{ request: () => void; cancel: () => void } | null>(null);
  const attempts = useRef(0);
  const previous = useRef<Array<{ error: string }>>([]);
  const busy = useRef(false);
  const stopped = useRef(false);
  const alive = useRef(true);
  const lifetime = useRef(0);
  const lastSubmit = useRef(-Infinity);
  const current = useRef({ actions, meta, codeContext, source });
  current.current = { actions, meta, codeContext, source };
  const sourceKey = `${actions?.storageScope ?? "preview"}:${actions?.chatId ?? "preview"}:${meta?.messageId ?? "document"}:${blockIndex}`;
  const stateKey = STATE_PREFIX + sourceKey;
  const heightKey = HEIGHT_PREFIX + sourceKey + ":" + hashUiHtmlBlock(source);
  const exhaustedKey = useCallback((html: string) => EXHAUSTED_PREFIX + sourceKey + ":" + hashUiHtmlBlock(html), [sourceKey]);
  const [visible, setVisible] = useState(false);
  const [hibernated, setHibernated] = useState(false);
  const [state, setState] = useState<"idle" | "mounting" | "ready" | "repairing" | "failed">("idle");
  const [error, setError] = useState("");
  const [manual, setManual] = useState(false);
  const [height, setHeight] = useState(() => readCachedHeight(heightKey));
  const [documentInput, setDocumentInput] = useState<{ html: string; id: string; proof: string; heightKey: string } | null>(null);
  const [mountVersion, setMountVersion] = useState(0);
  const stateRef = useRef(state);
  stateRef.current = state;
  const hibernatedRef = useRef(hibernated);
  hibernatedRef.current = hibernated;
  const inKeepAliveZone = useRef(true);
  const lastHeightKey = useRef(heightKey);
  const title = extractUiHtmlTitle(source) || t("interactiveUi.defaultTitle");
  const readonly = !actions || actions.readonly || meta?.readonly || codeContext.documentReadOnly || codeContext.streaming;
  const canRepair = !readonly && actions?.canRepair && Boolean(meta?.nodeId || (meta?.turnId && meta.completed)) && blockIndex >= 0;

  useEffect(() => {
    alive.current = true;
    attempts.current = 0; previous.current = []; stopped.current = false; busy.current = false;
    return () => { alive.current = false; lifetime.current++; };
  }, [sourceKey, scope]);

  const repair = useCallback(async (reason: string, mode: "auto" | "manual") => {
    const { actions: host, meta: message, source: html, codeContext: code } = current.current;
    if (busy.current || !host?.canRepair || !message || host.readonly || message.readonly
      || code.documentReadOnly || code.streaming || !(message.nodeId || (message.turnId && message.completed)) || blockIndex < 0) return;
    if (mode === "auto" && (stopped.current || attempts.current >= MAX_AUTO_REPAIR_ATTEMPTS || readStorage(exhaustedKey(html)))) {
      stopped.current = true;
      setState("failed");
      return;
    }
    busy.current = true;
    const epoch = lifetime.current;
    setManual(mode === "manual");
    setState("repairing");
    setDocumentInput(null);
    try {
      const result = await host.repairCard({
        chat_id: host.chatId, node_id: message.nodeId, turn_id: message.turnId, block_index: blockIndex,
        messageId: message.messageId,
        source_hash: hashUiHtmlBlock(html), error_summary: reason.slice(0, 2000) || "Card failed to render.",
        prior_attempts: previous.current.slice(-3), mode,
        attempt: mode === "manual" ? 1 : attempts.current + 1,
      });
      if (!alive.current || lifetime.current !== epoch) return;
      if (mode === "auto") attempts.current += result.attempts_used;
      previous.current.push({ error: reason.slice(0, 500) });
      if (mode === "manual") stopped.current = true;
      if (result.html !== null && result.content !== null) {
        // 父消息原位更新可能已触发渲染；预算仍属于这一个卡片实例。
        setError("");
        setState("idle");
        setMountVersion((version) => version + 1);
      } else {
        stopped.current = true;
        writeStorage(exhaustedKey(current.current.source), true, EXHAUSTED_PREFIX);
        setError(result.failure_reason || result.static_issues.map((issue) => issue.message).join("; ") || reason);
        setState("failed");
      }
    } catch {
      if (!alive.current || lifetime.current !== epoch) return;
      stopped.current = true;
      writeStorage(exhaustedKey(current.current.source), true, EXHAUSTED_PREFIX);
      setError(t("interactiveUi.errors.render"));
      setState("failed");
    } finally {
      if (lifetime.current === epoch) busy.current = false;
    }
  }, [blockIndex, exhaustedKey, t]);

  const fail = useCallback((reason: string) => {
    hibernateControllerRef.current?.cancel();
    setHibernated(false);
    setDocumentInput(null);
    setHeight(DEFAULT_HEIGHT);
    setError(reason);
    setState("failed");
    const { actions: host, meta: message, codeContext: code, source: html } = current.current;
    if (!host?.canRepair || !message || host.readonly || message.readonly || code.documentReadOnly || code.streaming
      || !(message.nodeId || (message.turnId && message.completed))) return;
    if (stopped.current || attempts.current >= MAX_AUTO_REPAIR_ATTEMPTS || readStorage(exhaustedKey(html))) {
      stopped.current = true;
      writeStorage(exhaustedKey(html), true, EXHAUSTED_PREFIX);
      return;
    }
    void repair(reason, "auto");
  }, [exhaustedKey, repair]);

  useEffect(() => {
    if (canRepair && state === "failed" && !busy.current && !stopped.current) void repair(error, "auto");
  }, [canRepair, state, error, repair]);

  useEffect(() => {
    const element = container.current;
    if (!element) return;
    if (hibernatedRef.current) {
      setHibernated(false);
      setVisible(false);
      setState("idle");
    }
    inKeepAliveZone.current = true;
    const scrollRoot = findScrollRoot(element, viewport?.scroller.current);
    const mountObserver = new IntersectionObserver((entries) => {
      const entry = entries[entries.length - 1];
      if (!entry?.isIntersecting) return;
      inKeepAliveZone.current = true;
      hibernateControllerRef.current?.cancel();
      setVisible(true);
      setHibernated(false);
    }, { root: scrollRoot, rootMargin: MOUNT_ROOT_MARGIN });
    const keepAliveObserver = new IntersectionObserver((entries) => {
      const entry = entries[entries.length - 1];
      if (!entry) return;
      inKeepAliveZone.current = entry.isIntersecting;
      if (entry.isIntersecting) {
        hibernateControllerRef.current?.cancel();
      } else if (stateRef.current === "ready") {
        hibernateControllerRef.current?.request();
      }
    }, { root: scrollRoot, rootMargin: KEEP_ALIVE_ROOT_MARGIN });
    mountObserver.observe(element);
    keepAliveObserver.observe(element);
    return () => {
      mountObserver.disconnect();
      keepAliveObserver.disconnect();
    };
  }, [source, sourceKey, scope, viewport]);

  useEffect(() => {
    if (hibernated) {
      setDocumentInput(null);
      return;
    }
    setDocumentInput(null);
    const cachedHeight = readCachedHeight(heightKey);
    if (lastHeightKey.current !== heightKey) {
      lastHeightKey.current = heightKey;
      setHeight(cachedHeight);
    } else if (cachedHeight !== DEFAULT_HEIGHT) {
      setHeight((prev) => (prev === DEFAULT_HEIGHT ? cachedHeight : prev));
    }
    if (!visible) return;
    if (mountVersion === 0 && readStorage(exhaustedKey(source))) {
      stopped.current = true;
      setState("failed");
      setError(t("interactiveUi.errors.repairFailed", { max: MAX_AUTO_REPAIR_ATTEMPTS }));
      return;
    }
    const issues = validateUiHtmlClient(source);
    if (issues.length) {
      fail(issues.map((issue) => issue.message).join("; "));
      return;
    }
    const element = container.current;
    if (!element) return;
    const id = crypto.randomUUID(), proof = crypto.randomUUID();
    const saved = readStorage(stateKey) as { value?: unknown } | null;
    const html = buildInteractiveHtmlDocument({
      html: source, instanceId: id, submitProof: proof,
      imageLoadFailed: t("interactiveUi.imageLoadFailed"),
      ...readInteractiveUiPalette(element), initialState: saved?.value ?? null,
    });
    setState("mounting");
    setDocumentInput({ html, id, proof, heightKey });
  }, [source, visible, hibernated, stateKey, heightKey, fail, mountVersion, exhaustedKey, t, scope]);

  useEffect(() => {
    if (!documentInput) return;
    let settled = false;
    let ready = false;
    let failed = false;
    let lastMeasuredHeight = 0;
    let stableTimer: ReturnType<typeof setTimeout> | undefined;
    let persistHeightTimer: ReturnType<typeof setTimeout> | undefined;
    let pendingFlushId: string | null = null;
    let flushTimer: ReturnType<typeof setTimeout> | undefined;
    const activeHeightKey = documentInput.heightKey;
    const cancelPendingHibernate = () => {
      pendingFlushId = null;
      clearTimeout(flushTimer);
      flushTimer = undefined;
    };
    const finishHibernate = () => {
      cancelPendingHibernate();
      if (!failed && ready && !inKeepAliveZone.current && stateRef.current === "ready") {
        setHibernated(true);
      }
    };
    const requestHibernate = () => {
      if (failed || !ready || inKeepAliveZone.current || stateRef.current !== "ready" || hibernatedRef.current) return;
      if (pendingFlushId !== null) return;
      const targetWindow = iframe.current?.contentWindow;
      if (!targetWindow) {
        setHibernated(true);
        return;
      }
      const flushId = crypto.randomUUID();
      pendingFlushId = flushId;
      try {
        targetWindow.postMessage({
          channel: "nanobot-ui-html",
          instanceId: documentInput.id,
          type: "host:flushState",
          flushId,
        }, "*");
      } catch {
        finishHibernate();
        return;
      }
      flushTimer = setTimeout(finishHibernate, HIBERNATE_FLUSH_TIMEOUT_MS);
    };
    hibernateControllerRef.current = {
      request: requestHibernate,
      cancel: cancelPendingHibernate,
    };
    const persistHeight = (value: number) => {
      clearTimeout(persistHeightTimer);
      persistHeightTimer = undefined;
      writeCachedHeight(activeHeightKey, value, true);
    };
    const timeout = setTimeout(() => { if (!settled) fail("Card initialization timed out."); }, 3000);
    const onMessage = (event: MessageEvent) => {
      const data = event.data as Partial<IframeToHostMessage> | null;
      if (failed || event.source !== iframe.current?.contentWindow || !data || data.channel !== "nanobot-ui-html"
        || data.instanceId !== documentInput.id) return;
      if (data.type === "ui:error") {
        failed = true;
        settled = true;
        cancelPendingHibernate();
        clearTimeout(stableTimer);
        clearTimeout(persistHeightTimer);
        persistHeightTimer = undefined;
        fail([data.kind, data.message, data.line ? `line ${data.line}:${data.column ?? 0}` : ""].filter(Boolean).join(": "));
      } else if (data.type === "ui:resize" || data.type === "ui:ready") {
        if (typeof data.height === "number" && Number.isFinite(data.height)) {
          const nextHeight = Math.max(data.height, 0);
          if (data.type === "ui:ready" || settled) {
            setHeight(nextHeight);
          } else {
            // 新 iframe 尚未就绪前保持不塌陷，待 ui:ready 后再平滑接管。
            setHeight((prev) => Math.max(prev, nextHeight));
          }
          if (nextHeight > 0) {
            lastMeasuredHeight = nextHeight;
            if (data.type === "ui:ready" || settled) {
              writeCachedHeight(activeHeightKey, nextHeight, false);
            }
            if (data.type === "ui:resize" && ready) {
              clearTimeout(persistHeightTimer);
              persistHeightTimer = setTimeout(() => {
                persistHeight(nextHeight);
              }, HEIGHT_PERSIST_DELAY_MS);
            }
          }
        }
        if (data.type === "ui:ready") {
          settled = true;
          clearTimeout(stableTimer);
          stableTimer = setTimeout(() => {
            ready = true;
            stateRef.current = "ready";
            setState("ready");
            setError("");
            if (lastMeasuredHeight > 0) persistHeight(lastMeasuredHeight);
            try { localStorage.removeItem(exhaustedKey(current.current.source)); } catch { /* 可选缓存。 */ }
            if (!inKeepAliveZone.current) requestHibernate();
          }, 250);
        }
      } else if (data.type === "ui:saveState") {
        try {
          if (new TextEncoder().encode(JSON.stringify(data.state)).length <= 32768) writeStorage(stateKey, data.state, STATE_PREFIX);
        } catch { /* 非 JSON 状态不保存。 */ }
      } else if (data.type === "ui:stateFlushed") {
        if (pendingFlushId !== null && data.flushId === pendingFlushId) finishHibernate();
      } else if (data.type === "ui:copy") {
        if (typeof data.text === "string" && data.text.length <= 32000) void copyTextToClipboard(data.text).then((ok) =>
          toast?.({ message: t(ok ? "message.copiedReply" : "fileActions.failed"), tone: ok ? "success" : "error" }));
      } else if (data.type === "ui:openExternal") {
        if (data.proof !== documentInput.proof || typeof data.url !== "string" || !navigator.userActivation.isActive) return;
        const url = parseWebLink(data.url);
        if (url) window.open(url.href, "_blank", "noopener,noreferrer");
      } else if (data.type === "ui:fill" || data.type === "ui:submit") {
        const { actions: host, meta: message, codeContext: code } = current.current;
        if (!host || host.readonly || message?.readonly || code.documentReadOnly || code.streaming
          || typeof data.text !== "string" || !data.text.trim() || data.text.length > 4000) return;
        if (data.type === "ui:fill") host.fillComposer(sourceKey, data.text);
        else if (data.type === "ui:submit" && data.proof === documentInput.proof && Date.now() - lastSubmit.current >= 1500) {
          lastSubmit.current = Date.now();
          host.submitFromCard(sourceKey, data.text);
        }
      }
    };
    const appearance = new MutationObserver(() => {
      if (!container.current) return;
      iframe.current?.contentWindow?.postMessage({
        channel: "nanobot-ui-html", instanceId: documentInput.id, type: "host:theme",
        ...readInteractiveUiPalette(container.current),
      }, "*");
    });
    appearance.observe(document.documentElement, { attributes: true, attributeFilter: ["class", "style"] });
    window.addEventListener("message", onMessage);
    return () => {
      cancelPendingHibernate();
      if (hibernateControllerRef.current?.cancel === cancelPendingHibernate) {
        hibernateControllerRef.current = null;
      }
      clearTimeout(timeout); clearTimeout(stableTimer);
      if (persistHeightTimer !== undefined) {
        clearTimeout(persistHeightTimer);
        if (ready && !failed && lastMeasuredHeight > 0) {
          writeCachedHeight(activeHeightKey, lastMeasuredHeight, true);
        }
      }
      appearance.disconnect(); window.removeEventListener("message", onMessage);
    };
  }, [documentInput, exhaustedKey, fail, sourceKey, stateKey, t, toast]);

  const awaitingAutoRepair = state === "failed" && !stopped.current
    && attempts.current < MAX_AUTO_REPAIR_ATTEMPTS
    && Boolean(actions?.canRepair && !actions.readonly && !meta?.readonly && !codeContext.documentReadOnly && blockIndex >= 0)
    && (codeContext.streaming || canRepair);
  const frame = documentInput && <iframe ref={iframe} title={title} sandbox="allow-scripts" srcDoc={documentInput.html}
    className="block w-full border-0" style={{ height }} />;
  const status = state === "repairing"
    ? t(manual ? "interactiveUi.repairingManually" : "interactiveUi.repairing", { attempt: Math.min(attempts.current + 1, 3), max: 3 })
    : awaitingAutoRepair
      ? t("interactiveUi.generating")
      : error || t("interactiveUi.generating");
  return <div ref={container} className="not-prose my-3" data-interactive-ui-state={state}>
    <span data-nb-mono-font className="hidden font-mono" aria-hidden />
    {frame}
    {!documentInput && (hibernated
      ? <div aria-hidden style={{ height }} />
      : <div className="px-3 py-2 text-xs text-muted-foreground" role="status" aria-busy={state === "repairing" || awaitingAutoRepair}>
        {status}
        {state === "failed" && !awaitingAutoRepair && <details className="mt-1"><summary>{t("interactiveUi.source")}</summary><CodeBlock code={source} language="html" highlight={codeContext.highlight} /></details>}
        {state === "failed" && !awaitingAutoRepair && canRepair && <button type="button" className="mt-2 block text-foreground" onClick={() => void repair(error, "manual")}>{t("interactiveUi.retryRepair")}</button>}
      </div>)}
  </div>;
}
