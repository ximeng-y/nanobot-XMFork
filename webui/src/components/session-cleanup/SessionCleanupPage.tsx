import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertCircle,
  Archive,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Loader2,
  RefreshCw,
  Trash2,
} from "lucide-react";
import { useTranslation } from "react-i18next";

import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import {
  deleteSessionCleanup,
  fetchSessionCleanup,
  fetchSessionCleanupPreview,
  skipSessionCleanup,
} from "@/lib/api";
import { fmtDateTime } from "@/lib/format-time";
import type {
  SessionCleanupDeleteResult,
  SessionCleanupPayload,
  SessionCleanupPreview,
} from "@/lib/types";
import { cn } from "@/lib/utils";
import { useClient } from "@/providers/ClientProvider";

type PreviewState =
  | { status: "loading" }
  | { status: "ready"; preview: SessionCleanupPreview }
  | { status: "error" };

type DeleteSummary = {
  deleted: string[];
  skipped: string[];
  failed: { key: string; message: string }[];
  attachmentsFailed: number;
};

function normalizePreview(value: SessionCleanupPreview | null): SessionCleanupPreview | null {
  if (!value || typeof value.key !== "string" || !Array.isArray(value.turns)) return null;
  return value;
}

export function SessionCleanupPage({
  mainNavigationExpanded = false,
  hostChromeInset = false,
  titleOverrides,
  onBackToChat,
  onDeleted,
}: {
  mainNavigationExpanded?: boolean;
  hostChromeInset?: boolean;
  titleOverrides: Record<string, string>;
  onBackToChat: () => void;
  onDeleted: (keys: string[]) => void;
}) {
  const { t } = useTranslation();
  const { client, token } = useClient();
  const tokenRef = useRef(token);
  tokenRef.current = token;
  const [payload, setPayload] = useState<SessionCleanupPayload | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [expanded, setExpanded] = useState<string | null>(null);
  const [previews, setPreviews] = useState<Record<string, PreviewState>>({});
  const [skipBusy, setSkipBusy] = useState<string | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [deleteSummary, setDeleteSummary] = useState<DeleteSummary | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const batchRef = useRef<string | null>(null);
  const loadSeqRef = useRef(0);
  const expandedRef = useRef<string | null>(null);
  expandedRef.current = expanded;

  const applyPayload = useCallback((next: SessionCleanupPayload) => {
    const previousBatch = batchRef.current;
    const batchChanged = previousBatch !== null && previousBatch !== next.batch_id;
    batchRef.current = next.batch_id;
    setPayload(next);
    const valid = new Set(next.candidates.map((item) => item.key));
    setSelected((current) => {
      if (batchChanged) return new Set();
      const kept = [...current].filter((key) => valid.has(key));
      return kept.length === current.size ? current : new Set(kept);
    });
    if (batchChanged) {
      setExpanded(null);
      setPreviews({});
      setDeleteSummary(null);
    }
  }, []);

  const refresh = useCallback(async (initial = false) => {
    const seq = ++loadSeqRef.current;
    if (initial) setLoading(true);
    else setRefreshing(true);
    try {
      const next = await fetchSessionCleanup(tokenRef.current);
      if (seq !== loadSeqRef.current) return;
      applyPayload(next);
      setLoadError(null);
    } catch {
      if (seq !== loadSeqRef.current) return;
      setLoadError(t("sessionCleanup.loadError"));
    } finally {
      if (seq === loadSeqRef.current) {
        setLoading(false);
        setRefreshing(false);
      }
    }
  }, [applyPayload, t]);

  useEffect(() => {
    void refresh(true);
  }, [refresh]);

  useEffect(() => client.onSessionCleanupUpdate((update) => {
    if (update.deleted?.length) onDeleted(update.deleted);
    void refresh();
  }), [client, onDeleted, refresh]);

  const candidates = payload?.candidates ?? [];
  const selectedCount = useMemo(() => (
    candidates.reduce((count, item) => count + (selected.has(item.key) ? 1 : 0), 0)
  ), [candidates, selected]);

  const titleFor = useCallback((key: string, title: string) => (
    titleOverrides[key] || title
  ), [titleOverrides]);

  const toggleSelected = (key: string) => {
    setSelected((current) => {
      const next = new Set(current);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  };

  const loadPreview = async (key: string) => {
    if (!payload) return;
    const existing = previews[key];
    if (existing && (existing.status === "loading" || existing.status === "ready")) return;
    const batchId = payload.batch_id;
    setPreviews((current) => ({ ...current, [key]: { status: "loading" } }));
    try {
      const preview = normalizePreview(await fetchSessionCleanupPreview(tokenRef.current, batchId, key));
      setPreviews((current) => ({
        ...current,
        [key]: preview ? { status: "ready", preview } : { status: "error" },
      }));
    } catch {
      setPreviews((current) => ({ ...current, [key]: { status: "error" } }));
    }
  };

  const togglePreview = (key: string) => {
    if (expandedRef.current === key) {
      setExpanded(null);
      return;
    }
    setExpanded(key);
    void loadPreview(key);
  };

  const skipOne = async (key: string) => {
    if (!payload || skipBusy || deleting) return;
    setSkipBusy(key);
    setNotice(null);
    try {
      const result = await skipSessionCleanup(client, payload.batch_id, [key]);
      setPayload((current) => current ? {
        ...current,
        candidate_count: result.candidate_count,
        candidates: result.candidates,
      } : current);
      setSelected((current) => {
        const next = new Set(current);
        for (const skipped of result.skipped) next.delete(skipped);
        return next;
      });
      if (expandedRef.current && result.skipped.includes(expandedRef.current)) setExpanded(null);
    } catch (error) {
      if ((error as { status?: number }).status === 409) {
        setNotice(t("sessionCleanup.batchChanged"));
        await refresh();
      } else {
        setNotice(t("sessionCleanup.skipFailed"));
      }
    } finally {
      setSkipBusy(null);
    }
  };

  const confirmDelete = async () => {
    if (!payload || deleting) return;
    const snapshot = candidates
      .filter((item) => selected.has(item.key))
      .map((item) => item.key);
    setConfirmOpen(false);
    if (!snapshot.length) return;
    setDeleting(true);
    setNotice(null);
    try {
      const result: SessionCleanupDeleteResult = await deleteSessionCleanup(
        client, payload.batch_id, snapshot,
      );
      setDeleteSummary({
        deleted: result.deleted,
        skipped: result.skipped,
        failed: result.failed,
        attachmentsFailed: result.attachments?.failed.length ?? 0,
      });
      setSelected(new Set());
      if (result.deleted.length) onDeleted(result.deleted);
      await refresh();
    } catch (error) {
      if ((error as { status?: number }).status === 409) {
        setNotice(t("sessionCleanup.batchChanged"));
        await refresh();
      } else {
        setNotice(t("sessionCleanup.deleteFailed"));
      }
    } finally {
      setDeleting(false);
    }
  };

  const enabled = payload?.enabled === true;

  return (
    <div role="region" aria-label={t("sessionCleanup.title")} className="flex min-h-0 flex-1 flex-col overflow-hidden bg-settings-canvas">
      <div className="min-w-0 flex-1 overflow-y-auto [scrollbar-gutter:stable]">
        <div
          data-settings-section="session-cleanup"
          data-main-navigation-expanded={mainNavigationExpanded}
          className={cn(
            "settings-grid settings-feature-page mx-auto w-full animate-in fade-in-0 slide-in-from-bottom-1 py-6 duration-200 ease-out motion-reduce:animate-none sm:py-8 lg:py-12",
            hostChromeInset && "pt-[4.25rem] sm:pt-[4.25rem] lg:pt-[4.75rem]",
          )}
        >
          <div className="settings-feature-header mb-5">
            <Button
              variant="ghost"
              size="sm"
              className="touch-target mb-4 gap-1 lg:hidden"
              onClick={onBackToChat}
            >
              <ChevronLeft className="h-4 w-4" aria-hidden />
              {t("sessionCleanup.backToChat")}
            </Button>
            <div className="flex items-start justify-between gap-3">
              <div className="min-w-0">
                <h1 className="text-[24px] font-normal leading-tight tracking-normal text-foreground sm:text-[28px]">
                  {t("sessionCleanup.title")}
                </h1>
                <p className="mt-1.5 max-w-2xl text-[13px] leading-6 text-muted-foreground">
                  {t("sessionCleanup.description")}
                </p>
              </div>
              <Button
                type="button"
                size="icon"
                variant="ghost"
                className="h-9 w-9 shrink-0"
                aria-label={t("sessionCleanup.refresh")}
                title={t("sessionCleanup.refresh")}
                disabled={loading || refreshing}
                onClick={() => void refresh()}
              >
                <RefreshCw className={cn("h-4 w-4", refreshing && "animate-spin")} aria-hidden />
              </Button>
            </div>
          </div>

          {notice ? (
            <div role="alert" className="mb-3 rounded-control border border-destructive/25 bg-destructive/10 px-3 py-2 text-xs text-destructive">
              {notice}
            </div>
          ) : null}

          {deleteSummary && (deleteSummary.deleted.length || deleteSummary.skipped.length || deleteSummary.failed.length || deleteSummary.attachmentsFailed) ? (
            <div className="mb-3 space-y-1 rounded-control border border-border/45 bg-settings-surface px-3 py-2 text-xs text-muted-foreground">
              {deleteSummary.deleted.length ? <p>{t("sessionCleanup.resultDeleted", { count: deleteSummary.deleted.length })}</p> : null}
              {deleteSummary.skipped.length ? <p>{t("sessionCleanup.resultSkipped", { count: deleteSummary.skipped.length })}</p> : null}
              {deleteSummary.failed.length ? <p className="text-destructive">{t("sessionCleanup.resultFailed", { count: deleteSummary.failed.length })}</p> : null}
              {deleteSummary.attachmentsFailed ? <p>{t("sessionCleanup.resultAttachments", { count: deleteSummary.attachmentsFailed })}</p> : null}
            </div>
          ) : null}

          {!enabled && payload ? (
            <div role="status" className="mb-3 flex items-start gap-2 rounded-control border border-border/45 bg-settings-surface px-3 py-3 text-[13px] leading-5 text-muted-foreground">
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
              <span>{t("sessionCleanup.paused")}</span>
            </div>
          ) : null}

          {enabled && candidates.length ? (
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2 text-[12px] text-muted-foreground">
              <span>{t("sessionCleanup.selectionHint")}</span>
              <Button
                type="button"
                size="sm"
                variant="destructive"
                className="touch-target gap-1"
                disabled={!selectedCount || deleting}
                onClick={() => setConfirmOpen(true)}
              >
                <Trash2 className="h-3.5 w-3.5" aria-hidden />
                {deleting
                  ? t("sessionCleanup.deleting")
                  : t("sessionCleanup.deleteSelected", { count: selectedCount })}
              </Button>
            </div>
          ) : null}

          <div className="overflow-hidden rounded-panel border border-border/45 bg-settings-surface">
            {loading ? (
              <div className="flex items-center gap-2 px-4 py-6 text-[13px] text-muted-foreground">
                <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
                {t("sessionCleanup.loading")}
              </div>
            ) : loadError ? (
              <div className="flex flex-col items-start gap-2 px-4 py-6 text-[13px] text-muted-foreground">
                <span>{loadError}</span>
                <Button type="button" size="sm" variant="ghost" onClick={() => void refresh(true)}>
                  {t("sessionCleanup.retry")}
                </Button>
              </div>
            ) : enabled && !candidates.length ? (
              <div className="flex items-center gap-2 px-4 py-6 text-[13px] text-muted-foreground">
                <Archive className="h-4 w-4" aria-hidden />
                {t("sessionCleanup.empty")}
              </div>
            ) : !enabled ? null : (
              <ul className="divide-y divide-border/45">
                {candidates.map((candidate) => {
                  const title = titleFor(candidate.key, candidate.title);
                  const previewState = previews[candidate.key];
                  const isExpanded = expanded === candidate.key;
                  return (
                    <li key={candidate.key} className="min-w-0">
                      <div className="flex items-start gap-3 px-3 py-3 sm:px-4">
                        <input
                          type="checkbox"
                          className="mt-1 h-4 w-4 shrink-0 accent-foreground"
                          checked={selected.has(candidate.key)}
                          aria-label={t("sessionCleanup.selectRow", { title })}
                          disabled={deleting}
                          onChange={() => toggleSelected(candidate.key)}
                        />
                        <div className="min-w-0 flex-1">
                          <button
                            type="button"
                            className="flex w-full min-w-0 items-start gap-2 text-left"
                            aria-expanded={isExpanded}
                            onClick={() => togglePreview(candidate.key)}
                          >
                            <span className="min-w-0 flex-1">
                              <span className="block truncate text-[14px] font-medium text-foreground">{title}</span>
                              <span className="mt-0.5 block text-[12px] text-muted-foreground">
                                {t("sessionCleanup.turns", { count: candidate.turns })}
                                {" · "}
                                {t("sessionCleanup.lastActivity", { date: fmtDateTime(candidate.activity_at) })}
                                {" · "}
                                {t("sessionCleanup.archivedAt", { date: fmtDateTime(candidate.archived_at) })}
                              </span>
                            </span>
                            <ChevronDown
                              className={cn("mt-0.5 h-4 w-4 shrink-0 text-muted-foreground transition-transform", isExpanded && "rotate-180")}
                              aria-hidden
                            />
                          </button>
                          {isExpanded ? (
                            <div className="mt-3 rounded-control border border-border/45 bg-background/60 px-3 py-2">
                              {previewState?.status === "loading" || !previewState ? (
                                <div className="flex items-center gap-2 text-[12px] text-muted-foreground">
                                  <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />
                                  {t("sessionCleanup.previewLoading")}
                                </div>
                              ) : previewState.status === "error" ? (
                                <p className="text-[12px] text-destructive">{t("sessionCleanup.previewError")}</p>
                              ) : previewState.preview.turns.length ? (
                                <ol className="space-y-3">
                                  {previewState.preview.turns.map((turn, index) => (
                                    <li key={index} className="min-w-0 text-[12px] leading-5">
                                      <p className="font-medium text-muted-foreground">{t("sessionCleanup.question")}</p>
                                      <p className="whitespace-pre-wrap break-words text-foreground">{turn.question || "—"}</p>
                                      <p className="mt-1.5 font-medium text-muted-foreground">{t("sessionCleanup.answer")}</p>
                                      <p className="whitespace-pre-wrap break-words text-foreground">{turn.answer || "—"}</p>
                                      {turn.attachments || turn.truncated ? (
                                        <p className="mt-1 text-[11px] text-muted-foreground">
                                          {[
                                            turn.attachments ? t("sessionCleanup.attachments") : "",
                                            turn.truncated ? t("sessionCleanup.truncated") : "",
                                          ].filter(Boolean).join(" · ")}
                                        </p>
                                      ) : null}
                                    </li>
                                  ))}
                                </ol>
                              ) : (
                                <p className="text-[12px] text-muted-foreground">{t("sessionCleanup.previewEmpty")}</p>
                              )}
                            </div>
                          ) : null}
                        </div>
                        <Button
                          type="button"
                          size="sm"
                          variant="ghost"
                          className="shrink-0 gap-1 text-[12px] text-muted-foreground"
                          disabled={deleting || skipBusy !== null}
                          onClick={() => void skipOne(candidate.key)}
                        >
                          {skipBusy === candidate.key
                            ? t("sessionCleanup.skipping")
                            : t("sessionCleanup.skip")}
                          <ChevronRight className="h-3.5 w-3.5" aria-hidden />
                        </Button>
                      </div>
                    </li>
                  );
                })}
              </ul>
            )}
          </div>
        </div>
      </div>

      {confirmOpen ? (
        <AlertDialog open onOpenChange={(open) => { if (!open) setConfirmOpen(false); }}>
          <AlertDialogContent
            className="w-[min(calc(100vw-2rem),26rem)] gap-0 p-5 text-center"
            onEscapeKeyDown={(event) => event.stopPropagation()}
          >
            <AlertDialogHeader className="items-center space-y-0 text-center">
              <Trash2 className="mb-4 h-6 w-6 text-muted-foreground" strokeWidth={1.8} aria-hidden />
              <AlertDialogTitle className="text-center text-[20px] font-semibold leading-tight tracking-[-0.02em] text-foreground">
                {t("sessionCleanup.confirmTitle", { count: selectedCount })}
              </AlertDialogTitle>
              <AlertDialogDescription className="mt-3 max-w-[20rem] text-center text-[14px] leading-6 text-muted-foreground">
                {t("sessionCleanup.confirmDescription")}
              </AlertDialogDescription>
            </AlertDialogHeader>
            <AlertDialogFooter className="mt-6 !grid grid-cols-1 gap-2 sm:grid-cols-2">
              <AlertDialogCancel onClick={() => setConfirmOpen(false)} className="mt-0 w-full min-w-0">
                {t("sessionCleanup.cancel")}
              </AlertDialogCancel>
              <AlertDialogAction
                onClick={() => void confirmDelete()}
                className="w-full min-w-0 !whitespace-normal bg-destructive text-destructive-foreground text-center hover:bg-destructive/90"
              >
                {t("sessionCleanup.confirmAction")}
              </AlertDialogAction>
            </AlertDialogFooter>
          </AlertDialogContent>
        </AlertDialog>
      ) : null}
    </div>
  );
}
