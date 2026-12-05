import { render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  BotAvatar,
  buildSeedAvatarSvg,
} from "@/components/bots/BotAvatar";
import { fetchBotAvatarBlob } from "@/lib/api";

vi.mock("@/lib/api", () => ({
  fetchBotAvatarBlob: vi.fn(),
}));

describe("BotAvatar", () => {
  let createdUrl: string;

  beforeEach(() => {
    vi.clearAllMocks();
    createdUrl = "blob:bot-avatar";
    Object.defineProperty(URL, "createObjectURL", {
      configurable: true,
      value: vi.fn(() => createdUrl),
    });
    Object.defineProperty(URL, "revokeObjectURL", {
      configurable: true,
      value: vi.fn(),
    });
  });

  it("loads the authenticated avatar into a managed blob URL", async () => {
    const blob = new Blob(["avatar"], { type: "image/svg+xml" });
    vi.mocked(fetchBotAvatarBlob).mockResolvedValue(blob);

    const view = render(
      <BotAvatar
        botId="bot-a"
        version="v2"
        seed="fallback-seed"
        token="token-for-test"
        base="/proxy"
        name="Bot A"
      />,
    );
    const image = screen.getByRole("img", { name: "Bot A" });
    await waitFor(() => expect(image).toHaveAttribute("src", createdUrl));

    expect(fetchBotAvatarBlob).toHaveBeenCalledWith(
      "token-for-test",
      "bot-a",
      "v2",
      "/proxy",
      expect.any(AbortSignal),
    );
    expect(image.getAttribute("src")).not.toContain("token-for-test");

    view.unmount();
    expect(URL.revokeObjectURL).toHaveBeenCalledWith(createdUrl);
  });

  it("uses the deterministic SVG fallback when the avatar request fails", async () => {
    vi.mocked(fetchBotAvatarBlob).mockRejectedValue(new Error("missing"));
    render(
      <BotAvatar
        botId="bot-a"
        version="v2"
        seed="fallback-seed"
        token="token-for-test"
        name="Fallback Bot"
      />,
    );

    const image = screen.getByRole("img", { name: "Fallback Bot" });
    await waitFor(() => expect(fetchBotAvatarBlob).toHaveBeenCalled());
    expect(image.getAttribute("src")).toMatch(/^data:image\/svg\+xml/);
  });

  it("escapes seed-generated SVG and never exposes executable markup", () => {
    const dataUrl = buildSeedAvatarSvg('<script>alert("x")</script>');
    const svg = decodeURIComponent(dataUrl.slice(dataUrl.indexOf(",") + 1));
    expect(svg).toContain('viewBox="0 0 64 64"');
    expect(svg).not.toContain("<script");
    expect(svg).not.toContain("onload");
  });
});
