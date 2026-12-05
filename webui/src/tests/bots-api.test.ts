import { beforeEach, describe, expect, it, vi } from "vitest";

import { fetchBotAvatarBlob, fetchBotAvatarPreviewBlob } from "@/lib/api";

describe("fetchBotAvatarBlob", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("authenticates with a header and keeps the token out of the URL", async () => {
    const response = new Response(new Blob(["svg"], { type: "image/svg+xml" }), {
      status: 200,
      headers: { "content-type": "image/svg+xml" },
    });
    const fetchMock = vi.fn().mockResolvedValue(response);
    vi.stubGlobal("fetch", fetchMock);

    const blob = await fetchBotAvatarBlob(
      "token-for-test",
      "bot/id",
      "v 1",
      "/proxy",
    );
    expect(blob.type).toBe("image/svg+xml");
    expect(fetchMock).toHaveBeenCalledTimes(1);

    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    const parsed = new URL(url, "http://localhost");
    expect(parsed.pathname).toBe("/proxy/api/bots/bot%2Fid/avatar");
    expect(parsed.searchParams.get("v")).toBe("v 1");
    expect(parsed.searchParams.get("token")).toBeNull();
    expect(parsed.search).not.toContain("token-for-test");
    expect((init.headers as Record<string, string>).Authorization).toBe("Bearer token-for-test");
    expect(init.credentials).toBe("same-origin");
  });

  it("review regression: fetches the seed preview with header auth", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response("<svg/>", {
      headers: { "content-type": "image/svg+xml" },
    }));
    vi.stubGlobal("fetch", fetchMock);
    const controller = new AbortController();
    const blob = await fetchBotAvatarPreviewBlob("fixture-token", "seed-123", controller.signal);
    expect(await blob.text()).toBe("<svg/>");
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/bots/avatar/preview?seed=seed-123");
    expect((init.headers as Record<string, string>).Authorization).toBe("Bearer fixture-token");
    expect(init.credentials).toBe("same-origin");
  });

  it("review regression: cancels an in-flight preview request", async () => {
    const controller = new AbortController();
    vi.stubGlobal("fetch", vi.fn((_url, init: RequestInit) => new Promise((_resolve, reject) => {
      init.signal?.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")), { once: true });
    })));
    const pending = fetchBotAvatarPreviewBlob("fixture-token", "seed-123", controller.signal);
    controller.abort();
    await expect(pending).rejects.toThrow("Aborted");
  });
  it.each([
    [401, "text/plain", "HTTP 401"],
    [200, "application/json", "non-SVG avatar preview"],
  ])("review regression: rejects failed or invalid preview responses (%s)", async (status, type, message) => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response("invalid", {
      status, headers: { "content-type": type },
    })));
    await expect(fetchBotAvatarPreviewBlob("fixture-token", "seed")).rejects.toThrow(message);
  });

  it("rejects a non-image response", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response("not an image", {
      status: 200,
      headers: { "content-type": "application/json" },
    })));

    await expect(fetchBotAvatarBlob("token-for-test", "bot-a", "v1")).rejects.toThrow(
      "non-image avatar response",
    );
  });
});
