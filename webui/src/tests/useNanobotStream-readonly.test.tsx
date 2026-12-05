import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useNanobotStream } from "@/hooks/useNanobotStream";
import * as api from "@/lib/api";
import type { NanobotClient } from "@/lib/nanobot-client";
import type { UIMessage } from "@/lib/types";
import { webuiThreadCache } from "@/lib/webui-thread-cache";
import { ClientProvider } from "@/providers/ClientProvider";
import { canonicalThreadPayload } from "./thread-test-payload";

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api")>();
  return {
    ...actual,
    fetchWebuiThread: vi.fn(),
    fetchWebuiThreadTraceDetail: vi.fn(),
  };
});

const EMPTY_MESSAGES: UIMessage[] = [];

function fakeClient() {
  const externalSessionUpdateHandlers = new Set<(sessionKey: string) => void>();
  const client = {
    status: "open" as const,
    onStatus: vi.fn(() => () => {}),
    onError: vi.fn(() => () => {}),
    onSessionUpdate: vi.fn(() => () => {}),
    onRunCompletion: vi.fn(() => () => {}),
    onExternalSessionUpdate: vi.fn((handler: (sessionKey: string) => void) => {
      externalSessionUpdateHandlers.add(handler);
      return () => externalSessionUpdateHandlers.delete(handler);
    }),
    onTranscript: vi.fn(() => () => {}),
    attach: vi.fn(),
    sendMessage: vi.fn(() => true),
  };
  return {
    client,
    emitExternalSessionUpdate(sessionKey: string) {
      externalSessionUpdateHandlers.forEach((handler) => handler(sessionKey));
    },
  };
}

function wrap(client: ReturnType<typeof fakeClient>["client"]) {
  return function Wrapper({ children }: { children: ReactNode }) {
    return (
      <ClientProvider
        client={client as unknown as NanobotClient}
        token="tok"
      >
        {children}
      </ClientProvider>
    );
  };
}

describe("useNanobotStream read-only history", () => {
  beforeEach(() => {
    vi.mocked(api.fetchWebuiThread).mockReset();
    vi.mocked(api.fetchWebuiThreadTraceDetail).mockReset();
    webuiThreadCache.clear();
  });

  it("uses the full HTTP session key and refreshes only for its external update", async () => {
    const sessionKey = "wechat:official-account:group-1";
    vi.mocked(api.fetchWebuiThread)
      .mockResolvedValueOnce(canonicalThreadPayload({
        schemaVersion: 3,
        messages: [{ id: "initial", role: "assistant", content: "Initial", createdAt: 1 }],
      }))
      .mockResolvedValueOnce(canonicalThreadPayload({
        schemaVersion: 3,
        messages: [{ id: "refreshed", role: "assistant", content: "Refreshed", createdAt: 2 }],
      }));
    const fake = fakeClient();
    const { result } = renderHook(
      () => useNanobotStream(
        "wechat:colliding-chat-id",
        EMPTY_MESSAGES,
        false,
        undefined,
        undefined,
        [],
        { key: sessionKey, readOnly: true },
      ),
      { wrapper: wrap(fake.client) },
    );

    await waitFor(() => expect(result.current.messages[0]?.content).toBe("Initial"));
    expect(api.fetchWebuiThread).toHaveBeenCalledWith(
      "tok",
      sessionKey,
      expect.objectContaining({ direction: "latest", limit: 40 }),
    );
    expect(result.current.messagesKey).toBe(sessionKey);
    expect(result.current.send("blocked")).toBeNull();
    expect(fake.client.onTranscript).not.toHaveBeenCalled();
    expect(fake.client.attach).not.toHaveBeenCalled();
    expect(fake.client.sendMessage).not.toHaveBeenCalled();

    const readsBeforeUnrelatedUpdate = vi.mocked(api.fetchWebuiThread).mock.calls.length;
    await act(async () => {
      fake.emitExternalSessionUpdate(`${sessionKey}:suffix`);
      await Promise.resolve();
    });
    expect(api.fetchWebuiThread).toHaveBeenCalledTimes(readsBeforeUnrelatedUpdate);

    await act(async () => {
      fake.emitExternalSessionUpdate(sessionKey);
    });
    await waitFor(() => expect(result.current.messages[0]?.content).toBe("Refreshed"));
    expect(api.fetchWebuiThread).toHaveBeenCalledTimes(readsBeforeUnrelatedUpdate + 1);
    expect(api.fetchWebuiThread).toHaveBeenLastCalledWith(
      "tok",
      sessionKey,
      expect.objectContaining({ direction: "latest", limit: 40 }),
    );
  });

  it("keeps HTTP paging and trace reads on the session key", async () => {
    const sessionKey = "telegram:-100:topic-1";
    vi.mocked(api.fetchWebuiThread)
      .mockResolvedValueOnce(canonicalThreadPayload({
        schemaVersion: 3,
        messages: [{ id: "latest", role: "user", content: "Latest", createdAt: 2 }],
        page: { before_cursor: "older", has_more_before: true },
      }))
      .mockResolvedValueOnce(canonicalThreadPayload({
        schemaVersion: 3,
        messages: [{ id: "older", role: "user", content: "Older", createdAt: 1 }],
        page: { before_cursor: null, has_more_before: false },
      }));
    vi.mocked(api.fetchWebuiThreadTraceDetail).mockResolvedValue({
      message_id: "trace",
      events: [],
    });
    const fake = fakeClient();
    const { result } = renderHook(
      () => useNanobotStream(
        "telegram:unrelated-webui-id",
        EMPTY_MESSAGES,
        false,
        undefined,
        undefined,
        [],
        { key: sessionKey, readOnly: true },
      ),
      { wrapper: wrap(fake.client) },
    );

    await waitFor(() => expect(result.current.messages[0]?.content).toBe("Latest"));
    await act(async () => {
      await result.current.loadOlder();
    });
    expect(api.fetchWebuiThread).toHaveBeenLastCalledWith(
      "tok",
      sessionKey,
      expect.objectContaining({ before: "older", limit: 120 }),
    );
    expect(result.current.messages.map((message) => message.content)).toEqual(["Older", "Latest"]);

    await act(async () => {
      await result.current.loadTraceDetails(["trace"]);
    });
    expect(api.fetchWebuiThreadTraceDetail).toHaveBeenCalledWith("tok", sessionKey, "trace");
  });
});
