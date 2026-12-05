import * as React from "react";
import { useTranslation } from "react-i18next";
import {
  AlertTriangle,
  Check,
  Copy,
  ImagePlus,
  Loader2,
  Plus,
  RefreshCw,
  Save,
  Trash2,
  Undo2,
} from "lucide-react";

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
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  createBot,
  deleteBot,
  duplicateBot,
  fetchBot,
  fetchBotAvatarPreviewBlob,
  syncBotMemory,
  updateBot,
  type WebUIMutationTransport,
} from "@/lib/api";
import type {
  BotAccessMode,
  BotAvatarInput,
  BotDetail,
  BotMemorySettings,
  BotMutationInput,
  BotSummary,
  BotSyncMemoryMode,
  BotSyncMemoryPayload,
} from "@/lib/bots-types";
import { cn } from "@/lib/utils";

import { BotAvatar } from "./BotAvatar";
import { botT, type BotI18nKey } from "./i18n";

export interface BotModelPreset {
  name: string;
}

export interface BotsManagerDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  bots: readonly BotSummary[];
  defaultAgentsMd: string;
  modelPresets: readonly BotModelPreset[];
  transport: WebUIMutationTransport;
  token: string;
  onChanged?: (bot: BotSummary) => void;
  onCreated?: (bot: BotSummary) => void;
  initialCreate?: boolean;
}

type AvatarMode = "svg" | "image";

interface BotDraft {
  id: string | null;
  kind: BotSummary["kind"] | null;
  name: string;
  agentsMd: string;
  modelPreset: string | null;
  accessMode: BotAccessMode;
  memory: BotMemorySettings;
  avatarMode: AvatarMode;
  avatarSeed: string;
  imageFile: File | null;
  avatarEdited: boolean;
}

type PendingAction =
  | { kind: "close" }
  | { kind: "create" }
  | { kind: "duplicate" }
  | { kind: "select"; botId: string };

type BusyAction = "save" | "delete" | "duplicate" | null;

const MAX_AVATAR_BYTES = 2 * 1024 * 1024;
const IMAGE_ACCEPT = ".png,.jpg,.jpeg,image/png,image/jpeg";

const inputClassName =
  "h-10 w-full rounded-md border border-input bg-background px-3 text-sm outline-none transition focus:border-ring focus:ring-2 focus:ring-ring/20 disabled:cursor-not-allowed disabled:opacity-60";
const textareaClassName =
  "min-h-64 w-full resize-y rounded-md border border-input bg-background px-3 py-2 font-mono text-sm leading-6 outline-none transition focus:border-ring focus:ring-2 focus:ring-ring/20 disabled:cursor-not-allowed disabled:opacity-60";

function randomAvatarSeed(): string {
  if (typeof crypto !== "undefined" && typeof crypto.getRandomValues === "function") {
    const values = new Uint32Array(2);
    crypto.getRandomValues(values);
    return `${values[0].toString(16)}${values[1].toString(16)}`;
  }
  return `${Date.now().toString(16)}${Math.random().toString(16).slice(2)}`;
}

function createDraft(defaultAgentsMd: string): BotDraft {
  return {
    id: null,
    kind: null,
    name: "",
    agentsMd: defaultAgentsMd,
    modelPreset: null,
    accessMode: "restricted",
    memory: {
      use_global: true,
      contribute_global: false,
      enable_local: false,
    },
    avatarMode: "svg",
    avatarSeed: randomAvatarSeed(),
    imageFile: null,
    avatarEdited: false,
  };
}

function draftFromSummary(summary: BotSummary): BotDraft {
  return {
    id: summary.id,
    kind: summary.kind,
    name: summary.name,
    agentsMd: "",
    modelPreset: summary.default_model_preset,
    accessMode: summary.access_mode,
    memory: { ...summary.memory },
    avatarMode: summary.avatar.type,
    avatarSeed: summary.avatar.seed || randomAvatarSeed(),
    imageFile: null,
    avatarEdited: false,
  };
}

function draftFromDetail(detail: BotDetail): BotDraft {
  return {
    ...draftFromSummary(detail),
    agentsMd: detail.agents_md,
  };
}

function errorMessage(reason: unknown): string {
  if (reason instanceof Error && reason.message.trim()) return reason.message.trim();
  return String(reason);
}

class BotImageValidationError extends Error {
  constructor(readonly copyKey: BotI18nKey) {
    super(copyKey);
    this.name = "BotImageValidationError";
  }
}

async function validateImageFile(file: File): Promise<"png" | "jpg"> {
  if (file.size > MAX_AVATAR_BYTES) {
    throw new BotImageValidationError("bots.imageTooLarge");
  }

  let header: Uint8Array;
  try {
    header = new Uint8Array(await file.slice(0, 8).arrayBuffer());
  } catch {
    throw new BotImageValidationError("bots.imageReadFailed");
  }

  const isPng = header.length >= 8
    && header[0] === 0x89
    && header[1] === 0x50
    && header[2] === 0x4e
    && header[3] === 0x47
    && header[4] === 0x0d
    && header[5] === 0x0a
    && header[6] === 0x1a
    && header[7] === 0x0a;
  const isJpeg = header.length >= 3
    && header[0] === 0xff
    && header[1] === 0xd8
    && header[2] === 0xff;
  if (!isPng && !isJpeg) {
    throw new BotImageValidationError("bots.imageInvalid");
  }
  return isPng ? "png" : "jpg";
}

function blobToBase64(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(reader.error ?? new Error("Could not read the image."));
    reader.onload = () => {
      const result = typeof reader.result === "string" ? reader.result : "";
      const comma = result.indexOf(",");
      if (comma === -1) {
        reject(new Error("Could not read the image."));
        return;
      }
      resolve(result.slice(comma + 1));
    };
    reader.readAsDataURL(blob);
  });
}

async function fileToBase64(file: File): Promise<string> {
  try {
    await validateImageFile(file);
    return await blobToBase64(file);
  } catch (reason) {
    if (reason instanceof BotImageValidationError) throw reason;
    throw new BotImageValidationError("bots.imageReadFailed");
  }
}

interface ActionButtonProps extends React.ButtonHTMLAttributes<HTMLButtonElement> {
  tone?: "primary" | "outline" | "ghost" | "danger";
  compact?: boolean;
}

function ActionButton({
  tone = "outline",
  compact = false,
  className,
  type = "button",
  ...props
}: ActionButtonProps) {
  return (
    <button
      type={type}
      className={cn(
        "inline-flex items-center justify-center gap-2 rounded-md text-sm font-medium transition disabled:pointer-events-none disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/50",
        compact ? "h-8 px-2.5" : "h-9 px-3",
        tone === "primary" && "bg-primary text-primary-foreground hover:bg-primary/90",
        tone === "outline" && "border border-input bg-background hover:bg-accent hover:text-accent-foreground",
        tone === "ghost" && "hover:bg-accent hover:text-accent-foreground",
        tone === "danger" && "bg-destructive text-destructive-foreground hover:bg-destructive/90",
        className,
      )}
      {...props}
    />
  );
}

function LoadingSpinner({ className }: { className?: string }) {
  return <Loader2 className={cn("h-4 w-4 animate-spin motion-reduce:animate-none", className)} aria-hidden="true" />;
}

function MemorySwitch({
  checked,
  label,
  hint,
  disabled,
  onChange,
}: {
  checked: boolean;
  label: string;
  hint: string;
  disabled?: boolean;
  onChange: (checked: boolean) => void;
}) {
  return (
    <label className="flex cursor-pointer items-start gap-3 rounded-lg border border-border bg-background p-3 transition hover:bg-muted/30">
      <input
        type="checkbox"
        checked={checked}
        disabled={disabled}
        onChange={(event) => onChange(event.target.checked)}
        className="mt-1 h-4 w-4 shrink-0 accent-primary"
      />
      <span className="min-w-0">
        <span className="block text-sm font-medium text-foreground">{label}</span>
        <span className="mt-1 block text-xs leading-5 text-muted-foreground">{hint}</span>
      </span>
    </label>
  );
}

export function BotsManagerDialog({
  open,
  onOpenChange,
  bots,
  defaultAgentsMd,
  modelPresets,
  transport,
  token,
  onChanged,
  onCreated,
  initialCreate = false,
}: BotsManagerDialogProps) {
  const { i18n } = useTranslation();
  const t = React.useCallback(
    (key: BotI18nKey, values?: Record<string, string | number>) =>
      botT(i18n.resolvedLanguage ?? i18n.language, key, values),
    [i18n.language, i18n.resolvedLanguage],
  );

  const [localBots, setLocalBots] = React.useState<BotSummary[]>(() => Array.from(bots));
  const [selectedId, setSelectedId] = React.useState<string | null>(null);
  const [draft, setDraft] = React.useState<BotDraft | null>(null);
  const [dirty, setDirty] = React.useState(false);
  const [detailLoading, setDetailLoading] = React.useState(false);
  const [detailError, setDetailError] = React.useState<string | null>(null);
  const [formError, setFormError] = React.useState<string | null>(null);
  const [avatarError, setAvatarError] = React.useState<string | null>(null);
  const [feedback, setFeedback] = React.useState<{ tone: "success" | "error"; message: string } | null>(null);
  const [busy, setBusy] = React.useState<BusyAction>(null);
  const [pendingAction, setPendingAction] = React.useState<PendingAction | null>(null);
  const [deleteOpen, setDeleteOpen] = React.useState(false);
  const [deleteWorkspace, setDeleteWorkspace] = React.useState(false);
  const [deleteError, setDeleteError] = React.useState<string | null>(null);
  const [syncOpen, setSyncOpen] = React.useState(false);
  const [syncMode, setSyncMode] = React.useState<BotSyncMemoryMode>("merge");
  const [syncRunning, setSyncRunning] = React.useState(false);
  const [syncError, setSyncError] = React.useState<string | null>(null);
  const [syncResult, setSyncResult] = React.useState<BotSyncMemoryPayload | null>(null);
  const [imagePreviewUrl, setImagePreviewUrl] = React.useState<string | null>(null);
  const [svgPreview, setSvgPreview] = React.useState<{
    seed: string;
    url?: string;
    failed?: boolean;
  } | null>(null);
  const showGatewaySvgPreview = draft !== null
    && draft.avatarMode === "svg"
    && (!draft.id || draft.avatarEdited);
  const draftAvatarSeed = draft?.avatarSeed ?? null;

  const imageInputRef = React.useRef<HTMLInputElement | null>(null);
  const loadSequence = React.useRef(0);
  const openedOnce = React.useRef(false);

  const selectedSummary = selectedId
    ? localBots.find((bot) => bot.id === selectedId) ?? null
    : null;

  React.useEffect(() => {
    setLocalBots(Array.from(bots));
  }, [bots]);

  const loadBot = React.useCallback(async (botId: string, summaryOverride?: BotSummary) => {
    const requestId = ++loadSequence.current;
    const summary = summaryOverride
      ?? bots.find((bot) => bot.id === botId)
      ?? localBots.find((bot) => bot.id === botId);
    if (!summary) return;

    setSelectedId(botId);
    setDraft(draftFromSummary(summary));
    setDetailLoading(true);
    setDetailError(null);
    setFormError(null);
    setAvatarError(null);
    setFeedback(null);
    setDirty(false);

    try {
      const detail = await fetchBot(token, botId);
      if (loadSequence.current !== requestId) return;
      setDraft(draftFromDetail(detail));
      setLocalBots((current) => {
        const next = current.some((bot) => bot.id === detail.id)
          ? current.map((bot) => (bot.id === detail.id ? detail : bot))
          : [...current, detail];
        return next;
      });
    } catch (reason) {
      if (loadSequence.current !== requestId) return;
      setDetailError(errorMessage(reason));
    } finally {
      if (loadSequence.current === requestId) setDetailLoading(false);
    }
  }, [bots, localBots, token]);

  React.useEffect(() => {
    if (!open) {
      openedOnce.current = false;
      return;
    }
    if (openedOnce.current) return;
    openedOnce.current = true;

    setFeedback(null);
    setFormError(null);
    setAvatarError(null);
    setPendingAction(null);
    setDeleteOpen(false);
    setSyncOpen(false);

    if (initialCreate) {
      setSelectedId(null);
      setDraft(createDraft(defaultAgentsMd));
      setDirty(true);
      return;
    }

    const preferredId = selectedId && bots.some((bot) => bot.id === selectedId)
      ? selectedId
      : bots[0]?.id ?? null;
    if (preferredId) {
      void loadBot(preferredId);
    } else {
      setSelectedId(null);
      setDraft(null);
      setDirty(false);
    }
  }, [open, initialCreate, defaultAgentsMd, bots, selectedId, loadBot]);

  React.useEffect(() => {
    if (!draft?.imageFile || typeof URL.createObjectURL !== "function") {
      setImagePreviewUrl(null);
      return;
    }
    const url = URL.createObjectURL(draft.imageFile);
    setImagePreviewUrl(url);
    return () => URL.revokeObjectURL(url);
  }, [draft?.imageFile]);

  React.useEffect(() => {
    if (!open || !showGatewaySvgPreview || !draftAvatarSeed) {
      setSvgPreview(null);
      return;
    }
    const seed = draftAvatarSeed;
    const controller = new AbortController();
    let url: string | null = null;
    let active = true;
    setSvgPreview({ seed });
    void fetchBotAvatarPreviewBlob(token, seed, controller.signal).then((blob) => {
      if (!active) return;
      url = URL.createObjectURL(blob);
      setSvgPreview({ seed, url });
    }).catch(() => {
      if (active) setSvgPreview({ seed, failed: true });
    });
    return () => {
      active = false;
      controller.abort();
      if (url) URL.revokeObjectURL(url);
    };
  }, [draftAvatarSeed, open, showGatewaySvgPreview, token]);

  const enterCreateMode = () => {
    loadSequence.current++;
    setSelectedId(null);
    setDraft(createDraft(defaultAgentsMd));
    setDetailLoading(false);
    setDetailError(null);
    setFormError(null);
    setAvatarError(null);
    setFeedback(null);
    setDirty(true);
  };

  const patchDraft = (patch: Partial<BotDraft>) => {
    setDraft((current) => current ? { ...current, ...patch } : current);
    setDirty(true);
    setFormError(null);
    setFeedback(null);
  };

  const requestCreate = () => {
    if (dirty) {
      setPendingAction({ kind: "create" });
      return;
    }
    enterCreateMode();
  };

  const requestSelect = (botId: string) => {
    if (botId === selectedId && !detailError) return;
    if (dirty) {
      setPendingAction({ kind: "select", botId });
      return;
    }
    void loadBot(botId);
  };

  const handleDialogOpenChange = (nextOpen: boolean) => {
    if (nextOpen) {
      onOpenChange(true);
      return;
    }
    if (dirty) {
      setPendingAction({ kind: "close" });
      return;
    }
    onOpenChange(false);
  };

  const confirmDiscard = () => {
    const action = pendingAction;
    setPendingAction(null);
    if (!action) return;
    if (action.kind === "duplicate") {
      void handleDuplicate();
      return;
    }
    setDirty(false);
    if (action.kind === "close") {
      onOpenChange(false);
      return;
    }
    if (action.kind === "create") {
      enterCreateMode();
      return;
    }
    void loadBot(action.botId);
  };

  const handleDiscardEdits = () => {
    if (!draft) return;
    setFormError(null);
    setAvatarError(null);
    setFeedback(null);
    if (draft.id) {
      void loadBot(draft.id);
    } else {
      enterCreateMode();
    }
  };

  const handleImageChanged = async (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0] ?? null;
    event.target.value = "";
    if (!file) return;
    setAvatarError(null);
    try {
      await validateImageFile(file);
      setDraft((current) => current ? {
        ...current,
        avatarMode: "image",
        imageFile: file,
        avatarEdited: true,
      } : current);
      setDirty(true);
      setFormError(null);
      setFeedback(null);
    } catch (reason) {
      setAvatarError(
        reason instanceof BotImageValidationError
          ? t(reason.copyKey)
          : t("bots.imageReadFailed"),
      );
    }
  };

  const resolveAvatarInput = async (): Promise<BotAvatarInput> => {
    if (!draft) throw new BotImageValidationError("bots.imageRequired");
    if (draft.avatarMode === "svg") {
      return { type: "svg", seed: draft.avatarSeed };
    }
    if (draft.imageFile) {
      return {
        type: "image",
        filename: draft.imageFile.name,
        content_base64: await fileToBase64(draft.imageFile),
      };
    }
    throw new BotImageValidationError("bots.imageRequired");
  };

  const handleSave = async () => {
    if (!draft || busy) return;
    if (!draft.name.trim()) {
      setFormError(t("bots.nameRequired"));
      return;
    }

    setBusy("save");
    setFormError(null);
    setAvatarError(null);
    try {
      const input: Omit<BotMutationInput, "avatar"> = {
        name: draft.name.trim(),
        agents_md: draft.agentsMd,
        default_model_preset: draft.modelPreset,
        access_mode: draft.accessMode,
        memory: { ...draft.memory },
      };
      const payload = draft.id
        ? await updateBot(transport, draft.id, {
            ...input,
            ...(draft.avatarEdited ? { avatar: await resolveAvatarInput() } : {}),
          })
        : await createBot(transport, { ...input, avatar: await resolveAvatarInput() });
      const saved = payload.bot;
      setLocalBots((current) => (
        current.some((bot) => bot.id === saved.id)
          ? current.map((bot) => (bot.id === saved.id ? saved : bot))
          : [...current, saved]
      ));
      setSelectedId(saved.id);
      setDraft((current) => current ? {
        ...current,
        id: saved.id,
        kind: saved.kind,
        name: saved.name,
        modelPreset: saved.default_model_preset,
        accessMode: saved.access_mode,
        memory: { ...saved.memory },
        avatarMode: saved.avatar.type,
        avatarSeed: saved.avatar.seed || current.avatarSeed,
        imageFile: null,
        avatarEdited: false,
      } : current);
      setDirty(false);
      setFeedback({
        tone: "success",
        message: draft.id ? t("bots.saved") : t("bots.created"),
      });
      if (draft.id) {
        onChanged?.(saved);
      } else {
        onCreated?.(saved);
      }
    } catch (reason) {
      if (reason instanceof BotImageValidationError) {
        setAvatarError(t(reason.copyKey));
      } else {
        setFormError(t("bots.saveFailed", { error: errorMessage(reason) }));
      }
    } finally {
      setBusy(null);
    }
  };

  const requestDuplicate = () => {
    if (!selectedSummary || busy) return;
    if (dirty) {
      setPendingAction({ kind: "duplicate" });
      return;
    }
    void handleDuplicate();
  };

  const handleDuplicate = async () => {
    if (!selectedSummary || busy) return;
    setBusy("duplicate");
    setFeedback(null);
    try {
      const payload = await duplicateBot(transport, selectedSummary.id);
      const duplicated = payload.bot;
      setLocalBots((current) => [...current, duplicated]);
      onCreated?.(duplicated);
      await loadBot(duplicated.id, duplicated);
      setFeedback({ tone: "success", message: t("bots.duplicated") });
    } catch (reason) {
      setFeedback({
        tone: "error",
        message: t("bots.copyFailed", { error: errorMessage(reason) }),
      });
    } finally {
      setBusy(null);
    }
  };

  const openDeleteDialog = () => {
    if (!selectedSummary || selectedSummary.kind === "default" || selectedSummary.bound_channels.length > 0) {
      return;
    }
    setDeleteError(null);
    setDeleteWorkspace(false);
    setDeleteOpen(true);
  };

  const handleDelete = async () => {
    if (!selectedSummary || busy === "delete") return;
    setBusy("delete");
    setDeleteError(null);
    try {
      const payload = await deleteBot(transport, selectedSummary.id, deleteWorkspace);
      setLocalBots((current) => current.filter((bot) => bot.id !== selectedSummary.id));
      setSelectedId(null);
      setDraft(null);
      setDirty(false);
      setDeleteOpen(false);
      setFeedback({ tone: "success", message: t("bots.deleted") });
      onChanged?.(payload.bot ?? selectedSummary);
    } catch (reason) {
      setDeleteError(t("bots.deleteFailed", { error: errorMessage(reason) }));
    } finally {
      setBusy(null);
    }
  };

  const openSyncDialog = () => {
    if (!selectedSummary?.has_local_memory || busy) return;
    setSyncMode("merge");
    setSyncError(null);
    setSyncResult(null);
    setSyncOpen(true);
  };

  const handleSync = async () => {
    if (!selectedSummary || syncRunning) return;
    setSyncRunning(true);
    setSyncError(null);
    setSyncResult(null);
    try {
      const payload = await syncBotMemory(transport, selectedSummary.id, syncMode);
      setSyncResult(payload);
      onChanged?.(selectedSummary);
    } catch (reason) {
      setSyncError(t("bots.syncFailed", { error: errorMessage(reason) }));
    } finally {
      setSyncRunning(false);
    }
  };

  const kindLabel = (kind: BotSummary["kind"]) => {
    if (kind === "default") return t("bots.kind.default");
    if (kind === "channel") return t("bots.kind.channel");
    return t("bots.kind.custom");
  };

  const deletionBlockedReason = selectedSummary?.kind === "default"
    ? t("bots.protectedDefault")
    : selectedSummary && selectedSummary.bound_channels.length > 0
      ? t("bots.protectedBound", { channels: selectedSummary.bound_channels.join(", ") })
      : null;

  const currentPresetExists = draft?.modelPreset
    ? modelPresets.some((preset) => preset.name === draft.modelPreset)
    : true;
  const modelMissing = Boolean(
    draft?.modelPreset
    && (!currentPresetExists
      || (selectedSummary?.default_model_missing
        && selectedSummary.default_model_preset === draft.modelPreset)),
  );

  const previewName = draft?.name.trim() || "Bot";
  const currentSvgPreview = svgPreview?.seed === draft?.avatarSeed ? svgPreview : null;
  const preview = draft && showGatewaySvgPreview ? (
    <div data-testid="bot-avatar-preview" className="flex h-24 w-24 items-center justify-center rounded-2xl bg-muted">
      {currentSvgPreview?.failed ? (
        <p role="alert" className="p-2 text-center text-xs text-destructive">{t("bots.previewFailed")}</p>
      ) : currentSvgPreview?.url ? (
        <img
          src={currentSvgPreview.url}
          alt={previewName}
          className="h-24 w-24 rounded-2xl"
          onError={() => setSvgPreview({ seed: draft.avatarSeed, failed: true })}
        />
      ) : (
        <span role="status" className="p-2 text-center text-xs">{t("bots.previewLoading")}</span>
      )}
    </div>
  ) : draft ? (
    <div data-testid="bot-avatar-preview" className="flex h-24 w-24 items-center justify-center rounded-2xl bg-muted">
      <BotAvatar
        src={draft.imageFile ? imagePreviewUrl : undefined}
        botId={!draft.imageFile ? selectedSummary?.id : undefined}
        version={!draft.imageFile ? selectedSummary?.avatar.version : undefined}
        seed={draft.avatarSeed}
        token={token}
        name={previewName}
        className="h-24 w-24 rounded-2xl"
      />
    </div>
  ) : null;

  const canSync = Boolean(selectedSummary?.has_local_memory) && !busy;

  return (
    <>
      <Dialog open={open} onOpenChange={handleDialogOpenChange}>
        <DialogContent className="h-[min(50rem,calc(100dvh-1rem))] max-w-6xl overflow-hidden p-0">
          <div className="flex h-full min-h-0 flex-col">
            <DialogHeader className="border-b border-border px-5 py-4">
              <DialogTitle>{t("bots.title")}</DialogTitle>
              <DialogDescription>{t("bots.description")}</DialogDescription>
            </DialogHeader>

            <div className="flex min-h-0 flex-1 flex-col md:grid md:grid-cols-[18rem_minmax(0,1fr)]">
              <aside className="flex min-h-0 max-h-64 flex-col border-b border-border bg-muted/20 md:max-h-none md:border-b-0 md:border-r">
                <div className="flex items-center justify-between gap-3 px-4 py-3">
                  <span className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">
                    {t("bots.title")}
                  </span>
                  <ActionButton tone="primary" compact onClick={requestCreate}>
                    <Plus className="h-4 w-4" aria-hidden="true" />
                    {t("bots.new")}
                  </ActionButton>
                </div>
                <div className="min-h-0 flex-1 overflow-y-auto px-2 pb-3">
                  {localBots.length === 0 ? (
                    <p className="px-3 py-6 text-center text-sm text-muted-foreground">
                      {t("bots.emptyList")}
                    </p>
                  ) : localBots.map((bot) => {
                    const active = bot.id === selectedId && draft?.id === bot.id;
                    return (
                      <button
                        key={bot.id}
                        type="button"
                        onClick={() => requestSelect(bot.id)}
                        aria-current={active ? "true" : undefined}
                        className={cn(
                          "mb-1 flex w-full items-center gap-3 rounded-lg px-3 py-2 text-left transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/50",
                          active ? "bg-background shadow-sm ring-1 ring-border" : "hover:bg-background/70",
                        )}
                      >
                        <BotAvatar
                          botId={bot.id}
                          version={bot.avatar.version}
                          seed={bot.avatar.seed}
                          token={token}
                          name={bot.name}
                          className="h-9 w-9"
                        />
                        <span className="min-w-0 flex-1">
                          <span className="flex items-center gap-1.5">
                            <span className="truncate text-sm font-medium text-foreground">{bot.name}</span>
                            {bot.default_model_missing ? (
                              <AlertTriangle className="h-3.5 w-3.5 shrink-0 text-amber-600" aria-label={t("bots.modelAttention")} />
                            ) : null}
                          </span>
                          <span className="mt-0.5 flex flex-wrap items-center gap-1 text-[11px] text-muted-foreground">
                            <span>{kindLabel(bot.kind)}</span>
                            {bot.bound_channels.length > 0 ? (
                              <span className="truncate">· {t("bots.boundChannels", { channels: bot.bound_channels.join(", ") })}</span>
                            ) : null}
                          </span>
                        </span>
                      </button>
                    );
                  })}
                </div>
              </aside>

              <section className="flex min-h-0 flex-1 flex-col">
                {feedback ? (
                  <div
                    aria-live="polite"
                    className={cn(
                      "mx-4 mt-4 flex items-start gap-2 rounded-md border px-3 py-2 text-sm",
                      feedback.tone === "success"
                        ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300"
                        : "border-destructive/30 bg-destructive/10 text-destructive",
                    )}
                  >
                    {feedback.tone === "success" ? <Check className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" /> : null}
                    <span>{feedback.message}</span>
                  </div>
                ) : null}

                {detailLoading ? (
                  <div className="flex flex-1 items-center justify-center gap-2 p-8 text-sm text-muted-foreground">
                    <LoadingSpinner />
                    {t("bots.loading")}
                  </div>
                ) : detailError ? (
                  <div className="flex flex-1 flex-col items-center justify-center gap-3 p-8 text-center">
                    <p className="max-w-md text-sm text-destructive">
                      {t("bots.loadFailed", { error: detailError })}
                    </p>
                    <ActionButton onClick={() => selectedId && void loadBot(selectedId)}>
                      {t("bots.retry")}
                    </ActionButton>
                  </div>
                ) : !draft ? (
                  <div className="flex flex-1 flex-col items-center justify-center gap-3 p-8 text-center">
                    <p className="text-sm text-muted-foreground">{t("bots.noSelection")}</p>
                    <ActionButton tone="primary" onClick={requestCreate}>
                      <Plus className="h-4 w-4" aria-hidden="true" />
                      {t("bots.new")}
                    </ActionButton>
                  </div>
                ) : (
                  <>
                    <div className="min-h-0 flex-1 overflow-y-auto px-4 py-4">
                      <div className="mb-4 flex flex-wrap items-start justify-between gap-3">
                        <div className="min-w-0">
                          <div className="flex flex-wrap items-center gap-2">
                            <h2 className="truncate text-lg font-semibold text-foreground">
                              {draft.id ? t("bots.editTitle") : t("bots.createTitle")}
                            </h2>
                            {draft.id ? (
                              <span className="rounded-full border border-border bg-muted px-2 py-0.5 text-[11px] text-muted-foreground">
                                {kindLabel(draft.kind ?? "custom")}
                              </span>
                            ) : null}
                          </div>
                          {selectedSummary?.bound_channels.length ? (
                            <p className="mt-1 text-xs text-muted-foreground">
                              {t("bots.boundChannels", { channels: selectedSummary.bound_channels.join(", ") })}
                            </p>
                          ) : null}
                        </div>
                        {draft.id ? (
                          <div className="flex flex-wrap items-center gap-2">
                            <ActionButton
                              compact
                              disabled={Boolean(busy)}
                              onClick={requestDuplicate}
                              title={t("bots.copy")}
                            >
                              {busy === "duplicate" ? <LoadingSpinner /> : <Copy className="h-4 w-4" aria-hidden="true" />}
                              {busy === "duplicate" ? t("bots.copying") : t("bots.copy")}
                            </ActionButton>
                            <ActionButton
                              compact
                              onClick={openDeleteDialog}
                              disabled={Boolean(busy) || Boolean(deletionBlockedReason)}
                              title={deletionBlockedReason ?? t("bots.delete")}
                            >
                              <Trash2 className="h-4 w-4" aria-hidden="true" />
                              {t("bots.delete")}
                            </ActionButton>
                          </div>
                        ) : null}
                      </div>

                      {deletionBlockedReason ? (
                        <p className="mb-4 rounded-md border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-800 dark:text-amber-200">
                          {deletionBlockedReason}
                        </p>
                      ) : null}

                      <div className="space-y-6">
                        <section>
                          <h3 className="text-sm font-semibold text-foreground">{t("bots.profile")}</h3>
                          <p className="mt-1 text-xs text-muted-foreground">{t("bots.profileHint")}</p>
                          <div className="mt-3 rounded-lg border border-border bg-background p-3">
                            <div className="flex flex-col gap-4 sm:flex-row sm:items-start">
                              {preview}
                              <div className="min-w-0 flex-1 space-y-3">
                                <div>
                                  <label htmlFor="bot-name" className="mb-1.5 block text-sm font-medium text-foreground">
                                    {t("bots.name")}
                                  </label>
                                  <input
                                    id="bot-name"
                                    value={draft.name}
                                    disabled={busy === "save"}
                                    onChange={(event) => patchDraft({ name: event.target.value })}
                                    placeholder={t("bots.namePlaceholder")}
                                    className={inputClassName}
                                    aria-invalid={Boolean(formError && !draft.name.trim())}
                                  />
                                </div>
                                <div>
                                  <span className="mb-1.5 block text-sm font-medium text-foreground">{t("bots.avatar")}</span>
                                  <div className="flex flex-wrap items-center gap-2">
                                    <ActionButton
                                      compact
                                      onClick={() => patchDraft({
                                        avatarMode: "svg", avatarSeed: randomAvatarSeed(),
                                        imageFile: null, avatarEdited: true,
                                      })}
                                      disabled={busy === "save"}
                                    >
                                      <RefreshCw className="h-4 w-4" aria-hidden="true" />
                                      {t("bots.refreshSeed")}
                                    </ActionButton>
                                    <ActionButton
                                      compact
                                      onClick={() => imageInputRef.current?.click()}
                                      disabled={busy === "save"}
                                    >
                                      <ImagePlus className="h-4 w-4" aria-hidden="true" />
                                      {t("bots.uploadImage")}
                                    </ActionButton>
                                    <input
                                      ref={imageInputRef}
                                      type="file"
                                      accept={IMAGE_ACCEPT}
                                      className="sr-only"
                                      aria-label={t("bots.uploadImage")}
                                      disabled={busy === "save"}
                                      onChange={(event) => void handleImageChanged(event)}
                                    />
                                  </div>
                                  <p className="mt-2 text-xs leading-5 text-muted-foreground">{t("bots.imageRules")}</p>
                                  {draft.imageFile ? (
                                    <p className="mt-1 text-xs text-muted-foreground">{draft.imageFile.name}</p>
                                  ) : null}
                                  {avatarError ? (
                                    <p className="mt-2 text-xs text-destructive" role="alert">{avatarError}</p>
                                  ) : null}
                                </div>
                              </div>
                            </div>
                          </div>
                        </section>

                        <section>
                          <label htmlFor="bot-agents-md" className="text-sm font-semibold text-foreground">
                            {t("bots.agents")}
                          </label>
                          <p className="mt-1 text-xs text-muted-foreground">{t("bots.agentsHint")}</p>
                          <textarea
                            id="bot-agents-md"
                            value={draft.agentsMd}
                            disabled={busy === "save"}
                            onChange={(event) => patchDraft({ agentsMd: event.target.value })}
                            className={cn(textareaClassName, "mt-3")}
                            spellCheck={false}
                          />
                        </section>

                        <section>
                          <h3 className="text-sm font-semibold text-foreground">{t("bots.access")}</h3>
                          <div className="mt-3 grid gap-2 sm:grid-cols-2">
                            {([
                              ["restricted", t("bots.accessRestricted"), t("bots.accessRestrictedHint")],
                              ["full", t("bots.accessFull"), t("bots.accessFullHint")],
                            ] as const).map(([mode, label, hint]) => (
                              <label
                                key={mode}
                                className={cn(
                                  "flex cursor-pointer items-start gap-3 rounded-lg border bg-background p-3 transition hover:bg-muted/30",
                                  draft.accessMode === mode ? "border-primary ring-1 ring-primary" : "border-border",
                                )}
                              >
                                <input
                                  type="radio"
                                  name="bot-access-mode"
                                  value={mode}
                                  checked={draft.accessMode === mode}
                                  disabled={busy === "save"}
                                  onChange={() => patchDraft({ accessMode: mode })}
                                  className="mt-1 h-4 w-4 shrink-0 accent-primary"
                                />
                                <span>
                                  <span className="block text-sm font-medium text-foreground">{label}</span>
                                  <span className="mt-1 block text-xs leading-5 text-muted-foreground">{hint}</span>
                                </span>
                              </label>
                            ))}
                          </div>
                        </section>

                        <section>
                          <label htmlFor="bot-model-preset" className="text-sm font-semibold text-foreground">
                            {t("bots.model")}
                          </label>
                          <select
                            id="bot-model-preset"
                            value={draft.modelPreset ?? ""}
                            disabled={busy === "save"}
                            onChange={(event) => patchDraft({ modelPreset: event.target.value || null })}
                            className={cn(inputClassName, "mt-3")}
                          >
                            <option value="">{t("bots.inheritModel")}</option>
                            {draft.modelPreset && !currentPresetExists ? (
                              <option value={draft.modelPreset}>
                                {t("bots.invalidPreset", { name: draft.modelPreset })}
                              </option>
                            ) : null}
                            {modelPresets.map((preset) => (
                              <option key={preset.name} value={preset.name}>{preset.name}</option>
                            ))}
                          </select>
                          {modelMissing ? (
                            <p className="mt-2 flex items-start gap-2 rounded-md border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-800 dark:text-amber-200">
                              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
                              {t("bots.invalidPresetHint")}
                            </p>
                          ) : null}
                        </section>

                        <section>
                          <div className="flex flex-wrap items-start justify-between gap-3">
                            <div>
                              <h3 className="text-sm font-semibold text-foreground">{t("bots.memory")}</h3>
                              <p className="mt-1 text-xs text-muted-foreground">{t("bots.memoryHint")}</p>
                            </div>
                            <ActionButton
                              compact
                              onClick={openSyncDialog}
                              disabled={!canSync}
                              title={selectedSummary?.has_local_memory ? t("bots.sync") : t("bots.localEmpty")}
                            >
                              <RefreshCw className="h-4 w-4" aria-hidden="true" />
                              {t("bots.sync")}
                            </ActionButton>
                          </div>
                          <div className="mt-3 grid gap-2">
                            <MemorySwitch
                              checked={draft.memory.use_global}
                              label={t("bots.useGlobal")}
                              hint={t("bots.useGlobalHint")}
                              disabled={busy === "save"}
                              onChange={(checked) => patchDraft({
                                memory: { ...draft.memory, use_global: checked },
                              })}
                            />
                            <MemorySwitch
                              checked={draft.memory.contribute_global}
                              label={t("bots.contributeGlobal")}
                              hint={t("bots.contributeGlobalHint")}
                              disabled={busy === "save"}
                              onChange={(checked) => patchDraft({
                                memory: { ...draft.memory, contribute_global: checked },
                              })}
                            />
                            <MemorySwitch
                              checked={draft.memory.enable_local}
                              label={t("bots.localMemory")}
                              hint={t("bots.localMemoryHint")}
                              disabled={busy === "save"}
                              onChange={(checked) => patchDraft({
                                memory: { ...draft.memory, enable_local: checked },
                              })}
                            />
                          </div>
                          {selectedSummary?.has_local_memory ? (
                            <p className="mt-2 text-xs text-emerald-700 dark:text-emerald-300">{t("bots.localAvailable")}</p>
                          ) : (
                            <p className="mt-2 text-xs text-muted-foreground">{t("bots.localEmpty")}</p>
                          )}
                        </section>
                      </div>

                      {formError ? (
                        <p className="mt-4 rounded-md border border-destructive/30 bg-destructive/10 px-3 py-2 text-sm text-destructive" role="alert">
                          {formError}
                        </p>
                      ) : null}
                    </div>

                    <div className="flex flex-wrap items-center justify-between gap-3 border-t border-border bg-background/95 px-4 py-3">
                      <span className={cn("text-xs", dirty ? "text-amber-700 dark:text-amber-300" : "text-muted-foreground")}>
                        {dirty ? t("bots.unsaved") : ""}
                      </span>
                      <div className="flex flex-wrap items-center gap-2">
                        <ActionButton
                          disabled={!dirty || busy === "save"}
                          onClick={handleDiscardEdits}
                        >
                          <Undo2 className="h-4 w-4" aria-hidden="true" />
                          {t("bots.discard")}
                        </ActionButton>
                        <ActionButton
                          tone="primary"
                          disabled={!dirty || busy === "save"}
                          onClick={() => void handleSave()}
                        >
                          {busy === "save" ? <LoadingSpinner /> : <Save className="h-4 w-4" aria-hidden="true" />}
                          {busy === "save"
                            ? t("bots.saving")
                            : draft.id
                              ? t("bots.save")
                              : t("bots.create")}
                        </ActionButton>
                      </div>
                    </div>
                  </>
                )}
              </section>
            </div>
          </div>
        </DialogContent>
      </Dialog>

      <AlertDialog open={pendingAction !== null} onOpenChange={(nextOpen) => !nextOpen && setPendingAction(null)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{t("bots.dirtyTitle")}</AlertDialogTitle>
            <AlertDialogDescription>
              {t(pendingAction?.kind === "duplicate" ? "bots.dirtyDuplicateDescription" : "bots.dirtyDescription")}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>{t("bots.keepEditing")}</AlertDialogCancel>
            <AlertDialogAction
              onClick={confirmDiscard}
              className="bg-destructive text-destructive-foreground hover:bg-destructive/90"
            >
              {t("bots.discardContinue")}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>

      <AlertDialog
        open={deleteOpen}
        onOpenChange={(nextOpen) => {
          if (!nextOpen && busy === "delete") return;
          setDeleteOpen(nextOpen);
        }}
      >
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{t("bots.deleteTitle")}</AlertDialogTitle>
            <AlertDialogDescription>{t("bots.deleteDescription")}</AlertDialogDescription>
          </AlertDialogHeader>
          <label className="flex items-start gap-3 rounded-md border border-border bg-muted/20 p-3">
            <input
              type="checkbox"
              checked={deleteWorkspace}
              disabled={busy === "delete"}
              onChange={(event) => setDeleteWorkspace(event.target.checked)}
              className="mt-1 h-4 w-4 shrink-0 accent-primary"
            />
            <span>
              <span className="block text-sm font-medium text-foreground">{t("bots.deleteWorkspace")}</span>
              <span className="mt-1 block text-xs leading-5 text-muted-foreground">{t("bots.deleteWorkspaceHint")}</span>
            </span>
          </label>
          {deleteError ? (
            <p className="text-sm text-destructive" role="alert">{deleteError}</p>
          ) : null}
          <AlertDialogFooter>
            <AlertDialogCancel disabled={busy === "delete"}>{t("bots.keepEditing")}</AlertDialogCancel>
            <AlertDialogAction
              disabled={busy === "delete"}
              onClick={(event) => {
                event.preventDefault();
                void handleDelete();
              }}
              className="bg-destructive text-destructive-foreground hover:bg-destructive/90"
            >
              {busy === "delete" ? (
                <>
                  <LoadingSpinner className="mr-2" />
                  {t("bots.deleting")}
                </>
              ) : t("bots.confirmDelete")}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>

      <AlertDialog
        open={syncOpen}
        onOpenChange={(nextOpen) => {
          if (!nextOpen && syncRunning) return;
          setSyncOpen(nextOpen);
        }}
      >
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{t("bots.syncTitle")}</AlertDialogTitle>
            <AlertDialogDescription>{t("bots.syncDescription")}</AlertDialogDescription>
          </AlertDialogHeader>

          {!syncResult ? (
            <div className="grid gap-2">
              {([
                ["merge", t("bots.syncMerge"), t("bots.syncMergeHint")],
                ["overwrite", t("bots.syncOverwrite"), t("bots.syncOverwriteHint")],
              ] as const).map(([mode, label, hint]) => (
                <label
                  key={mode}
                  className={cn(
                    "flex cursor-pointer items-start gap-3 rounded-md border bg-background p-3",
                    syncMode === mode ? "border-primary ring-1 ring-primary" : "border-border",
                  )}
                >
                  <input
                    type="radio"
                    name="bot-sync-mode"
                    value={mode}
                    checked={syncMode === mode}
                    disabled={syncRunning}
                    onChange={() => setSyncMode(mode)}
                    className="mt-1 h-4 w-4 shrink-0 accent-primary"
                  />
                  <span>
                    <span className="block text-sm font-medium text-foreground">{label}</span>
                    <span className="mt-1 block text-xs leading-5 text-muted-foreground">{hint}</span>
                  </span>
                </label>
              ))}
            </div>
          ) : null}

          {syncRunning ? (
            <div className="space-y-2" aria-live="polite">
              <div className="flex items-center gap-2 text-sm font-medium text-foreground">
                <LoadingSpinner />
                {t("bots.syncing")}
              </div>
              <div
                role="progressbar"
                aria-valuetext={t("bots.syncing")}
                className="h-2 overflow-hidden rounded-full bg-muted"
              >
                <div className="h-full w-1/2 animate-pulse rounded-full bg-primary motion-reduce:animate-none" />
              </div>
            </div>
          ) : null}

          {syncResult ? (
            <div className="space-y-1 rounded-md border border-emerald-500/30 bg-emerald-500/10 px-3 py-2 text-sm text-emerald-800 dark:text-emerald-200">
              <p className="flex items-center gap-2 font-medium">
                <Check className="h-4 w-4" aria-hidden="true" />
                {t("bots.syncSuccess")}
              </p>
              {syncResult.status ? <p className="text-xs">{t("bots.syncStatus", { status: syncResult.status })}</p> : null}
              {syncResult.summary ? <p className="text-xs">{t("bots.syncSummary", { summary: syncResult.summary })}</p> : null}
              {syncResult.commit_sha ? <p className="text-xs">{t("bots.syncCommit", { commit: syncResult.commit_sha })}</p> : null}
            </div>
          ) : null}

          {syncError ? (
            <p className="text-sm text-destructive" role="alert">{syncError}</p>
          ) : null}

          <AlertDialogFooter>
            <AlertDialogCancel disabled={syncRunning}>
              {t("bots.close")}
            </AlertDialogCancel>
            {!syncResult ? (
              <AlertDialogAction
                disabled={syncRunning}
                onClick={(event) => {
                  event.preventDefault();
                  void handleSync();
                }}
              >
                {syncRunning ? (
                  <>
                    <LoadingSpinner className="mr-2" />
                    {t("bots.syncing")}
                  </>
                ) : t("bots.syncStart")}
              </AlertDialogAction>
            ) : (
              <AlertDialogAction onClick={() => setSyncOpen(false)}>
                {t("bots.close")}
              </AlertDialogAction>
            )}
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </>
  );
}
