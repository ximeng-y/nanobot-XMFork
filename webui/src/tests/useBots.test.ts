import { act, renderHook, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useBots } from "@/hooks/useBots";
import * as api from "@/lib/api";
import type { BotsPayload } from "@/lib/bots-types";
import type { NanobotClient } from "@/lib/nanobot-client";

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api")>();
  return { ...actual, fetchBots: vi.fn() };
});

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => { resolve = done; });
  return { promise, resolve };
}

function fakeClient() {
  const readyHandlers = new Set<() => void>();
  const botsUpdatedHandlers = new Set<() => void>();
  return {
    client: {
      onReady: (handler: () => void) => {
        readyHandlers.add(handler);
        return () => readyHandlers.delete(handler);
      },
      onBotsUpdated: (handler: () => void) => {
        botsUpdatedHandlers.add(handler);
        return () => botsUpdatedHandlers.delete(handler);
      },
    } as unknown as NanobotClient,
    emitBotsUpdated: () => {
      for (const handler of botsUpdatedHandlers) handler();
    },
  };
}

function catalog(id: string, name: string): BotsPayload {
  return {
    bots: [{
      id,
      name,
      kind: "custom",
      channel_origin: null,
      avatar: { type: "svg", file: "", seed: "seed", version: "v1" },
      default_model_preset: null,
      default_model_missing: false,
      access_mode: "restricted",
      memory: { use_global: true, contribute_global: false, enable_local: false },
      persona_summary: "",
      bound_channels: [],
      has_local_memory: false,
      created_at: "2026-12-05T00:00:00Z",
      updated_at: "2026-12-05T00:00:00Z",
      deleted_at: null,
    }],
    deleted_bots: [],
    default_bot_id: "default",
    default_agents_md: `# ${name}`,
  };
}

describe("useBots", () => {
  beforeEach(() => {
    vi.mocked(api.fetchBots).mockReset();
  });

  it("keeps the Bot catalog scoped to the authenticated connection", async () => {
    const first = deferred<BotsPayload>();
    const second = deferred<BotsPayload>();
    vi.mocked(api.fetchBots)
      .mockReturnValueOnce(first.promise)
      .mockReturnValueOnce(second.promise);
    const { client } = fakeClient();
    const { result, rerender } = renderHook(
      ({ token }) => useBots(client, token),
      { initialProps: { token: "first-token" } },
    );

    await waitFor(() => expect(api.fetchBots).toHaveBeenCalledWith("first-token"));
    expect(result.current.catalog).toBeNull();
    rerender({ token: "second-token" });
    expect(result.current.catalog).toBeNull();
    await waitFor(() => expect(api.fetchBots).toHaveBeenCalledWith("second-token"));

    await act(async () => {
      first.resolve(catalog("old-bot", "Old Bot"));
      await first.promise;
    });
    expect(result.current.catalog).toBeNull();

    await act(async () => {
      second.resolve(catalog("new-bot", "New Bot"));
      await second.promise;
    });
    expect(result.current.catalog?.bots[0]?.name).toBe("New Bot");
  });

  it("refreshes the catalog and notifies the session owner on bots_updated", async () => {
    vi.mocked(api.fetchBots)
      .mockResolvedValueOnce(catalog("first-bot", "First Bot"))
      .mockResolvedValueOnce(catalog("second-bot", "Second Bot"));
    const { client, emitBotsUpdated } = fakeClient();
    const onBotsUpdated = vi.fn();
    const { result } = renderHook(() => useBots(client, "token", onBotsUpdated));

    await waitFor(() => expect(result.current.catalog?.bots[0]?.name).toBe("First Bot"));
    act(() => emitBotsUpdated());

    await waitFor(() => expect(result.current.catalog?.bots[0]?.name).toBe("Second Bot"));
    expect(api.fetchBots).toHaveBeenCalledTimes(2);
    expect(onBotsUpdated).toHaveBeenCalledTimes(1);
  });
});
