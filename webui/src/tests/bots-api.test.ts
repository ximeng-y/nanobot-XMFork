import { beforeEach, describe, expect, it, vi } from "vitest";

import { fetchBotAvatarBlob } from "@/lib/api";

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
