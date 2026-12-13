import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { CSSProperties, ReactNode } from "react";
import { createPortal } from "react-dom";
import { useTranslation } from "react-i18next";
import { composerUsageSnapshots, type ComposerUsageSnapshot } from "@/lib/model-request";

import { FilePreviewAvailabilityProvider } from "@/components/FilePreviewAvailabilityContext";
import { FilePreviewPanel } from "@/components/FilePreviewPanel";
import { PreviewPane } from "@/components/PreviewPane";
import { FileActionsProvider } from "@/components/FileActions";
import { createFilePreviewResource } from "@/lib/file-preview-resource";
import { SessionHandleLabel } from "@/components/SessionHandleLabel";
import { PromptNavigator } from "@/components/thread/PromptNavigator";
import { useSessionModelOptions, type ModelOptionsEntries } from "@/hooks/useSessionModelOptions";
import { usePromptHistory } from "@/hooks/usePromptHistory";
import { ModelFallbackNotice } from "@/components/thread/ModelFallbackNotice";
import { SandboxNotice } from "@/components/thread/SandboxNotice";
import { useSandboxNotice } from "@/components/thread/useSandboxNotice";
import { RecoveryNotice } from "@/components/thread/RecoveryNotice";
import { SubagentTasksProvider } from "@/components/thread/SubagentTasks";
import { SubagentTaskDock } from "@/components/thread/SubagentTaskDock";
import { latestSubagentInputKey } from "@/lib/subagent-tasks";
import { SessionInfoPopover } from "@/components/thread/SessionInfoPopover";
import type { ComposerDraft, ComposerDraftStore } from "@/lib/composer-draft";
import { ThreadComposer } from "@/components/thread/ThreadComposer";
import { InteractiveUiActionsContext } from "@/components/markdown-ui/context";
import type { InteractiveUiActions, InteractiveUiRepairRequest } from "@/components/markdown-ui/types";
import { findUiHtmlBlocks, replaceUiHtmlBlock } from "@/components/markdown-ui/static-check";
import { ThreadWelcomeMark } from "@/components/thread/ThreadWelcomeMark";
import { BotWelcomeCard } from "@/components/bots/BotSelector";
import { botT } from "@/components/bots/i18n";
import {
  ComposerUsagePopover,
  type ComposerContextUsage,
  type ComposerRoundUsage,
  type ComposerUsageControl,
} from "@/components/thread/ComposerUsagePopover";
import {
  modelPresetOptionsFromSettings,
  toModelBadgeInfo,
} from "@/components/thread/model-preset";
import { ThreadHeader } from "@/components/thread/ThreadHeader";
import { GoalIsland } from "@/components/thread/GoalIsland";
import { ThreadLoadingSkeleton } from "@/components/thread/ThreadLoadingSkeleton";
import { StreamErrorNotice } from "@/components/thread/StreamErrorNotice";
import { MessageEditor } from "@/components/thread/MessageEditor";
import { useToast } from "@/components/ui/toast";
import { isImageRequestFailure, resolveModelRequestFailureCopy } from "@/lib/model-request-failure";
import { ThreadViewport, type ThreadViewportHandle } from "@/components/thread/ThreadViewport";
import { ExecSessionCommandsContext } from "@/components/thread/activity/exec-session-context";
import { execSessionCommands } from "@/components/thread/activity/exec-session-model";
import { useNanobotStream, type SendAttachment, type SendOptions } from "@/hooks/useNanobotStream";
import { useFilePreviewState, type FilePreviewState, type FilePreviewStore } from "@/hooks/useFilePreviewState";
import {
  ApiError,
  fetchFilePreviewAvailability,
  fetchFilePreview,
  fetchFileReferenceMetadata,
  fetchInstalledCliApps,
  fetchMcpPresets,
  fetchSettings,
  listSlashCommands,
} from "@/lib/api";
import {
  CLI_APPS_CHANGED_EVENT,
  installedCliAppsFromPayload,
  isCliAppsPayload,
} from "@/lib/cli-app-events";
import {
  MCP_PRESETS_CHANGED_EVENT,
  installedMcpPresetsFromPayload,
  isMcpPresetsPayload,
} from "@/lib/mcp-preset-events";
import type { StreamError } from "@/lib/nanobot-client";
import { isLocalAttachment } from "../../../../packages/client-events/attachments";
import type {
  ChatSummary,
  ConversationAttachmentRef,
  FilePreviewPayload,
  FileReferenceMetadata,
  RoundUsage,
  SettingsPayload,
  SessionMemoryPatch,
  SessionMemoryState,
  SlashCommand,
  SkillSummary,
  UIMessage,
  WorkspaceScopePayload,
  WorkspacesPayload,
} from "@/lib/types";
import type { BotSummary } from "@/lib/bots-types";
import type { BotAccessMode, BotSelection, BotSessionFields } from "@/lib/bot-session";
import { projectThreadEvents } from "@/lib/thread-event-projection";
import { projectWebuiThreadMessages } from "@/lib/thread-display-projection";
import { ThreadMessageCache } from "@/lib/thread-message-cache";
import { providerDisplayLabel } from "@/lib/provider-brand";
import { cn } from "@/lib/utils";
import { useFilePreviewResize } from "@/hooks/useFilePreviewResize";
import { hasAnyOverlayMounted } from "@/lib/dom-overlays";
import { composerContextSnapshots } from "@/lib/context-graph";
import { useClient } from "@/providers/ClientProvider";

function latestComposerContextUsage(messages: ComposerUsageSnapshot[]): ComposerContextUsage | null {
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const message = messages[index];
    if (message.compacted) {
      return message.estimatedContextTokens !== undefined
        ? { contextTokens: message.estimatedContextTokens, contextWindowTokens: message.contextWindowTokens, estimated: true }
        : null;
    }
    const contextTokens = message.usage?.context_tokens;
    if (
      typeof contextTokens !== "number"
      || !Number.isFinite(contextTokens)
      || contextTokens < 0
    ) {
      continue;
    }
    return {
      contextTokens,
      ...(typeof message.contextWindowTokens === "number"
        ? { contextWindowTokens: message.contextWindowTokens }
        : {}),
    };
  }
  return null;
}

function recentComposerRoundUsage(messages: ComposerUsageSnapshot[]): ComposerRoundUsage[] {
  const recent: ComposerRoundUsage[] = [];
  const seenTurns = new Set<string>();
  for (let index = messages.length - 1; index >= 0 && recent.length < 8; index -= 1) {
    const message = messages[index];
    if (message.compacted) break;
    const turnKey = message.turnId || message.id;
    if (seenTurns.has(turnKey)) {
      continue;
    }

    const rounds: RoundUsage[] = message.roundUsages ?? [];
    if (!rounds.length) continue;
    seenTurns.add(turnKey);
    for (let roundIndex = rounds.length - 1; roundIndex >= 0; roundIndex -= 1) {
      const round = rounds[roundIndex];
      const inputTokens = round.prompt_tokens;
      if (
        recent.length >= 8
        || typeof inputTokens !== "number"
        || !Number.isFinite(inputTokens)
        || inputTokens <= 0
      ) {
        continue;
      }
      const cachedTokens = round.cached_tokens;
      const generationMs = round.generation_ms;
      recent.push({
        inputTokens,
        ...(typeof cachedTokens === "number" && Number.isFinite(cachedTokens)
          ? { cachedTokens }
          : {}),
        ...(typeof generationMs === "number" && Number.isFinite(generationMs)
          ? { generationMs }
          : {}),
      });
    }
  }
  return recent.reverse();
}

function latestActiveTurnId(messages: UIMessage[], runStartedAt: number | null): string | null {
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const message = messages[index];
    if (message.isStreaming && message.turnId) return message.turnId;
  }
  if (runStartedAt === null) return null;
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const message = messages[index];
    if (
      message.role !== "user"
      && message.turnId
      && message.createdAt >= runStartedAt * 1000
    ) return message.turnId;
  }
  return null;
}

function hasInlineDeliveryError(
  messages: UIMessage[],
  error: StreamError | null,
): boolean {
  if (!error?.turnId) return false;
  return messages.some((message) => (
    message.role === "user"
    && message.turnId === error.turnId
    && message.deliveryStatus === "failed"
    && message.deliveryErrorKind === error.kind
  ));
}

const FILE_PREVIEW_CLOSE_ANIMATION_MS = 320;
const DEFAULT_SESSION_MEMORY_STATE: SessionMemoryState = {
  use_memory: true,
  generate_memory: true,
  started: false,
  contributed: false,
};

function applySessionMemoryPatch(
  state: SessionMemoryState,
  patch: SessionMemoryPatch,
): SessionMemoryState {
  return {
    ...state,
    ...patch,
  };
}

type FilePreviewAvailabilityCacheEntry = {
  available?: boolean;
  promise: Promise<boolean>;
  revision: number;
};

const EMPTY_TITLE_OVERRIDES: Record<string, string> = {};
const EMPTY_DELETED_BOT_IDS: ReadonlySet<string> = new Set();

interface ThreadShellProps {
  session: ChatSummary | null;
  sessions?: ChatSummary[];
  titleOverrides?: Record<string, string>;
  title: string;
  temporary?: boolean;
  temporaryChatIds?: readonly string[];
  temporaryModelOptions?: ModelOptionsEntries;
  onTemporaryModelPresetChange?: (sessionKey: string, preset: string) => void;
  messageCache?: ThreadMessageCache;
  filePreviewStore?: FilePreviewStore;
  draftStore?: ComposerDraftStore;
  temporaryChatEnabled?: boolean;
  onTemporaryChatEnabledChange?: (enabled: boolean) => void;
  onToggleSidebar: () => void;
  onCreateChat?: (
    workspaceScope?: WorkspaceScopePayload | null,
    initialMessage?: string,
    modelPreset?: string | null,
    bot?: BotSelection,
  ) => Promise<string | null>;
  pendingFirstMessage?: PendingFirstMessage & { id: string; chatId: string } | null;
  onPendingFirstMessageConsumed?: (id: string) => void;
  onForkChat?: (
    sourceChatId: string, beforeUserIndex: number, nodeId?: string, includeTarget?: boolean,
  ) => Promise<string | null>;
  onTurnEnd?: () => void;
  theme?: "light" | "dark";
  onToggleTheme?: () => void;
  hideSidebarToggleForHostChrome?: boolean;
  hideSidebarToggle?: boolean;
  hideThemeButton?: boolean;
  hideHeaderTitle?: boolean;
  inlineHandle?: boolean;
  hideHeader?: boolean;
  headerActions?: ReactNode;
  headerPortalTarget?: HTMLElement | null;
  headerActive?: boolean;
  composerPortalTarget?: HTMLElement | null;
  navigationFrame?: HTMLElement | null;
  composerActive?: boolean;
  multiplePanes?: boolean;
  composerInputAriaLabel?: string;
  emptyComposerVariant?: "hero" | "thread";
  workspaceScope?: WorkspaceScopePayload | null;
  workspaceDefaultScope?: WorkspaceScopePayload | null;
  workspaceControls?: WorkspacesPayload["controls"] | null;
  workspaceScopeDisabled?: boolean;
  workspaceError?: string | null;
  onWorkspaceScopeChange?: (scope: WorkspaceScopePayload) => void;
  bots?: readonly BotSummary[];
  defaultBotId?: string;
  createdBot?: BotSummary | null;
  onCreateBot?: () => void;
  draftBot?: BotSelection | null;
  deletedBotIds?: ReadonlySet<string>;
  settingsSnapshot?: SettingsPayload | null;
  settingsLoading?: boolean;
  onOpenModelSettings?: () => void;
  onInspectImagePreset?: (name: string) => void;
  onOpenSandboxSettings?: (target: "sandbox" | "sandbox-launcher") => void;
  skills?: SkillSummary[];
}

interface PendingFirstMessage {
  finish?: (accepted: boolean) => void;
  content: string;
  images?: SendAttachment[];
  options?: SendOptions;
}

interface PendingFirstSend extends PendingFirstMessage {
  draft?: ComposerDraft;
  draftKey: string;
  configuringModel?: boolean;
}

interface InstalledSettingItemsOptions<Payload, Item> {
  requestCount: number;
  getToken: () => string;
  eventName: string;
  fetchPayload: (token: string) => Promise<Payload>;
  isPayload: (value: unknown) => value is Payload;
  selectItems: (payload: Payload) => Item[];
}

function useInstalledSettingItems<Payload, Item>({
  requestCount,
  getToken,
  eventName,
  fetchPayload,
  isPayload,
  selectItems,
}: InstalledSettingItemsOptions<Payload, Item>): Item[] {
  const [items, setItems] = useState<Item[]>([]);
  const loadedRef = useRef(false);
  const pendingRef = useRef<Promise<Payload> | null>(null);

  useEffect(() => {
    let cancelled = false;
    let refreshQueued = false;
    let refreshAfterFlight = false;
    let refreshing = false;
    let payloadVersion = 0;
    const refresh = async (): Promise<void> => {
      if (refreshing) return;
      refreshing = true;
      const version = payloadVersion;
      const pending = pendingRef.current ?? fetchPayload(getToken());
      pendingRef.current = pending;
      try {
        const payload = await pending;
        if (!cancelled && version === payloadVersion) {
          loadedRef.current = true;
          setItems(selectItems(payload));
        }
      } catch {
        // Keep the last successful catalog during transient refresh failures.
      } finally {
        if (pendingRef.current === pending) pendingRef.current = null;
        refreshing = false;
        if (refreshAfterFlight && !cancelled) {
          refreshAfterFlight = false;
          void refresh();
        }
      }
    };
    const queueRefresh = () => {
      if (!requestCount || document.visibilityState === "hidden" || refreshQueued) return;
      refreshQueued = true;
      queueMicrotask(() => {
        refreshQueued = false;
        if (!cancelled) void refresh();
      });
    };
    if (requestCount && !loadedRef.current) void refresh();

    const refreshOnChanged = (event: Event) => {
      const payload = (event as CustomEvent<unknown>).detail;
      if (isPayload(payload)) {
        payloadVersion += 1;
        loadedRef.current = true;
        setItems(selectItems(payload));
        return;
      }
      if (refreshing) {
        refreshAfterFlight = true;
        return;
      }
      queueRefresh();
    };

    window.addEventListener(eventName, refreshOnChanged);
    return () => {
      cancelled = true;
      window.removeEventListener(eventName, refreshOnChanged);
    };
  }, [requestCount, eventName, fetchPayload, getToken, isPayload, selectItems]);

  return items;
}

export function ThreadShell({
  session,
  sessions = [],
  titleOverrides = EMPTY_TITLE_OVERRIDES,
  title,
  temporary = false,
  temporaryChatIds = [],
  temporaryModelOptions,
  onTemporaryModelPresetChange,
  messageCache,
  filePreviewStore,
  draftStore,
  temporaryChatEnabled = false,
  onTemporaryChatEnabledChange,
  onToggleSidebar,
  onCreateChat,
  pendingFirstMessage = null,
  onPendingFirstMessageConsumed,
  onForkChat,
  onTurnEnd,
  theme = "light",
  onToggleTheme = () => {},
  hideSidebarToggleForHostChrome = false,
  hideSidebarToggle = false,
  hideThemeButton = false,
  hideHeaderTitle = false,
  inlineHandle = false,
  hideHeader = false,
  headerActions,
  headerPortalTarget,
  headerActive = true,
  composerPortalTarget,
  navigationFrame,
  composerActive = true,
  multiplePanes = false,
  composerInputAriaLabel,
  emptyComposerVariant = "hero",
  workspaceScope = null,
  workspaceScopeDisabled = false,
  onWorkspaceScopeChange,
  bots = [],
  defaultBotId = "default",
  createdBot = null,
  onCreateBot,
  draftBot = null,
  deletedBotIds = EMPTY_DELETED_BOT_IDS,
  settingsSnapshot = null,
  settingsLoading = false,
  onOpenModelSettings,
  onInspectImagePreset,
  onOpenSandboxSettings,
  skills = [],
}: ThreadShellProps) {
  const { t, i18n } = useTranslation();
  const showToast = useToast();
  const chatId = session?.chatId ?? null;
  const historyKey = temporary ? null : session?.key ?? null;
  const [messageEditor, setMessageEditor] = useState<{
    chatId: string;
    message: UIMessage;
    nodeId: string;
    expectedRevision: number;
    attachmentRefs: ConversationAttachmentRef[];
  } | null>(null);
  const [messageOperationChatId, setMessageOperationChatId] = useState<string | null>(null);
  const activeMessageEditor = messageEditor?.chatId === chatId ? messageEditor : null;
  const [visibleWindow, setVisibleWindow] = useState<{ key: string | null; turnIds: string[]; hasMessages: boolean } | null>(null);
  const reportVisibleMessages = useCallback((messages: UIMessage[]) => {
    // Saved results attach to turns, so only the rendered user turns matter here.
    const turnIds = [...new Set(messages.flatMap((message) => (
      message.role === "user" && message.turnId ? [message.turnId] : []
    )))];
    setVisibleWindow((current) => current?.key === historyKey && current.hasMessages === (messages.length > 0)
      && current.turnIds.length === turnIds.length
      && current.turnIds.every((turnId, index) => turnId === turnIds[index])
      ? current : { key: historyKey, turnIds, hasMessages: messages.length > 0 });
  }, [historyKey]);
  const previewSessionKey = session?.key ?? null;
  const hasSession = session !== null;
  const botSession = session as (ChatSummary & BotSessionFields) | null;
  const sessionBotId = typeof botSession?.botId === "string" && botSession.botId.trim()
    ? botSession.botId.trim()
    : null;
  const botLocked = botSession
    ? (botSession.botLocked ?? botSession.projectLocked ?? true)
    : false;
  const sourceChannel = botSession?.sourceChannel?.trim() || null;
  const deletedBotSession = botSession?.botDeleted === true
    || (botLocked && sessionBotId !== null && deletedBotIds.has(sessionBotId));
  const externalReadOnlySession = botSession?.readOnly === true
    && sourceChannel !== null
    && sourceChannel !== "websocket";
  const readOnly = botSession?.readOnly === true || deletedBotSession;
  const readOnlyReason = deletedBotSession
    ? "deletedBot"
    : externalReadOnlySession
      ? "external"
      : readOnly
        ? "generic"
        : null;
  const [botOverride, setBotOverride] = useState<{
    botId: string;
    accessMode?: BotAccessMode;
  } | null>(null);
  const selectedBotId = botOverride?.botId
    ?? (!session ? draftBot?.botId : null)
    ?? sessionBotId
    ?? defaultBotId;
  const selectedBot = bots.find((bot) => bot.id === selectedBotId)
    ?? (createdBot?.id === selectedBotId ? createdBot : null);
  const selectedBotUnavailable = !botLocked
    && selectedBotId !== defaultBotId
    && (!selectedBot || Boolean(selectedBot.deleted_at) || deletedBotIds.has(selectedBotId));
  const selectedBotAccessMode = botOverride?.accessMode
    ?? (session ? workspaceScope?.access_mode : draftBot?.accessMode ?? selectedBot?.access_mode)
    ?? "restricted";
  useEffect(() => {
    setBotOverride(null);
  }, [session?.key]);
  useEffect(() => {
    if (hasSession) return;
    setBotOverride(draftBot
      ? { botId: draftBot.botId, accessMode: draftBot.accessMode }
      : null);
  }, [draftBot?.accessMode, draftBot?.botId, hasSession]);
  useEffect(() => {
    if (!botLocked || !sessionBotId) return;
    setBotOverride((current) => (
      current && current.botId !== sessionBotId ? null : current
    ));
  }, [botLocked, sessionBotId]);
  const mentionSessions = useMemo(
    () => sessions.filter((candidate) => candidate.key !== historyKey).map((candidate) => {
      const renamedTitle = titleOverrides[candidate.key]?.trim();
      return renamedTitle ? { ...candidate, title: renamedTitle } : candidate;
    }),
    [historyKey, sessions, titleOverrides],
  );
  const { client, getToken, ingressLimits, modelName, token, webuiCapabilities } = useClient();
  const [online, setOnline] = useState(client.status === "open");
  useEffect(() => client.onStatus((status) => setOnline(status === "open")), [client]);
  useEffect(() => {
    if (!readOnly) return;
    setMessageEditor(null);
    if (chatId) client.cancelAutoAttach(chatId);
  }, [chatId, client, readOnly]);
  const selectBot = useCallback((bot: BotSummary) => {
    const accessMode = bot.access_mode;
    setBotOverride({ botId: bot.id, accessMode });
    if (session && chatId && !botLocked) {
      client.setBot(chatId, bot.id, accessMode);
    }
  }, [botLocked, chatId, client, session]);
  useEffect(() => {
    if (!createdBot) return;
    if (!botLocked) selectBot(createdBot);
  }, [botLocked, createdBot, selectBot]);
  const botAccessScope = useMemo<WorkspaceScopePayload | null>(() => {
    if (session && (botLocked || !botOverride)) return workspaceScope;
    if (!selectedBot) return workspaceScope;
    return {
      ...(workspaceScope ?? { project_path: "" }),
      access_mode: selectedBotAccessMode,
      restrict_to_workspace: selectedBotAccessMode === "restricted",
    };
  }, [botLocked, botOverride, selectedBot, selectedBotAccessMode, session, workspaceScope]);
  const changeWorkspaceAccess = useCallback((scope: WorkspaceScopePayload) => {
    if (!selectedBot) {
      onWorkspaceScopeChange?.(scope);
      return;
    }
    if (!botLocked) setBotOverride({ botId: selectedBot.id, accessMode: scope.access_mode });
    if (session && chatId) {
      client.setBot(chatId, selectedBot.id, scope.access_mode);
    }
  }, [botLocked, chatId, client, onWorkspaceScopeChange, selectedBot, session]);
  const cancelGoal = useCallback(async () => {
    if (!chatId || client.status !== "open") throw new Error(t("thread.composer.cancelGoalOffline"));
    await client.sendSystemCommand(chatId, "/cancel_goal").catch(() => {
      throw new Error(t("thread.composer.cancelGoalFailed"));
    });
    const remainingGoal = client.getGoalState(chatId);
    if (remainingGoal?.active || remainingGoal?.status === "blocked") {
      throw new Error(t("thread.composer.cancelGoalFailed"));
    }
  }, [chatId, client, t]);
  const [booting, setBooting] = useState(false);
  const [slashCommands, setSlashCommands] = useState<SlashCommand[]>([]);
  const [mentionCatalogRequestCount, setMentionCatalogRequestCount] = useState(0);
  const requestMentionCatalogs = useCallback(() => setMentionCatalogRequestCount((count) => count + 1), []);
  const cliApps = useInstalledSettingItems({
    requestCount: mentionCatalogRequestCount,
    getToken,
    eventName: CLI_APPS_CHANGED_EVENT,
    fetchPayload: fetchInstalledCliApps,
    isPayload: isCliAppsPayload,
    selectItems: installedCliAppsFromPayload,
  });
  const mcpPresets = useInstalledSettingItems({
    requestCount: mentionCatalogRequestCount,
    getToken,
    eventName: MCP_PRESETS_CHANGED_EVENT,
    fetchPayload: fetchMcpPresets,
    isPayload: isMcpPresetsPayload,
    selectItems: installedMcpPresetsFromPayload,
  });
  const [settings, setSettings] = useState<SettingsPayload | null>(settingsSnapshot);
  const [modelFallback, setModelFallback] = useState<{
    chatId: string;
    model: string;
    reauthProvider?: string;
    dismissed: boolean;
  } | null>(null);
  const sandboxNotice = useSandboxNotice(client, chatId, webuiCapabilities.includes("webui.sandbox-settings.v1"));
  const [submittedViewportTurn, setSubmittedViewportTurn] = useState<{ chatId: string; turnId: string } | null>(null);
  const { state: previewState, openFile, resolveFile, selectTab, closeTab, close: closePreview, setWidth: setFilePreviewWidth } =
    useFilePreviewState(previewSessionKey, filePreviewStore);
  const [contextSidebarOpen, setContextSidebarOpen] = useState(false);
  useLayoutEffect(() => {
    if (multiplePanes || !previewSessionKey) setContextSidebarOpen(false);
  }, [multiplePanes, previewSessionKey]);
  const [sidebarEnterWidth, setSidebarEnterWidth] = useState(0);
  const [contextSidebarHost, setContextSidebarHost] = useState<HTMLElement | null>(null);
  const contextSidebarRef = useRef<HTMLElement>(null);
  const setSidebarHost = useCallback((node: HTMLElement | null) => { shellRef.current = node; setContextSidebarHost(node); }, []);
  const [closingPreview, setClosingPreview] = useState<{ key: string; state: FilePreviewState } | null>(null);
  const filePreviewClosing = closingPreview?.key === previewSessionKey;
  const visiblePreview = filePreviewClosing ? closingPreview.state : previewState;
  const activePreview = contextSidebarOpen ? undefined : visiblePreview.tabs.find((tab) => tab.id === visiblePreview.activeId);
  const previewOpen = Boolean(activePreview);
  const sidebarOpen = previewOpen || contextSidebarOpen;
  const [localComposerHost, setLocalComposerHost] = useState<HTMLDivElement | null>(null);
  const [composerMount] = useState(() => document.createElement("div"));
  const inlineComposer = composerPortalTarget === undefined || (sidebarOpen && composerActive);
  const composerDestination = inlineComposer ? localComposerHost : composerPortalTarget;
  useLayoutEffect(() => {
    // The inline host ref arrives on the next render. Keep the focused input
    // attached until that destination is ready.
    if (!composerDestination) { if (!inlineComposer) composerMount.remove(); return; }
    if (composerMount.parentElement === composerDestination) return;
    // Move the host, not the React subtree, to preserve the input and its draft.
    const focused = document.activeElement instanceof HTMLElement && composerMount.contains(document.activeElement)
      ? document.activeElement : null;
    const selection = document.getSelection();
    const range = focused && selection?.rangeCount && composerMount.contains(selection.getRangeAt(0).commonAncestorContainer)
      ? selection.getRangeAt(0).cloneRange() : null;
    composerDestination.appendChild(composerMount);
    focused?.focus({ preventScroll: true });
    if (range && selection) { selection.removeAllRanges(); selection.addRange(range); }
  }, [composerDestination, composerMount, inlineComposer]);
  useLayoutEffect(() => () => composerMount.remove(), [composerMount]);
  const draftKey = session?.key ?? (temporaryChatEnabled ? "new:temporary" : "new:chat");
  const persistDraft = session ? !temporary : !temporaryChatEnabled;
  const [memoryOverride, setMemoryOverride] = useState<{
    key: string;
    state: SessionMemoryState;
  } | null>(null);
  const memoryMutationVersionRef = useRef(0);
  useEffect(() => {
    memoryMutationVersionRef.current += 1;
    setMemoryOverride(null);
  }, [draftKey]);
  const [quote, setQuote] = useState<{ key: string; text: string | null } | null>(null);
  const quotedContext = quote?.key === draftKey
    ? quote.text
    : draftStore?.get(draftKey, persistDraft)?.quotedContext ?? null;
  const setQuotedContext = useCallback((text: string | null) => {
    setQuote({ key: draftKey, text });
  }, [draftKey]);
  const [composerFocusSignal, setComposerFocusSignal] = useState(0);
  const shellRef = useRef<HTMLElement | null>(null);
  const { width: filePreviewWidth, panelRef: previewPanelRef, startResize: handleFilePreviewResizeStart, cancelResize: cancelPreviewResize } = useFilePreviewResize(
    shellRef, previewOpen, previewState.width, setFilePreviewWidth,
  );
  const [composerSurface, setComposerSurface] = useState<HTMLDivElement | null>(null);
  const alignSidebar = useCallback(() => {
    if (!sidebarOpen || !inlineComposer || !contextSidebarHost || !composerSurface) return;
    // Metadata can wrap below the input card. The viewport also reports grid
    // movement, which changes the surface's position without resizing it.
    const inset = contextSidebarHost.getBoundingClientRect().bottom - composerSurface.getBoundingClientRect().bottom;
    contextSidebarHost.style.setProperty("--sidebar-bottom-inset", `${Math.max(0, inset)}px`);
  }, [contextSidebarHost, composerSurface, sidebarOpen, inlineComposer]);
  useLayoutEffect(() => {
    if (!sidebarOpen || !inlineComposer || !contextSidebarHost || !composerSurface) return;
    alignSidebar();
    const observer = new ResizeObserver(alignSidebar);
    observer.observe(contextSidebarHost);
    observer.observe(composerMount);
    observer.observe(composerSurface);
    return () => observer.disconnect();
  }, [alignSidebar, contextSidebarHost, sidebarOpen, inlineComposer, composerDestination, composerMount, composerSurface]);
  const filePreviewCloseTimerRef = useRef<number | null>(null);
  const pendingFirstRef = useRef<PendingFirstSend | null>(null);
  const [restoredFirstDraft, setRestoredFirstDraft] = useState<{ chatId: string; revision: number; error: string } | null>(null);
  const [pendingFirstTarget, setPendingFirstTarget] = useState<{
    chatId: string;
    modelPreset: string | null;
  } | null>(null);
  const consumedPendingFirstMessageIdRef = useRef<string | null>(null);
  const viewportRef = useRef<ThreadViewportHandle | null>(null);
  const activeViewportTurnByChatIdRef = useRef<Map<string, string>>(new Map());
  const knownTemporaryChatIdsRef = useRef(new Set<string>());
  const localMessageCacheRef = useRef(new ThreadMessageCache(
    (key) => knownTemporaryChatIdsRef.current.has(key),
  ));
  const messageCacheRef = useRef(messageCache ?? localMessageCacheRef.current);
  messageCacheRef.current = messageCache ?? localMessageCacheRef.current;
  const sessionKeyByChatIdRef = useRef<Map<string, string>>(new Map());
  const handleTurnEnd = useCallback(() => {
    if (chatId) activeViewportTurnByChatIdRef.current.delete(chatId);
    onTurnEnd?.();
  }, [chatId, onTurnEnd]);
  const {
    messages,
    execSourceMessages,
    modelRequests,
    messagesKey,
    messagesReady,
    isStreaming,
    pendingAttachmentSend,
    runStartedAt,
    retryStatus,
    goalState,
    sessionMemory: attachedSessionMemory,
    recoveryState,
    continueRecovery,
    dismissRecovery,
    send,
    transcribeAudio,
    stop,
    history: {
      loading,
      error: historyError,
      loadingOlder,
      olderError,
      hasMoreBefore,
      userMessageOffset,
      hasPendingToolCalls,
      completedTurnIds,
      activeTurnId: historyActiveTurnId,
      version: historyVersion,
      forkBoundaryMessageCount,
    },
    refreshHistory,
    patchMessage,
    loadOlder,
    loadTraceDetails: loadBodyTraceDetails,
    conversationPathRevision,
    conversationPathNodes,
    selectConversationVersion,
    editUserMessage,
    editAssistantMessage,
    retryAssistantMessage,
    streamError,
    dismissStreamError,
  } = useNanobotStream(
    chatId, undefined, false, handleTurnEnd, undefined, undefined,
    { key: historyKey, cache: messageCacheRef.current, temporary, readOnly },
  );
  const displayMessages = useMemo(() => projectWebuiThreadMessages(messages), [messages]);
  const authoritySessionMemory = session?.sessionMemory ?? attachedSessionMemory ?? DEFAULT_SESSION_MEMORY_STATE;
  const memorySettings = memoryOverride?.key === draftKey
    ? memoryOverride.state
    : authoritySessionMemory;
  const firstMessageSending = !memorySettings.started && displayMessages.some((message) => (
    message.role === "user" && message.deliveryStatus === "sending"
  ));
  const memoryUsePending = firstMessageSending || (!session && booting);
  const initialHistoryLoading = loading;
  const handleMemorySettingsChange = useCallback((patch: SessionMemoryPatch) => {
    if (Object.keys(patch).length === 0) return;
    if (!chatId || temporary) {
      setMemoryOverride({
        key: draftKey,
        state: applySessionMemoryPatch(memorySettings, patch),
      });
      return;
    }
    const version = ++memoryMutationVersionRef.current;
    const requestKey = draftKey;
    void client.requestMutation<{ session_memory: SessionMemoryState }>(
      "session.memory",
      { chat_id: chatId, session_memory: patch },
    ).then((response) => {
      if (version !== memoryMutationVersionRef.current) return;
      setMemoryOverride({ key: requestKey, state: response.session_memory });
    }).catch(() => {
      if (version !== memoryMutationVersionRef.current) return;
      setMemoryOverride(null);
      showToast?.({
        message: t("thread.composer.memory.saveFailed", {
          defaultValue: "Could not save memory settings. Refresh and try again.",
        }),
        tone: "error",
      });
      client.attach(chatId);
    });
  }, [chatId, client, draftKey, memorySettings, showToast, t, temporary]);
  useEffect(() => {
    if (!session?.sessionMemory) return;
    setMemoryOverride((current) => current?.key === session.key ? null : current);
  }, [session?.key, session?.sessionMemory]);
  const showTemporaryChatControl =
    !hideHeader && !session && !loading && !!onTemporaryChatEnabledChange;
  const promptNavigation = usePromptHistory(historyKey, historyVersion, displayMessages);
  const sessionCommands = useMemo(
    () => messagesReady ? execSessionCommands(execSourceMessages ?? [], promptNavigation.window?.messages ?? []) : new Map<string, string>(),
    [execSourceMessages, messagesReady, promptNavigation.window?.messages],
  );
  const expandNavigationTraceDetail = promptNavigation.expandTraceDetail;
  useEffect(() => {
    if (!chatId || !messagesReady) return;
    messageCacheRef.current.setLoadedMessages(chatId, promptNavigation.window
      ? [displayMessages, promptNavigation.window.messages] : [displayMessages]);
  }, [chatId, messagesReady, displayMessages, promptNavigation.window]);
  useEffect(() => {
    const cache = messageCacheRef.current;
    return () => { if (chatId) cache.deleteLoadedMessages(chatId); };
  }, [chatId]);

  const loadTraceDetails = useCallback(async (refs: string[]) => {
    const details = await loadBodyTraceDetails(refs);
    for (const detail of details) {
      const projected = projectThreadEvents(detail.events);
      expandNavigationTraceDetail(detail.ref, projected);
    }
  }, [expandNavigationTraceDetail, loadBodyTraceDetails]);

  useEffect(() => {
    if (chatId && historyKey) sessionKeyByChatIdRef.current.set(chatId, historyKey);
  }, [chatId, historyKey]);

  useEffect(() => {
    cancelPreviewResize();
    if (filePreviewCloseTimerRef.current !== null) {
      window.clearTimeout(filePreviewCloseTimerRef.current);
      filePreviewCloseTimerRef.current = null;
    }
    setClosingPreview(null);
    setSubmittedViewportTurn(null);
  }, [cancelPreviewResize, previewSessionKey]);

  useEffect(() => {
    const retained = new Set(temporaryChatIds);
    for (const chatId of retained) knownTemporaryChatIdsRef.current.add(chatId);
    for (const cachedChatId of knownTemporaryChatIdsRef.current) {
      if (!retained.has(cachedChatId)) {
        // Shared caches are retained/pruned by the app, not by individual panes.
        if (!messageCache) messageCacheRef.current.delete(cachedChatId);
        activeViewportTurnByChatIdRef.current.delete(cachedChatId);
        knownTemporaryChatIdsRef.current.delete(cachedChatId);
      }
    }
  }, [messageCache, temporaryChatIds]);

  const handleQuoteSelection = useCallback((text: string) => {
    setQuotedContext(text);
    setComposerFocusSignal((value) => value + 1);
  }, [setQuotedContext]);

  useEffect(() => {
    return () => {
      if (filePreviewCloseTimerRef.current !== null) {
        window.clearTimeout(filePreviewCloseTimerRef.current);
      }
    };
  }, []);

  const hasAppMentions = displayMessages.some((message) => message.cliApps?.length || message.mcpPresets?.length);
  useEffect(() => {
    if (hasAppMentions) requestMentionCatalogs();
  }, [hasAppMentions, requestMentionCatalogs]);
  const usageSnapshots = useMemo(
    () => messagesReady ? composerUsageSnapshots(messages, modelRequests) : [], [messages, modelRequests, messagesReady],
  );
  const composerContextUsage = useMemo(
    () => latestComposerContextUsage(usageSnapshots),
    [usageSnapshots],
  );
  const composerRoundUsage = useMemo(
    () => recentComposerRoundUsage(usageSnapshots),
    [usageSnapshots],
  );
  const contextGraphSnapshots = useMemo(
    () => messagesReady ? composerContextSnapshots(messages, modelRequests) : [], [messages, modelRequests, messagesReady],
  );
  const currentGoalState = messagesReady ? goalState : undefined;
  // Recovery decisions gate queued input, not the ledger-owned run state.
  const recoveryNeedsDecision = recoveryState?.status === "awaiting_user"
    || recoveryState?.status === "failed";
  const currentRunStartedAt = messagesReady ? runStartedAt : null;
  const turnActive = messagesReady && isStreaming;
  const restoredViewportTurnId = useMemo(
    () => turnActive ? latestActiveTurnId(displayMessages, currentRunStartedAt) : null,
    [currentRunStartedAt, displayMessages, turnActive],
  );
  const rememberedViewportTurnId = chatId
    ? activeViewportTurnByChatIdRef.current.get(chatId) ?? null
    : null;
  const canonicalRunTurnId = chatId && messagesReady && turnActive
    ? client.getRunTurnId(chatId)
    : null;
  const viewportTurnId = messagesReady && turnActive
    ? canonicalRunTurnId
      ?? rememberedViewportTurnId
      ?? historyActiveTurnId
      ?? restoredViewportTurnId
    : null;
  const submittedViewportTurnId = submittedViewportTurn?.chatId === chatId
    ? submittedViewportTurn.turnId : null;
  useEffect(() => {
    if (!chatId || !messagesReady || turnActive) return;
    activeViewportTurnByChatIdRef.current.delete(chatId);
  }, [chatId, messagesReady, turnActive]);
  const filePreviewAvailabilityCache = useMemo(
    () => new Map<string, FilePreviewAvailabilityCacheEntry>(),
    [previewSessionKey],
  );
  const filePreviewAvailabilityRevision = displayMessages.length;
  const resolveFilePreviewAvailability = useCallback((path: string) => {
    if (!previewSessionKey) return Promise.resolve(false);
    const cached = filePreviewAvailabilityCache.get(path);
    if (
      cached
      && (cached.available !== false || cached.revision === filePreviewAvailabilityRevision)
    ) {
      return cached.promise;
    }
    const request = temporary
      ? client.requestMutation<{ available: boolean }>("temporary_chat.file_preview", {
          chat_id: chatId, path, probe: true,
        }).then((result) => result.available)
      : fetchFilePreviewAvailability(getToken(), previewSessionKey, path);
    const pending = request.catch(
      (error: unknown) => {
        if (error instanceof ApiError) {
          if (error.status === 404 && /API route not found/i.test(error.message)) {
            return true;
          }
          if ([400, 403, 404, 413, 415].includes(error.status)) return false;
        }
        return false;
      },
    );
    const entry: FilePreviewAvailabilityCacheEntry = {
      promise: pending,
      revision: filePreviewAvailabilityRevision,
    };
    filePreviewAvailabilityCache.set(path, entry);
    void pending.then((available) => {
      if (filePreviewAvailabilityCache.get(path) === entry) {
        entry.available = available;
      }
    });
    return pending;
  }, [
    filePreviewAvailabilityCache,
    filePreviewAvailabilityRevision,
    getToken,
    previewSessionKey,
    temporary,
    client,
    chatId,
  ]);

  const showHeroComposer = displayMessages.length === 0 && !initialHistoryLoading;
  const composerVariant = showHeroComposer ? emptyComposerVariant : "thread";
  const sessionModelPreset = session?.modelPreset?.trim() || null;
  const botModelPreset = selectedBot && !selectedBot.default_model_missing
    ? selectedBot.default_model_preset?.trim() || null
    : null;
  const [localModelPreset, setLocalModelPreset] = useState<string | null>(null);
  useEffect(() => {
    setLocalModelPreset(null);
  }, [session?.key, sessionModelPreset]);
  const configuredPresetNames = useMemo(
    () => new Set(settings?.model_presets.map((preset) => preset.name) ?? []),
    [settings],
  );
  const activeModelPreset = (
    (localModelPreset && (!settings || configuredPresetNames.has(localModelPreset))
      ? localModelPreset
      : null)
    || (sessionModelPreset && (!settings || configuredPresetNames.has(sessionModelPreset))
      ? sessionModelPreset
      : null)
    || (botModelPreset && (!settings || configuredPresetNames.has(botModelPreset))
      ? botModelPreset
      : null)
    || settings?.agent.model_preset
    || "default"
  );
  const imageInputBlocked = settings?.image_fallback_configured === false
    && settings.model_presets.find((preset) => preset.name === activeModelPreset)?.supports_images === false;
  const inspectImagePreset = useMemo(() => onInspectImagePreset
    ? () => onInspectImagePreset(activeModelPreset)
    : onOpenModelSettings, [activeModelPreset, onInspectImagePreset, onOpenModelSettings]);
  const imageRequestError = streamError?.kind === "model_request_failed" && isImageRequestFailure(streamError.errorKind)
    ? streamError
    : null;
  useEffect(() => {
    if (!imageRequestError) return;
    showToast?.({
      message: resolveModelRequestFailureCopy(imageRequestError, t).title,
      tone: "error",
      dedupeKey: `image-request-failed:${imageRequestError.chatId}`,
      action: inspectImagePreset ? { label: t("settings.models.viewPreset"), run: inspectImagePreset } : undefined,
    });
    dismissStreamError();
  }, [dismissStreamError, imageRequestError, inspectImagePreset, showToast, t]);
  useEffect(() => {
    setModelFallback(null);
    if (!chatId || readOnly) return;
    return client.onChat(chatId, (event) => {
      if (event.event !== "turn_model_updated") return;
      if (event.fallback !== true) {
        // The next turn starts with its configured model, not the previous fallback.
        setModelFallback(null);
        return;
      }
      const model = event.model_name.trim();
      if (!model) return;
      const reauthProvider = typeof event.reauth_provider === "string"
        ? event.reauth_provider.trim() || undefined : undefined;
      // A tool loop may report the same fallback repeatedly. Closing the notice
      // lasts until the next turn/model change, without changing the actual preset.
      setModelFallback((current) => {
        if (current?.chatId === chatId && current.model === model) {
          // An explicit auth rejection is actionable even after dismissing a
          // generic fallback. A circuit-skipped call must not erase that reason.
          return reauthProvider && reauthProvider !== current.reauthProvider
            ? { ...current, reauthProvider, dismissed: false } : current;
        }
        return { chatId, model, reauthProvider, dismissed: false };
      });
    });
  }, [activeModelPreset, chatId, client, readOnly]);
  const [modelMenuOpen, setModelMenuOpen] = useState(false);
  const { data: modelOptionsData, select: selectModelOptions, reset: resetModelOptions,
    sendValue: selectedModelOptions, moveToSession: moveModelOptionsToSession } = useSessionModelOptions({
    sessionKey: session?.key ?? null, preset: activeModelPreset, settings,
    open: modelMenuOpen, temporary, temporaryEntries: temporaryModelOptions,
    storedValue: session?.modelOptions,
  });
  const handleModelPresetChange = useCallback((name: string) => {
    resetModelOptions(name);
    setLocalModelPreset(name);
    // Keep the temporary summary on the chosen preset so returning restores these options.
    if (temporary && session) onTemporaryModelPresetChange?.(session.key, name);
    if (chatId) {
      void client.sendSystemCommand(chatId, `/model ${name}`).catch(() => {});
    }
  }, [chatId, client, onTemporaryModelPresetChange, resetModelOptions, session, temporary]);
  const modelPresetOptions = useMemo(
    () => modelPresetOptionsFromSettings(settings),
    [settings],
  );
  const availableSlashCommands = useMemo(
    () => temporary
      ? slashCommands.filter(({ command }) => command === "/model" || command === "/stop")
      : slashCommands,
    [slashCommands, temporary],
  );
  const modelBadge = useMemo(
    () => toModelBadgeInfo(modelName, settings, activeModelPreset),
    [activeModelPreset, modelName, settings],
  );
  const modelBadgeLabel = modelBadge.needsSetup
    ? t("thread.composer.chooseAI", { defaultValue: "Choose your AI" })
    : modelBadge.label;
  const withWorkspaceScope = useCallback(
    (options?: SendOptions): SendOptions | undefined => {
      const modelOptions = selectedModelOptions();
      const messageWorkspaceScope = selectedBot ? null : workspaceScope;
      if (!messageWorkspaceScope && !modelOptions) return options;
      return {
        ...(options ?? {}),
        ...(messageWorkspaceScope ? { workspaceScope: messageWorkspaceScope } : {}),
        ...(modelOptions ? { modelOptions } : {}),
      };
    },
    [selectedBot, selectedModelOptions, workspaceScope],
  );

  const refreshModelSettings = useCallback(async () => {
    try {
      setSettings(await fetchSettings(getToken()));
    } catch {
      if (!settingsSnapshot) setSettings(null);
    }
  }, [getToken, settingsSnapshot]);

  useEffect(() => {
    if (settingsSnapshot) {
      setSettings(settingsSnapshot);
      return;
    }
    if (!settingsLoading) void refreshModelSettings();
  }, [refreshModelSettings, settingsLoading, settingsSnapshot]);

  useEffect(() => {
    return client.onRuntimeModelUpdate(() => {
      void refreshModelSettings();
    });
  }, [client, refreshModelSettings]);

  const lastRunTurnId = chatId ? client.getRunTurnId(chatId) : null;
  const completedRunTurnId = chatId && lastRunTurnId && client.isRunCompleted(chatId, lastRunTurnId)
    ? lastRunTurnId : null;
  const queueCompletedTurnIds = useMemo(() => {
    const canonical = hasPendingToolCalls ? [] : completedTurnIds;
    // Live terminal facts can release the queue before the history refresh finishes.
    return completedRunTurnId && !canonical.includes(completedRunTurnId)
      ? [...canonical, completedRunTurnId] : canonical;
  }, [completedTurnIds, completedRunTurnId, hasPendingToolCalls]);

  useEffect(() => {
    if (!historyKey || !chatId) return;
    return client.onSessionUpdate((updatedChatId, scope) => {
      if (updatedChatId !== chatId) return;
      if (scope === "metadata") return;
      // A turn-end thread refresh can arrive while the viewport is easing the
      // final layout change. User-driven scrolling already disables following,
      // so keep an active programmatic follow alive across canonical hydration.
      refreshHistory();
    });
  }, [chatId, client, historyKey, refreshHistory]);

  const wasPageHiddenRef = useRef(document.visibilityState === "hidden");
  useEffect(() => {
    const refreshOnReturn = () => {
      if (document.visibilityState === "hidden") {
        wasPageHiddenRef.current = true;
        return;
      }
      if (!wasPageHiddenRef.current) return;
      wasPageHiddenRef.current = false;
      if (!historyKey || !chatId || client.status !== "open" || loading) return;
      if (
        !turnActive
        && !hasPendingToolCalls
        && !client.hasUnsettledRun(chatId)
        && !historyError
      ) {
        return;
      }
      refreshHistory();
    };
    document.addEventListener("visibilitychange", refreshOnReturn);
    return () => document.removeEventListener("visibilitychange", refreshOnReturn);
  }, [
    chatId,
    client,
    hasPendingToolCalls,
    historyKey,
    historyError,
    loading,
    refreshHistory,
    turnActive,
  ]);

  useEffect(() => {
    let refreshOnNextOpen = client.status !== "open";
    return client.onStatus((status) => {
      if (status !== "open") {
        refreshOnNextOpen = true;
        return;
      }
      if (refreshOnNextOpen) refreshHistory();
      refreshOnNextOpen = false;
    });
  }, [client, refreshHistory]);

  // The landing composer is gone once the topic exists; keep its memory choice for a retry.
  const restoreFirstMemoryOption = useCallback((targetChatId: string, pending: PendingFirstSend) => {
    const patch = pending.options?.sessionMemory;
    if (!patch) return;
    setMemoryOverride({
      key: `websocket:${targetChatId}`,
      state: applySessionMemoryPatch(DEFAULT_SESSION_MEMORY_STATE, patch),
    });
  }, []);

  // Move a pending first-send draft to the new topic without replacing its own draft.
  const restoreFirstDraft = useCallback((targetChatId: string, pending: PendingFirstSend, error: string) => {
    if (!pending.draft) return;
    const targetKey = `websocket:${targetChatId}`;
    const current = draftStore?.get(targetKey, !temporary);
    if (current?.text || (current && (current.attachments.length > 0
      || current.sessionMentions.length > 0 || current.quotedContext))) return;
    draftStore?.set(targetKey, pending.draft, !temporary);
    if (draftStore?.get(pending.draftKey) === pending.draft) draftStore.delete(pending.draftKey);
    setRestoredFirstDraft((previous) => ({
      chatId: targetChatId, revision: (previous?.revision ?? 0) + 1, error,
    }));
  }, [draftStore, temporary]);

  // The landing composer queues the first message while `new_chat` is in flight.
  // Only the chat created for that send may consume it; selecting another chat
  // while creation is pending must not leak the message there.
  useEffect(() => {
    if (!chatId || pendingFirstTarget?.chatId !== chatId || readOnly || selectedBotUnavailable) return;
    const pending = pendingFirstRef.current;
    if (!pending) {
      setPendingFirstTarget(null);
      return;
    }
    if (pendingFirstTarget.modelPreset) {
      if (pending.configuringModel) return;
      pending.configuringModel = true;
      void client.sendSystemCommand(chatId, `/model ${pendingFirstTarget.modelPreset}`).catch(() => {}).then(() => {
        setPendingFirstTarget((target) => target === pendingFirstTarget ? { chatId, modelPreset: null } : target);
      });
      return;
    }
    pendingFirstRef.current = null;
    setPendingFirstTarget(null);
    const submitted = send(pending.content, pending.images, pending.options);
    if (submitted && !submitted.sideChannel) {
      activeViewportTurnByChatIdRef.current.set(chatId, submitted.turnId);
      setSubmittedViewportTurn({ chatId, turnId: submitted.turnId });
    }
    if (submitted?.delivery) {
      void submitted.delivery.then((accepted) => {
        if (accepted !== false) {
          pending.finish?.(true);
          return;
        }
        // A user stop withdrew the upload; hand the whole draft to the new topic.
        restoreFirstDraft(chatId, pending, "");
        restoreFirstMemoryOption(chatId, pending);
        pending.finish?.(false);
      }, (error: unknown) => {
        restoreFirstMemoryOption(chatId, pending);
        // Topic creation already unmounted the landing composer. A rejected
        // local reference must hand its draft to that topic, not strand it on /new.
        if (pending.draft && pending.images?.some((image) => image.media.path !== undefined)) {
          restoreFirstDraft(chatId, pending, error instanceof Error ? error.message : String(error));
        }
        pending.finish?.(false);
      });
    } else pending.finish?.(submitted !== null);
    setBooting(false);
  }, [chatId, client, draftStore, pendingFirstTarget, readOnly, restoreFirstDraft, restoreFirstMemoryOption, selectedBotUnavailable, send, temporary]);

  useEffect(() => {
    if (
      !chatId
      || readOnly
      || selectedBotUnavailable
      || pendingFirstMessage?.chatId !== chatId
      || consumedPendingFirstMessageIdRef.current === pendingFirstMessage.id
    ) return;
    consumedPendingFirstMessageIdRef.current = pendingFirstMessage.id;
    const submitted = send(
      pendingFirstMessage.content,
      pendingFirstMessage.images,
      withWorkspaceScope(pendingFirstMessage.options),
    );
    if (submitted && !submitted.sideChannel) {
      activeViewportTurnByChatIdRef.current.set(chatId, submitted.turnId);
      setSubmittedViewportTurn({ chatId, turnId: submitted.turnId });
    }
    onPendingFirstMessageConsumed?.(pendingFirstMessage.id);
  }, [
    chatId,
    onPendingFirstMessageConsumed,
    pendingFirstMessage,
    readOnly,
    selectedBotUnavailable,
    send,
    withWorkspaceScope,
  ]);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const commands = await listSlashCommands(getToken());
        if (!cancelled) setSlashCommands(commands);
      } catch {
        if (!cancelled) setSlashCommands([]);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [getToken]);

  const handleWelcomeSend = useCallback(
    async (content: string, images?: SendAttachment[], options?: SendOptions) => {
      if (booting || readOnly || selectedBotUnavailable) return false;
      setBooting(true);
      let finish!: (accepted: boolean) => void;
      const delivery = new Promise<boolean>((resolve) => { finish = resolve; });
      pendingFirstRef.current = {
        content, images, options: withWorkspaceScope(options), finish,
        draftKey, draft: draftStore?.get(draftKey, persistDraft),
      };
      setPendingFirstTarget(null);
      const botSelection = selectedBot
        ? { botId: selectedBot.id, accessMode: selectedBotAccessMode }
        : undefined;
      const newId = await onCreateChat?.(workspaceScope, content, localModelPreset, botSelection);
      if (!newId) {
        pendingFirstRef.current = null;
        setPendingFirstTarget(null);
        setBooting(false);
        return false;
      }
      moveModelOptionsToSession(`websocket:${newId}`, pendingFirstRef.current?.options?.modelOptions);
      setPendingFirstTarget({ chatId: newId, modelPreset: localModelPreset });
      return delivery;
    },
    [
      booting, draftKey, draftStore, localModelPreset, moveModelOptionsToSession,
      onCreateChat, persistDraft, readOnly, selectedBot, selectedBotAccessMode, selectedBotUnavailable, withWorkspaceScope,
      workspaceScope,
    ],
  );

  const inspectAttachment = useCallback(async (path: string) => {
    const result = await client.requestMutation("attachment.inspect", {
      chat_id: chatId, path, ...(workspaceScope ? { workspace_scope: workspaceScope } : {}),
    });
    if (!isLocalAttachment(result)) throw new Error("Invalid attachment metadata");
    return result;
  }, [chatId, client, workspaceScope]);

  const handleThreadSend = useCallback(
    (content: string, images?: SendAttachment[], options?: SendOptions) => {
      if (readOnly || selectedBotUnavailable) return false;
      if (content.trim() === "/cancel_goal" && options?.sideChannel) {
        return cancelGoal().then(() => true);
      }
      setRestoredFirstDraft((current) => current?.chatId === chatId ? { ...current, error: "" } : current);
      const submitted = send(content, images, withWorkspaceScope(options));
      if (
        chatId
        && submitted
        && !submitted.sideChannel
        && options?.continueActiveTurn !== true
      ) {
        activeViewportTurnByChatIdRef.current.set(chatId, submitted.turnId);
        setSubmittedViewportTurn({ chatId, turnId: submitted.turnId });
      }
      return submitted?.delivery ? submitted.delivery.then((accepted) => accepted !== false) : submitted !== null;
    },
    [cancelGoal, chatId, readOnly, selectedBotUnavailable, send, withWorkspaceScope],
  );
  const [cardFillRequest, setCardFillRequest] = useState<{ id: number; sourceKey: string; text: string } | null>(null);
  const [clearCardFillSignal, setClearCardFillSignal] = useState<{ id: number; sourceKey: string } | null>(null);
  const cardSignal = useRef(0);
  const handleFillFromCard = useCallback((sourceKey: string, text: string) => {
    if (!readOnly) setCardFillRequest({ id: ++cardSignal.current, sourceKey, text });
  }, [readOnly]);
  const handleSubmitFromCard = useCallback((sourceKey: string, text: string) => {
    void Promise.resolve(handleThreadSend(text)).then((accepted) => {
      if (accepted) setClearCardFillSignal({ id: ++cardSignal.current, sourceKey });
    });
  }, [handleThreadSend]);
  const patchWindowMessage = promptNavigation.patchWindowMessage;
  const interactiveMessageSources = useMemo(() => {
    const sources = new Map<string, { content: string; blockOffset: number }>();
    for (const rows of [displayMessages, promptNavigation.window?.messages ?? []]) {
      const groups = new Map<string, UIMessage[]>();
      for (const row of rows) {
        if (row.role !== "assistant" || row.kind === "trace" || row.kind === "compaction" || row.renderAs === "text") continue;
        const key = row.nodeId ?? row.turnId ?? row.id;
        groups.set(key, [...(groups.get(key) ?? []), row]);
      }
      for (const group of groups.values()) {
        const content = group.map((row) => row.content).join("\n\n");
        let blockOffset = 0;
        for (const row of group) {
          sources.set(row.id, { content, blockOffset });
          blockOffset += findUiHtmlBlocks(row.content).length;
        }
      }
    }
    return sources;
  }, [displayMessages, promptNavigation.window]);
  const interactiveScopeRef = useRef({ client, chatId });
  const interactiveCompletedTurns = useMemo(() => new Set([
    ...completedTurnIds,
    ...displayMessages.flatMap((message) => message.completedAt !== undefined && message.turnId ? [message.turnId] : []),
  ]), [completedTurnIds, displayMessages]);
  interactiveScopeRef.current = { client, chatId };
  const handleRepairCard = useCallback(async (request: InteractiveUiRepairRequest) => {
    if (request.chat_id !== chatId) throw new Error("Card belongs to another chat.");
    const { messageId, ...payload } = request;
    const result = await client.repairInteractiveUi(payload);
    if (interactiveScopeRef.current.client !== client || interactiveScopeRef.current.chatId !== chatId) return result;
    if (result.html !== null && result.content !== null) {
      const matcher = { id: messageId, nodeId: request.node_id, turnId: request.turn_id };
      const update = (message: UIMessage): UIMessage => ({
        ...message, content: replaceUiHtmlBlock(message.content,
          request.block_index - (interactiveMessageSources.get(message.id)?.blockOffset ?? 0), result.html!),
      });
      patchMessage(matcher, update);
      patchWindowMessage(matcher, update);
    }
    return result;
  }, [client, chatId, patchMessage, patchWindowMessage, interactiveMessageSources]);
  const interactiveUiActions = useMemo<InteractiveUiActions>(() => ({
    chatId: chatId ?? "", storageScope: client.preferenceScope,
    fillComposer: handleFillFromCard, submitFromCard: handleSubmitFromCard,
    messageSources: interactiveMessageSources,
    completedTurnIds: interactiveCompletedTurns,
    repairCard: handleRepairCard, readonly: readOnly,
    canRepair: !readOnly && Boolean(session || temporary) && webuiCapabilities.includes("webui.interactive-ui-repair.v1"),
  }), [chatId, handleFillFromCard, handleSubmitFromCard, handleRepairCard, readOnly, session, temporary, webuiCapabilities, interactiveMessageSources, interactiveCompletedTurns]);

  const loadTemporaryFilePreview = useCallback((path: string) =>
    client.requestMutation<FilePreviewPayload>("temporary_chat.file_preview", {
      chat_id: chatId, path,
    }).catch((error: unknown) => {
      if (error instanceof Error && "status" in error && typeof error.status === "number") {
        throw new ApiError(error.status, error.message);
      }
      throw error;
    }), [client, chatId]);

  const handleCloseFilePreview = useCallback(() => {
    if (!previewSessionKey || !previewState.activeId || filePreviewClosing) return;
    cancelPreviewResize();
    setClosingPreview({ key: previewSessionKey, state: previewState });
    // Record the closed state immediately, even if navigation interrupts the animation.
    closePreview();
    filePreviewCloseTimerRef.current = window.setTimeout(() => {
      filePreviewCloseTimerRef.current = null;
      setClosingPreview(null);
    }, FILE_PREVIEW_CLOSE_ANIMATION_MS);
  }, [cancelPreviewResize, previewSessionKey, filePreviewClosing, previewState, closePreview]);

  const cancelPreviewClose = useCallback(() => {
    cancelPreviewResize();
    if (filePreviewCloseTimerRef.current !== null) {
      window.clearTimeout(filePreviewCloseTimerRef.current);
      filePreviewCloseTimerRef.current = null;
    }
    setClosingPreview(null);
  }, [cancelPreviewResize]);

  const handleOpenFilePreview = useCallback((path: string) => {
    const outgoingSidebar = previewPanelRef.current ?? contextSidebarRef.current;
    setSidebarEnterWidth(outgoingSidebar?.getBoundingClientRect().width ?? 0);
    setContextSidebarOpen(false);
    cancelPreviewClose();
    openFile(path);
  }, [cancelPreviewClose, openFile, previewPanelRef]);

  const handleContextSidebarOpenChange = useCallback((open: boolean) => {
    if (open) {
      setSidebarEnterWidth(previewOpen ? filePreviewWidth : 0);
      cancelPreviewClose(); closePreview();
    }
    setContextSidebarOpen(open);
  }, [previewOpen, filePreviewWidth, cancelPreviewClose, closePreview]);

  const handleClosePreviewTab = useCallback((id: string) => {
    if (previewState.tabs.length === 1) handleCloseFilePreview();
    else {
      cancelPreviewResize();
      closeTab(id);
    }
  }, [cancelPreviewResize, previewState.tabs.length, handleCloseFilePreview, closeTab]);

  // Markdown blocks can retain rendered links while their text is unchanged.
  // Keep their callback stable, but always act on the current pane/session state.
  const openFilePreviewRef = useRef(handleOpenFilePreview);
  openFilePreviewRef.current = handleOpenFilePreview;
  const openFilePreview = useCallback((path: string) => openFilePreviewRef.current(path), []);
  const resolveFileMetadata = useCallback((path: string) => {
    if (!previewSessionKey) return Promise.reject(new Error("No active session"));
    return temporary
      ? client.requestMutation<FileReferenceMetadata>("temporary_chat.file_preview", {
        chat_id: chatId, path, metadata: true,
      })
      : fetchFileReferenceMetadata(getToken(), previewSessionKey, path);
  }, [chatId, client, getToken, previewSessionKey, temporary]);
  const loadFilePreview = useCallback((path: string) => {
    if (!previewSessionKey) return Promise.reject(new Error("No active session"));
    return temporary ? loadTemporaryFilePreview(path) : fetchFilePreview(getToken(), previewSessionKey, path);
  }, [previewSessionKey, temporary, loadTemporaryFilePreview, getToken]);
  const filePreviews = useMemo(() => createFilePreviewResource(loadFilePreview), [loadFilePreview]);
  const fileActions = useMemo(() => ({
    resolveMetadata: resolveFileMetadata,
    loadPreview: filePreviews.load,
  }), [resolveFileMetadata, filePreviews]);

  useEffect(() => {
    if (!previewOpen || !headerActive) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.defaultPrevented || event.isComposing) return;
      // Let a dialog/menu above the pane consume Escape without closing this preview.
      if (hasAnyOverlayMounted()) return;
      event.preventDefault();
      handleCloseFilePreview();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [previewOpen, headerActive, handleCloseFilePreview]);

  const handleForkFromMessage = useCallback(
    async (beforeUserIndex: number, nodeId?: string, includeTarget?: boolean) => {
      if (readOnly || !chatId || !onForkChat) return;
      const forkedChatId = nodeId
        ? await onForkChat(chatId, beforeUserIndex, nodeId, includeTarget)
        : await onForkChat(chatId, beforeUserIndex);
      if (!forkedChatId) return;
      messageCacheRef.current.delete(forkedChatId);
    },
    [chatId, onForkChat, readOnly],
  );

  const messageOperationsDisabled = readOnly || !online || !messagesReady || !chatId || isStreaming
    || conversationPathRevision == null || messageOperationChatId === chatId;
  const handleEditMessage = useCallback((message: UIMessage) => {
    if (readOnly || messageOperationsDisabled || !chatId || conversationPathRevision == null || message.readonly) return;
    const node = conversationPathNodes?.find(({ node_id }) => node_id === message.nodeId);
    if (!node || node.readonly) return;
    setMessageEditor({
      chatId,
      message: message.role === "user" ? { ...message, content: node.text } : message,
      nodeId: node.node_id,
      expectedRevision: conversationPathRevision,
      attachmentRefs: node.attachment_refs ?? [],
    });
  }, [chatId, conversationPathNodes, conversationPathRevision, messageOperationsDisabled, readOnly]);
  const runMessageOperation = useCallback(async (operation: () => Promise<unknown>) => {
    if (!chatId || messageOperationsDisabled) return;
    setMessageOperationChatId(chatId);
    try {
      await operation();
    } catch {
      showToast?.({ message: t("thread.messageOperationFailed"), tone: "error" });
    } finally {
      setMessageOperationChatId((current) => current === chatId ? null : current);
    }
  }, [chatId, messageOperationsDisabled, showToast, t]);
  const handleRetryMessage = useCallback((message: UIMessage) => {
    const { nodeId, canRetry, readonly } = message;
    if (readOnly || !nodeId || !canRetry || readonly || conversationPathRevision == null) return;
    void runMessageOperation(() => retryAssistantMessage({ nodeId, expectedRevision: conversationPathRevision }));
  }, [conversationPathRevision, readOnly, retryAssistantMessage, runMessageOperation]);
  const handleSelectMessageVersion = useCallback((message: UIMessage, nodeId: string) => {
    if (readOnly || !message.versionIds?.includes(nodeId) || conversationPathRevision == null) return;
    void runMessageOperation(() => selectConversationVersion({ nodeId, expectedRevision: conversationPathRevision }));
  }, [conversationPathRevision, readOnly, runMessageOperation, selectConversationVersion]);

  const composer = (renderContextUsage: ComposerUsageControl | undefined) => {
    if (readOnlyReason) {
      return (
        <div
          role="status"
          data-testid="thread-readonly-notice"
          className="mx-3 mb-3 rounded-panel border border-border/70 bg-muted/55 px-3 py-2.5 text-[13px] leading-5 text-muted-foreground"
        >
          <div className="font-medium text-foreground">
            {t("thread.readOnly.title")}
          </div>
          <p className="mt-0.5">
            {readOnlyReason === "deletedBot"
              ? t("thread.readOnly.deletedBot")
              : readOnlyReason === "external"
                ? t("thread.readOnly.external", {
                    channel: sourceChannel ?? t("thread.readOnly.channelFallback"),
                  })
                : t("thread.readOnly.generic")}
          </p>
        </div>
      );
    }
    return (
    <div className={composerVariant === "hero" ? "thread-composer-stack is-hero" : "thread-composer-stack"}>
      {modelFallback?.chatId === chatId && !modelFallback.dismissed ? (
        <ModelFallbackNotice
          model={modelFallback.model}
          reauthProvider={modelFallback.reauthProvider}
          reauthProviderLabel={modelFallback.reauthProvider
            ? providerDisplayLabel(settings?.providers ?? [], modelFallback.reauthProvider)
            : undefined}
          onOpenSettings={onOpenModelSettings}
          onDismiss={() => setModelFallback((current) => current && { ...current, dismissed: true })}
        />
      ) : null}
      {recoveryState ? (
        <RecoveryNotice
          state={recoveryState}
          onContinue={continueRecovery}
          onDismiss={dismissRecovery}
          onOpenSettings={onOpenModelSettings}
          onInspectImagePreset={inspectImagePreset}
          imageInputBlocked={imageInputBlocked}
        />
      ) : null}
      {streamError && !imageRequestError && !hasInlineDeliveryError(messages, streamError) ? (
        <StreamErrorNotice
          error={streamError}
          onDismiss={dismissStreamError}
          onOpenSettings={onOpenModelSettings}
        />
      ) : null}
      {sandboxNotice.issue && onOpenSandboxSettings && !streamError && !recoveryState ? (
        <SandboxNotice issue={sandboxNotice.issue} onDismiss={sandboxNotice.dismiss}
          backend={settingsSnapshot?.advanced.exec_sandbox_status?.supported_backend}
          onOpenSettings={() => onOpenSandboxSettings(
            sandboxNotice.issue === "missing" || sandboxNotice.issue === "path" ? "sandbox-launcher" : "sandbox",
          )} />
      ) : null}
      {restoredFirstDraft?.chatId === chatId && restoredFirstDraft.error ? (
        <p role="alert" className="px-3 text-sm text-destructive">{restoredFirstDraft.error}</p>
      ) : null}
      <SubagentTaskDock inputKey={latestSubagentInputKey(displayMessages)} />
      {selectedBotUnavailable ? (
        <p role="alert" className="px-3 text-sm text-destructive">
          {botT(i18n.resolvedLanguage ?? i18n.language, "bots.reselectBeforeSending")}
        </p>
      ) : null}
      {session ? (
        <ThreadComposer
          cardFillRequest={cardFillRequest}
          clearCardFillSignal={clearCardFillSignal}
          key={`${draftKey}:${restoredFirstDraft?.chatId === chatId ? restoredFirstDraft.revision : 0}`}
          draftKey={draftKey}
          draftStore={draftStore}
          persistDraft={persistDraft}
          onSend={handleThreadSend}
          imageInputBlocked={imageInputBlocked}
          onInspectImagePreset={inspectImagePreset}
          disabled={!chatId}
          sendDisabled={selectedBotUnavailable}
          inputAriaLabel={composerInputAriaLabel}
          isStreaming={turnActive}
          pendingAttachmentSend={pendingAttachmentSend}
          activeTurnId={turnActive && chatId ? client.getRunTurnId(chatId) ?? historyActiveTurnId : null}
          completedTurnIds={messagesReady && !recoveryNeedsDecision
            && chatId && !client.hasUnsettledRun(chatId) ? queueCompletedTurnIds : undefined}
          modelLabel={modelBadgeLabel}
          modelDetail={modelBadge.model}
          modelPreset={activeModelPreset}
          modelPresets={modelPresetOptions}
          modelOptionsControl={{ data: modelOptionsData, onChange: selectModelOptions }}
          onModelMenuOpenChange={setModelMenuOpen}
          onModelPresetChange={handleModelPresetChange}
          modelProvider={modelBadge.provider}
          modelProviderLabel={modelBadge.providerLabel}
          modelNeedsSetup={modelBadge.needsSetup}
          onModelBadgeClick={modelBadge.needsSetup ? onOpenModelSettings : undefined}
          onManageModels={onOpenModelSettings}
          renderContextUsage={renderContextUsage}
          variant={composerVariant}
          surfaceRef={setComposerSurface}
          slashCommands={availableSlashCommands}
          onMentionSearch={requestMentionCatalogs}
          cliApps={cliApps}
          mcpPresets={mcpPresets}
          sessions={mentionSessions}
          skills={skills}
          onStop={stop}
          onInspectAttachment={inspectAttachment}
          onTranscribeAudio={transcribeAudio}
          goalState={currentGoalState}
          bots={bots}
          selectedBot={selectedBot}
          botSelectionLocked={botLocked}
          botSelectionDisabled={workspaceScopeDisabled}
          botAvatarToken={token}
          onBotSelect={selectBot}
          onCreateBot={onCreateBot}
          workspaceScope={botAccessScope}
          workspaceScopeDisabled={workspaceScopeDisabled}
          onWorkspaceScopeChange={changeWorkspaceAccess}
          pendingQueueKey={temporary ? null : chatId}
          transcriptionProvider={settingsSnapshot?.transcription?.provider}
          ingressLimits={ingressLimits}
          quotedContext={quotedContext}
          focusRequest={composerFocusSignal}
          onQuotedContextChange={setQuotedContext}
          memorySettings={temporary ? undefined : memorySettings}
          memoryUsePending={!temporary && memoryUsePending}
          onMemorySettingsChange={temporary ? undefined : handleMemorySettingsChange}
        />
      ) : (
        <ThreadComposer
          key={draftKey}
          draftKey={draftKey}
          draftStore={draftStore}
          persistDraft={persistDraft}
          onSend={handleWelcomeSend}
          imageInputBlocked={imageInputBlocked}
          onInspectImagePreset={inspectImagePreset}
          disabled={booting}
          sendDisabled={selectedBotUnavailable}
          inputAriaLabel={composerInputAriaLabel}
          isStreaming={turnActive}
          placeholder={booting ? t("thread.composer.placeholderOpening") : undefined}
          modelLabel={modelBadgeLabel}
          modelDetail={modelBadge.model}
          modelPreset={activeModelPreset}
          modelPresets={modelPresetOptions}
          modelOptionsControl={{ data: modelOptionsData, onChange: selectModelOptions }}
          onModelMenuOpenChange={setModelMenuOpen}
          onModelPresetChange={handleModelPresetChange}
          modelProvider={modelBadge.provider}
          modelProviderLabel={modelBadge.providerLabel}
          modelNeedsSetup={modelBadge.needsSetup}
          onModelBadgeClick={modelBadge.needsSetup ? onOpenModelSettings : undefined}
          onManageModels={onOpenModelSettings}
          renderContextUsage={renderContextUsage}
          variant="hero"
          slashCommands={availableSlashCommands}
          onMentionSearch={requestMentionCatalogs}
          cliApps={cliApps}
          mcpPresets={mcpPresets}
          sessions={mentionSessions}
          skills={skills}
          surfaceRef={setComposerSurface}
          onInspectAttachment={inspectAttachment}
          onTranscribeAudio={transcribeAudio}
          goalState={currentGoalState}
          bots={bots}
          selectedBot={selectedBot}
          botSelectionLocked={botLocked}
          botSelectionDisabled={workspaceScopeDisabled}
          botAvatarToken={token}
          onBotSelect={selectBot}
          onCreateBot={onCreateBot}
          workspaceScope={botAccessScope}
          workspaceScopeDisabled={workspaceScopeDisabled}
          onWorkspaceScopeChange={changeWorkspaceAccess}
          transcriptionProvider={settingsSnapshot?.transcription?.provider}
          ingressLimits={ingressLimits}
          quotedContext={quotedContext}
          onQuotedContextChange={setQuotedContext}
          memorySettings={temporary ? undefined : memorySettings}
          memoryUsePending={!temporary && memoryUsePending}
          onMemorySettingsChange={temporary ? undefined : handleMemorySettingsChange}
        />
      )}
    </div>
    );
  };

  const emptyState = initialHistoryLoading ? (
    <ThreadLoadingSkeleton />
  ) : (
    <>
      <h1 className="sr-only">{session ? title : t(temporary || temporaryChatEnabled ? "temporaryChat.title" : "sidebar.newChat")}</h1>
      {selectedBot || botSession?.botName ? (
        <BotWelcomeCard
          bot={selectedBot}
          fallbackName={botSession?.botName}
          modelLabel={modelBadgeLabel ?? activeModelPreset}
          token={token}
        />
      ) : (
        <ThreadWelcomeMark />
      )}
    </>
  );
  const sessionInfoAction = historyKey && !readOnly ? (
    <SessionInfoPopover client={client} sessionKey={historyKey} token={token} />
  ) : undefined;
  const promptNavigatorAction = historyKey ? (
    <PromptNavigator
      shortcutEnabled={composerActive}
      messages={displayMessages}
      prompts={promptNavigation.prompts}
      onJumpToPrompt={(promptId) => viewportRef.current?.jumpToUserPrompt(promptId)}
    />
  ) : undefined;

  const threadHeader = !hideHeader ? (
    <ThreadHeader
      className={previewOpen ? "h-10" : undefined}
      title={title}
      goal={!readOnly && currentGoalState && (currentGoalState.active || currentGoalState.status === "blocked")
        ? <GoalIsland key={historyKey} goal={currentGoalState} cancelDisabled={!online} onCancel={cancelGoal} /> : undefined}
      onToggleSidebar={onToggleSidebar}
      theme={theme}
      onToggleTheme={onToggleTheme}
      hideSidebarToggleForHostChrome={hideSidebarToggleForHostChrome}
      hideSidebarToggle={hideSidebarToggle}
      hideThemeButton={hideThemeButton}
      hideTitle={hideHeaderTitle}
      actions={headerActions}
      minimal={!session && !loading}
      promptNavigatorAction={promptNavigatorAction}
      sessionInfoAction={sessionInfoAction}
      temporaryChatEnabled={temporaryChatEnabled}
      temporaryChatDisabled={booting || turnActive}
      onTemporaryChatEnabledChange={
        showTemporaryChatControl ? onTemporaryChatEnabledChange : undefined
      }
    />
  ) : null;

  return (
    <SubagentTasksProvider client={client} token={token}
      sessionKey={session?.key ?? null}
      liveEvents={webuiCapabilities.includes("webui.subagents.events.v1")}
      historyEnabled={webuiCapabilities.includes("webui.subagents.history.v1")}
      turnIds={visibleWindow?.key === historyKey ? visibleWindow.turnIds : []}
      windowReady={messagesReady && visibleWindow?.key === historyKey && (!initialHistoryLoading || visibleWindow.hasMessages)}
      active={composerActive}
      enabled={!readOnly && !temporary && !!session?.key.startsWith("websocket:") && webuiCapabilities.includes("webui.subagents.v1")}>
    <section ref={setSidebarHost} style={{ "--sidebar-enter-width": `${sidebarEnterWidth}px`, "--sidebar-enter-mobile-width": sidebarEnterWidth ? "100%" : "0px" } as CSSProperties} data-preview-open={sidebarOpen || undefined} className="thread-preview-layout relative flex min-h-0 flex-1 overflow-hidden">
      <div className={cn(
        "thread-conversation relative flex min-w-0 flex-1 flex-col overflow-hidden",
        headerPortalTarget === undefined && !hideHeader && "thread-workspace",
      )}>
        {hideHeaderTitle && inlineHandle && !temporary && session?.handle ? (
          <div
            aria-label={`Session @${session.handle.name}`}
            className="flex h-8 shrink-0 items-center px-3 text-[12px]"
          >
            <span
              className="shrink-0"
            >
              <SessionHandleLabel id={session.handle.id}>
                @{session.handle.name}
              </SessionHandleLabel>
            </span>
          </div>
        ) : null}
        {headerPortalTarget === undefined ? threadHeader : null}
        <FilePreviewAvailabilityProvider
          resolve={previewSessionKey ? resolveFilePreviewAvailability : undefined}
        >
          <FileActionsProvider value={previewSessionKey ? fileActions : undefined}>
          <ExecSessionCommandsContext.Provider value={sessionCommands}>
          <InteractiveUiActionsContext.Provider value={interactiveUiActions}>
          <ThreadViewport
            ref={viewportRef}
            messages={displayMessages}
            messagesKey={messagesKey}
            navigation={promptNavigation}
            navigationFrame={navigationFrame}
            temporary={temporary}
            isStreaming={turnActive}
            runStartedAt={currentRunStartedAt}
            retryStatus={retryStatus}
            emptyState={emptyState}
            initialLoading={initialHistoryLoading}
            initialError={historyError}
            onRetryInitial={refreshHistory}
            composer={inlineComposer ? <div ref={setLocalComposerHost} /> : null}
            onComposerLayoutChange={alignSidebar}
            activeTurnId={viewportTurnId}
            submittedPromptTurnId={submittedViewportTurnId}
            conversationKey={historyKey}
            conversationReady={messagesReady}
            onVisibleMessagesChange={reportVisibleMessages}
            showScrollToBottomButton={!!session}
            cliApps={cliApps}
            mcpPresets={mcpPresets}
            slashCommands={availableSlashCommands}
            forkBoundaryMessageCount={forkBoundaryMessageCount}
            hasMoreBefore={hasMoreBefore}
            loadingOlder={loadingOlder}
            olderError={olderError}
            userMessageOffset={userMessageOffset}
            onLoadOlder={loadOlder}
            traceDetailScope={historyKey}
            onLoadTraceDetails={messagesReady ? loadTraceDetails : undefined}
            onOpenFilePreview={previewSessionKey ? openFilePreview : undefined}
            onForkFromMessage={!readOnly && onForkChat ? handleForkFromMessage : undefined}
            onEditMessage={readOnly ? undefined : handleEditMessage}
            onRetryMessage={readOnly ? undefined : handleRetryMessage}
            onSelectMessageVersion={readOnly ? undefined : handleSelectMessageVersion}
            messageOperationsDisabled={messageOperationsDisabled}
            onQuoteSelection={!readOnly && session ? handleQuoteSelection : undefined}
          />
          </InteractiveUiActionsContext.Provider>
          </ExecSessionCommandsContext.Provider>
          </FileActionsProvider>
        </FilePreviewAvailabilityProvider>
      </div>
      {activeMessageEditor && (
        <MessageEditor
          key={`${activeMessageEditor.chatId}:${activeMessageEditor.nodeId}`}
          message={activeMessageEditor.message}
          attachmentRefs={activeMessageEditor.attachmentRefs}
          busy={messageOperationsDisabled}
          ingressLimits={ingressLimits}
          workspaceScope={workspaceScope}
          onInspectAttachment={inspectAttachment}
          onTranscribeAudio={transcribeAudio}
          onClose={() => setMessageEditor((current) => current === activeMessageEditor ? null : current)}
          onSaveUser={async (content, images, retainedRefs) => {
            const { nodeId, expectedRevision } = activeMessageEditor;
            await editUserMessage({ nodeId, expectedRevision, content, retainedRefs, media: images.map(({ media }) => media) });
          }}
          onSaveAssistant={async (content) => {
            const { nodeId, expectedRevision } = activeMessageEditor;
            await editAssistantMessage({ nodeId, expectedRevision, content });
          }}
        />
      )}
      {headerPortalTarget && headerActive
        ? createPortal(threadHeader, headerPortalTarget)
        : null}
      <ComposerUsagePopover
        sessionKey={previewSessionKey}
        context={composerContextUsage}
        rounds={composerRoundUsage}
        snapshots={contextGraphSnapshots}
        sidebarHost={contextSidebarHost}
        sidebarRef={contextSidebarRef}
        open={contextSidebarOpen}
        onOpenChange={handleContextSidebarOpenChange}
        onOpenFile={handleOpenFilePreview}
      >
        {(renderContextUsage) => createPortal(
          <div
            hidden={!composerActive}
            aria-hidden={!composerActive}
            data-testid={composerActive ? "active-pane-composer" : undefined}
            data-active-composer={composerActive || undefined}
          >
            {composer(renderContextUsage)}
          </div>,
          composerMount,
        )}
      </ComposerUsagePopover>
      {activePreview && previewSessionKey ? (
        <FileActionsProvider key={previewSessionKey} value={fileActions}>
        <PreviewPane
          key={previewSessionKey}
          tabs={visiblePreview.tabs}
          activeId={activePreview.id}
          width={filePreviewWidth}
          isClosing={filePreviewClosing}
          onSelect={selectTab}
          onCloseTab={handleClosePreviewTab}
          onClose={handleCloseFilePreview}
          panelRef={previewPanelRef}
          onResizeStart={handleFilePreviewResizeStart}
        >
          <FilePreviewPanel
            key={activePreview.id}
            sessionKey={previewSessionKey}
            path={activePreview.value}
            token={token}
            loadPreview={filePreviews.load}
            initialPreview={filePreviews.peek(activePreview.value)}
            onOpenFilePreview={openFilePreview}
            onResolvePath={resolveFile}
          />
        </PreviewPane>
        </FileActionsProvider>
      ) : null}
    </section>
    </SubagentTasksProvider>
  );
}
