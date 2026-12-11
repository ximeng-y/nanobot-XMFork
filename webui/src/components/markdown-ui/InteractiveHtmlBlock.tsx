import { useCallback, useContext, useEffect, useRef, useState } from "react";
import { Copy, Maximize2 } from "lucide-react";
import { useTranslation } from "react-i18next";
import { CodeBlock } from "@/components/CodeBlock";
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog";
import { HoverHint } from "@/components/ui/hover-hint";
import { useToast } from "@/components/ui/toast";
import { MarkdownCodeContext, useDiagramScope } from "@/components/markdown-diagrams/context";
import { copyTextToClipboard } from "@/lib/clipboard";
import { InteractiveUiActionsContext, InteractiveUiMessageContext } from "./context";
import { buildInteractiveHtmlDocument, readInteractiveUiPalette } from "./host-template";
import { extractUiHtmlTitle, hashUiHtmlBlock, MAX_AUTO_REPAIR_ATTEMPTS, validateUiHtmlClient } from "./static-check";
import type { IframeToHostMessage } from "./types";

const EXHAUSTED_PREFIX = "nanobot:ui-html:repair-exhausted:";
const STATE_PREFIX = "nanobot:ui-html:state:";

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

export default function InteractiveHtmlBlock({ source, blockIndex }: { source: string; blockIndex: number }) {
  const { t } = useTranslation();
  const toast = useToast();
  const actions = useContext(InteractiveUiActionsContext);
  const meta = useContext(InteractiveUiMessageContext);
  const codeContext = useContext(MarkdownCodeContext);
  const scope = useDiagramScope();
  const container = useRef<HTMLDivElement>(null);
  const iframe = useRef<HTMLIFrameElement>(null);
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
  const exhaustedKey = useCallback((html: string) => EXHAUSTED_PREFIX + sourceKey + ":" + hashUiHtmlBlock(html), [sourceKey]);
  const [visible, setVisible] = useState(false);
  const [state, setState] = useState<"idle" | "mounting" | "ready" | "repairing" | "failed">("idle");
  const [error, setError] = useState("");
  const [manual, setManual] = useState(false);
  const [view, setView] = useState<"preview" | "source">("preview");
  const [open, setOpen] = useState(false);
  const [height, setHeight] = useState(80);
  const [documentInput, setDocumentInput] = useState<{ html: string; id: string; proof: string } | null>(null);
  const [mountVersion, setMountVersion] = useState(0);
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
    setDocumentInput(null);
    setHeight(80);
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
    if (!container.current) return;
    const observer = new IntersectionObserver(([entry]) => {
      if (entry.isIntersecting) setVisible(true);
    }, { rootMargin: "200px" });
    observer.observe(container.current);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    setDocumentInput(null);
    setHeight(80);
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
      ...readInteractiveUiPalette(element), initialState: saved?.value ?? null,
    });
    setState("mounting");
    setDocumentInput({ html, id, proof });
  }, [source, visible, stateKey, fail, open, mountVersion, exhaustedKey, t, scope]);

  useEffect(() => {
    if (!documentInput) return;
    let settled = false;
    let failed = false;
    let stableTimer: ReturnType<typeof setTimeout> | undefined;
    const timeout = setTimeout(() => { if (!settled) fail("Card initialization timed out."); }, 3000);
    const onMessage = (event: MessageEvent) => {
      const data = event.data as Partial<IframeToHostMessage> | null;
      if (failed || event.source !== iframe.current?.contentWindow || !data || data.channel !== "nanobot-ui-html"
        || data.instanceId !== documentInput.id) return;
      if (data.type === "ui:error") {
        failed = true;
        settled = true;
        clearTimeout(stableTimer);
        fail([data.kind, data.message, data.line ? `line ${data.line}:${data.column ?? 0}` : ""].filter(Boolean).join(": "));
      } else if (data.type === "ui:resize" || data.type === "ui:ready") {
        if (typeof data.height === "number" && Number.isFinite(data.height)) {
          setHeight(Math.min(Math.max(data.height, 64), Math.round(window.innerHeight * 0.75)));
        }
        if (data.type === "ui:ready") {
          settled = true;
          clearTimeout(stableTimer);
          stableTimer = setTimeout(() => {
            setState("ready"); setError("");
            try { localStorage.removeItem(exhaustedKey(current.current.source)); } catch { /* 可选缓存。 */ }
          }, 250);
        }
      } else if (data.type === "ui:saveState") {
        try {
          if (new TextEncoder().encode(JSON.stringify(data.state)).length <= 32768) writeStorage(stateKey, data.state, STATE_PREFIX);
        } catch { /* 非 JSON 状态不保存。 */ }
      } else if (data.type === "ui:copy") {
        if (typeof data.text === "string" && data.text.length <= 32000) void copyTextToClipboard(data.text).then((ok) =>
          toast?.({ message: t(ok ? "message.copiedReply" : "fileActions.failed"), tone: ok ? "success" : "error" }));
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
      clearTimeout(timeout); clearTimeout(stableTimer);
      appearance.disconnect(); window.removeEventListener("message", onMessage);
    };
  }, [documentInput, exhaustedKey, fail, sourceKey, stateKey, t, toast]);

  const frame = documentInput && <iframe ref={iframe} title={title} sandbox="allow-scripts" srcDoc={documentInput.html}
    className="block w-full border-0" style={{ height, minHeight: 64 }} />;
  const status = state === "repairing"
    ? t(manual ? "interactiveUi.repairingManually" : "interactiveUi.repairing", { attempt: Math.min(attempts.current + 1, 3), max: 3 })
    : error || t("interactiveUi.generating");
  return <div ref={container} className="not-prose my-3 overflow-hidden rounded-lg border border-border" data-interactive-ui-state={state}>
    <span data-nb-mono-font className="hidden font-mono" aria-hidden />
    <div className="flex items-center gap-2 bg-muted/40 px-3 py-2 text-xs">
      <span className="mr-auto truncate font-medium">{title}</span>
      <button type="button" onClick={() => setView(view === "source" ? "preview" : "source")}>{t(view === "source" ? "interactiveUi.preview" : "interactiveUi.source")}</button>
      <HoverHint content={t("interactiveUi.copy")}><button type="button" aria-label={t("interactiveUi.copy")} onClick={() => void copyTextToClipboard(source)}><Copy className="h-3.5 w-3.5" /></button></HoverHint>
      <HoverHint content={t("interactiveUi.enlarge")}><button type="button" disabled={!documentInput} aria-label={t("interactiveUi.enlarge")} onClick={() => setOpen(true)}><Maximize2 className="h-3.5 w-3.5" /></button></HoverHint>
    </div>
    {view === "source" && <CodeBlock code={source} language="html" highlight={codeContext.highlight} />}
    <div hidden={view === "source"}>
        {!open && frame}
        {!documentInput && <div className="px-3 py-2 text-xs text-muted-foreground" role="status" aria-busy={state === "repairing"}>
          {status}
          {state === "failed" && <details className="mt-1"><summary>{t("interactiveUi.source")}</summary><CodeBlock code={source} language="html" highlight={codeContext.highlight} /></details>}
          {state === "failed" && canRepair && <button type="button" className="mt-2 block text-foreground" onClick={() => void repair(error, "manual")}>{t("interactiveUi.retryRepair")}</button>}
        </div>}
    </div>
    <Dialog open={open} onOpenChange={setOpen}><DialogContent className="max-w-5xl" aria-describedby={undefined}>
      <DialogTitle>{title}</DialogTitle>{frame}
    </DialogContent></Dialog>
  </div>;
}
