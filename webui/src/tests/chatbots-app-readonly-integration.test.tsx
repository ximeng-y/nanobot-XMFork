import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Window as HappyWindow } from "happy-dom";

import i18n from "@/i18n";
import type { BotSummary, BotsPayload } from "@/lib/bots-types";
import type { RunState } from "@/lib/nanobot-client";
import type {
  ChatSummary,
  ConnectionStatus,
} from "@/lib/types";

(window as unknown as HappyWindow).happyDOM.settings.disableIframePageLoading = true;

const attachSpy = vi.fn();
const createChatSpy = vi.fn();
const refreshSpy = vi.fn();
const deleteChatSpy = vi.fn();
const getSessionAutomationsSpy = vi.fn().mockResolvedValue([]);
const setBotSpy = vi.fn();
const statusHandlers = new Set<(status: ConnectionStatus) => void>();
let mockSessions: ChatSummary[] = [];
let mockBotsPayload: BotsPayload;

const inactiveRun = (): RunState => ({
  active: false,
  startedAt: null,
  latestTurnId: null,
  generation: 0,
  unsettled: false,
});

function bot(overrides: Partial<BotSummary> & Pick<BotSummary, "id" | "name">): BotSummary {
  const { id, name, ...rest } = overrides;
  return {
    id,
    name,
    kind: "custom",
    channel_origin: null,
    avatar: { type: "svg", file: "", seed: overrides.id, version: "1" },
    default_model_preset: null,
    default_model_missing: false,
    access_mode: "restricted",
    memory: { use_global: false, contribute_global: false, enable_local: true },
    persona_summary: "",
    bound_channels: [],
    has_local_memory: false,
    created_at: "2026-12-05T00:00:00Z",
    updated_at: "2026-12-05T00:00:00Z",
    deleted_at: null,
    ...rest,
  };
}

function jsonResponse(body: unknown): Response {
  return {
    ok: true,
    status: 200,
    json: async () => body,
  } as Response;
}

function mockFetchRoutes(routes: Record<string, unknown>): void {
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    const route = routes[url]
      ?? (url === "/api/webui/sidebar-state" ? {} : undefined);
    const body = typeof route === "function" ? await (route as () => unknown)() : route;
    return body === undefined
      ? ({ ok: false, status: 404, json: async () => ({}) } as Response)
      : jsonResponse(body);
  }));
}

vi.mock("@/hooks/useSessions", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/hooks/useSessions")>();
  return {
    ...actual,
    useSessions: () => ({
      sessions: mockSessions,
      loading: false,
      initialLoading: false,
      error: null,
      refresh: refreshSpy,
      createChat: createChatSpy,
      forkChat: vi.fn(),
      deleteChat: deleteChatSpy,
      getSessionAutomations: getSessionAutomationsSpy,
    }),
  };
});

vi.mock("@/hooks/useTheme", async () => {
  const React = await import("react");
  return {
    ThemeProvider: ({ children }: { children: React.ReactNode }) =>
      React.createElement(React.Fragment, null, children),
    useTheme: () => ({
      theme: "light" as const,
      preference: "light" as const,
      setTheme: vi.fn(),
      toggle: vi.fn(),
    }),
    useThemeValue: () => "light" as const,
  };
});

vi.mock("@/lib/bootstrap", () => ({
  BootstrapAuthRequiredError: class BootstrapAuthRequiredError extends Error {},
  fetchBootstrap: vi.fn().mockResolvedValue({
    token: "tok",
    api_token: "api-tok",
    ws_path: "/",
    expires_in: 300,
    limits: {
      transport: { max_frame_bytes: 36 * 1024 * 1024, envelope_reserve_bytes: 64 * 1024 },
      message: { max_text_bytes: 64 * 1024 },
      attachments: {
        max_count: 4,
        max_file_bytes: 6 * 1024 * 1024,
        max_total_bytes: 24 * 1024 * 1024,
        max_video_count: 1,
        max_video_bytes: 20 * 1024 * 1024,
      },
    },
  }),
  deriveWsUrl: vi.fn(() => "ws://test"),
  consumeUrlBootstrapSecret: vi.fn(() => ""),
  loadSavedSecret: vi.fn(() => ""),
  saveSecret: vi.fn(),
  clearSavedSecret: vi.fn(),
}));

vi.mock("@/lib/nanobot-client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/nanobot-client")>();
  class MockClient {
    private readonly eventClient = Object.assign(
      new actual.NanobotClient({ url: "ws://fixture", reconnect: false }),
      { attach: attachSpy },
    );
    status = "open" as const;
    defaultChatId = null;
    // Delegate to the real client so the App-level preference scope cannot drift from it.
    get preferenceScope() { return this.eventClient.preferenceScope; }
    onTaskNotice = () => () => {};
    onStatus = (handler: (status: ConnectionStatus) => void) => {
      statusHandlers.add(handler);
      return () => statusHandlers.delete(handler);
    };
    onRuntimeModelUpdate = () => () => {};
    onPairingChange = () => () => {};
    onBotsUpdated = () => () => {};
    onReady = () => () => {};
    onError = () => () => {};
    onChat = this.eventClient.onChat.bind(this.eventClient);
    onTranscript = () => () => {};
    onSessionUpdate = () => () => {};
    onExternalSessionUpdate = () => () => {};
    onSidebarStateUpdate = () => () => {};
    onSessionCleanupUpdate = () => () => {};
    setSessionView = vi.fn();
    hasPendingAttachmentSend = () => false;
    onAttachmentSendChange = () => () => {};
    cancelPendingAttachmentSends = vi.fn();
    onRunStatus = () => () => {};
    onRunCompletion = () => () => {};
    getRunState = inactiveRun;
    restorePendingRun = vi.fn();
    getRunTurnId = () => null;
    getUnsettledRunChatIds = () => [];
    getRunGeneration = () => 0;
    hasUnsettledRun = () => false;
    hasTranscript = () => false;
    canReconcileCanonicalCompletion = () => true;
    reconcileCanonicalCompletion = () => true;
    settleCompletedRunLifecycle = vi.fn();
    fenceCanonicalCompletedTurns = vi.fn();
    getGoalState = () => undefined;
    sendMessage = vi.fn();
    sendSystemCommand = vi.fn().mockResolvedValue(undefined);
    newChat = vi.fn();
    newTemporaryChat = vi.fn();
    attach = attachSpy;
    cancelAutoAttach = vi.fn();
    setBot = setBotSpy;
    setWorkspaceScope = vi.fn();
    setSidebarState = vi.fn();
    requestMutation = vi.fn();
    discardTemporaryChat = vi.fn();
    close = vi.fn();
    updateUrl = vi.fn();
    updateMaxFrameBytes = vi.fn();
    connect = vi.fn();
  }
  return { ...actual, NanobotClient: MockClient };
});

import App from "@/App";

function resetState(): void {
  mockSessions = [];
  mockBotsPayload = {
    bots: [],
    deleted_bots: [],
    default_bot_id: "default",
    default_agents_md: "",
  };
  attachSpy.mockReset();
  createChatSpy.mockReset();
  refreshSpy.mockReset();
  deleteChatSpy.mockReset();
  getSessionAutomationsSpy.mockReset().mockResolvedValue([]);
  setBotSpy.mockReset();
  statusHandlers.clear();
  window.history.replaceState(null, "", "/");
  localStorage.clear();
}

async function loadThreadShell(): Promise<void> {
  await act(async () => {
    await import("@/components/thread/ThreadShell");
  });
}

describe("ChatBot App integration", () => {
  beforeEach(async () => {
    await i18n.changeLanguage("en");
    resetState();
    mockFetchRoutes({ "/api/bots": () => mockBotsPayload });
  });

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it("keeps external and deleted-Bot sessions out of run attach and shows distinct read-only guidance", async () => {
    const research = bot({ id: "research", name: "Research Bot" });
    const ghost = bot({
      id: "ghost",
      name: "Ghost Bot",
      deleted_at: "2026-12-05T01:00:00Z",
    });
    mockBotsPayload = {
      bots: [research],
      deleted_bots: [ghost],
      default_bot_id: "default",
      default_agents_md: "",
    };
    mockSessions = [
      {
        key: "weixin:user-1",
        channel: "weixin",
        chatId: "weixin:user-1",
        createdAt: null,
        updatedAt: null,
        title: "External history",
        preview: "External message",
        runStartedAt: 1,
        botId: "research",
        readOnly: true,
        sourceChannel: "weixin",
      },
      {
        key: "websocket:deleted-chat",
        channel: "websocket",
        chatId: "deleted-chat",
        createdAt: null,
        updatedAt: null,
        title: "Deleted history",
        preview: "Deleted message",
        runStartedAt: 2,
        botId: "ghost",
        botDeleted: true,
        readOnly: true,
      },
      {
        key: "qq:deleted-user",
        channel: "qq",
        chatId: "qq:deleted-user",
        createdAt: null,
        updatedAt: null,
        title: "External deleted history",
        preview: "",
        botId: "ghost",
        botDeleted: true,
        readOnly: true,
        sourceChannel: "qq",
      },
      {
        key: "websocket:active-chat",
        channel: "websocket",
        chatId: "active-chat",
        createdAt: null,
        updatedAt: null,
        title: "Active history",
        preview: "Active message",
        runStartedAt: 3,
        botId: "research",
      },
    ];
    window.history.replaceState(null, "", `/#/chat/${encodeURIComponent("weixin:user-1")}`);

    render(<App />);
    await loadThreadShell();

    const notice = await screen.findByTestId("thread-readonly-notice", {}, { timeout: 5_000 });
    expect(notice).toHaveTextContent("Read-only history");
    expect(notice).toHaveTextContent("weixin");
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Session details" })).not.toBeInTheDocument();
    await waitFor(() => expect(attachSpy).toHaveBeenCalledWith("active-chat"));
    expect(attachSpy).not.toHaveBeenCalledWith("weixin:user-1");
    expect(attachSpy).not.toHaveBeenCalledWith("deleted-chat");

    const externalRow = screen.getByRole("button", { name: "External history" })
      .closest<HTMLElement>("[data-chat-row]")!;
    expect(within(externalRow).queryByRole("button", { name: /Topic actions/ }))
      .not.toBeInTheDocument();
    fireEvent.contextMenu(externalRow);
    expect(screen.queryByRole("menuitem")).not.toBeInTheDocument();

    const externalDeletedRow = screen.getByRole("button", { name: "External deleted history" })
      .closest<HTMLElement>("[data-chat-row]")!;
    expect(within(externalDeletedRow).queryByRole("button", { name: /Topic actions/ }))
      .not.toBeInTheDocument();
    fireEvent.contextMenu(externalDeletedRow);
    expect(screen.queryByRole("menuitem")).not.toBeInTheDocument();
    expect(attachSpy).not.toHaveBeenCalledWith("qq:deleted-user");

    const deletedRow = screen.getByRole("button", { name: "Deleted history" })
      .closest<HTMLElement>("[data-chat-row]")!;
    fireEvent.pointerDown(
      within(deletedRow).getByRole("button", { name: /Topic actions/ }),
      { button: 0 },
    );
    expect(await screen.findByRole("menuitem", { name: "Archive" })).toBeInTheDocument();
    expect(screen.getByRole("menuitem", { name: "Delete" })).toBeInTheDocument();
    expect(screen.queryByRole("menuitem", { name: "Pin" })).not.toBeInTheDocument();
    expect(screen.queryByRole("menuitem", { name: "Rename" })).not.toBeInTheDocument();
    fireEvent.keyDown(document, { key: "Escape" });

    fireEvent.click((await screen.findByText("Deleted history")).closest("button")!);

    await waitFor(() => {
      expect(screen.getByTestId("thread-readonly-notice"))
        .toHaveTextContent("This Bot has been deleted");
    });
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
    expect(setBotSpy).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Active history" }));
    await waitFor(() => expect(screen.getByRole("textbox")).toBeInTheDocument());
    expect(screen.queryByTestId("thread-readonly-notice")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Session details" })).toBeInTheDocument();
  });

  it("uses the merged Bot catalog for sidebar/search and starts a local draft from a Bot group", async () => {
    const research = bot({ id: "research", name: "Research Bot" });
    const ghost = bot({
      id: "ghost",
      name: "Ghost Bot",
      deleted_at: "2026-12-05T01:00:00Z",
    });
    mockBotsPayload = {
      bots: [research],
      deleted_bots: [ghost],
      default_bot_id: "default",
      default_agents_md: "",
    };
    mockSessions = [
      {
        key: "websocket:research-chat",
        channel: "websocket",
        chatId: "research-chat",
        createdAt: null,
        updatedAt: null,
        title: "Research history",
        preview: "Research message",
        botId: "research",
      },
      {
        key: "websocket:ghost-chat",
        channel: "websocket",
        chatId: "ghost-chat",
        createdAt: null,
        updatedAt: null,
        title: "Ghost history",
        preview: "Ghost message",
        botId: "ghost",
        botDeleted: true,
        readOnly: true,
      },
    ];
    window.history.replaceState(null, "", "/#/new");

    render(<App />);
    await loadThreadShell();

    const researchGroup = await waitFor(() => {
      const element = document.querySelector<HTMLElement>(
        '[data-sidebar-bot-group-header="research"]',
      );
      expect(element).not.toBeNull();
      return element!;
    });
    fireEvent.click(within(researchGroup).getByRole("button", { name: "New topic" }));

    const welcome = await screen.findByTestId("bot-welcome-card", {}, { timeout: 5_000 });
    expect(within(welcome).getByText("Research Bot")).toBeInTheDocument();
    expect(createChatSpy).not.toHaveBeenCalled();

    expect(document.querySelector('[data-sidebar-bot-group-header="deleted"]'))
      .toHaveTextContent("Deleted Bots");

    fireEvent.click(screen.getByRole("button", { name: "Search" }));
    const search = await screen.findByRole("textbox", { name: "Search" });
    fireEvent.change(search, { target: { value: "Ghost" } });
    await waitFor(() => {
      expect(document.querySelector("[data-session-search-bot]"))
        .toHaveTextContent("Ghost Bot (Deleted)");
    });
  });
});
