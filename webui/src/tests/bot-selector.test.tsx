import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { BotSelector, BotWelcomeCard } from "@/components/bots/BotSelector";
import type { BotSummary } from "@/lib/bots-types";

function botSummary(overrides: Partial<BotSummary> = {}): BotSummary {
  return {
    id: "default",
    name: "Default Bot",
    kind: "default",
    channel_origin: null,
    avatar: { type: "svg", file: "", seed: "default", version: "v1" },
    default_model_preset: null,
    default_model_missing: false,
    access_mode: "restricted",
    memory: { use_global: true, contribute_global: false, enable_local: false },
    persona_summary: "Default persona",
    bound_channels: [],
    has_local_memory: false,
    created_at: "2026-12-05T00:00:00Z",
    updated_at: "2026-12-05T00:00:00Z",
    deleted_at: null,
    ...overrides,
  };
}

describe("BotSelector", () => {
  it("shows the current Bot, selects another, and opens Bot creation", async () => {
    const user = userEvent.setup();
    const defaultBot = botSummary();
    const researchBot = botSummary({
      id: "research",
      name: "Research Bot",
      channel_origin: "telegram",
    });
    const onSelect = vi.fn();
    const onCreate = vi.fn();
    render(
      <BotSelector
        bots={[defaultBot, researchBot]}
        selectedBot={defaultBot}
        onSelect={onSelect}
        onCreate={onCreate}
      />,
    );

    await user.click(screen.getByRole("button", { name: "Choose Bot. Current: Default Bot" }));
    expect(screen.getByRole("menuitemradio", { name: /Default Bot/ })).toHaveAttribute("aria-checked", "true");
    expect(screen.getByRole("menuitemradio", { name: /Research Bot/ })).toHaveAttribute("aria-checked", "false");
    expect(screen.getByText("telegram")).toBeInTheDocument();
    await user.click(screen.getByRole("menuitemradio", { name: /Research Bot/ }));
    expect(onSelect).toHaveBeenCalledWith(researchBot);

    await user.click(screen.getByRole("button", { name: "Choose Bot. Current: Default Bot" }));
    await user.click(screen.getByRole("menuitem", { name: "New Bot" }));
    expect(onCreate).toHaveBeenCalledOnce();
  });

  it("keeps a locked Bot visible without opening selection", async () => {
    const user = userEvent.setup();
    const defaultBot = botSummary();
    render(
      <BotSelector
        bots={[defaultBot]}
        selectedBot={defaultBot}
        locked
        onSelect={vi.fn()}
      />,
    );

    const selector = screen.getByRole("button", { name: "Current Bot: Default Bot" });
    expect(selector).toBeDisabled();
    await user.click(selector);
    expect(screen.queryByRole("menu")).not.toBeInTheDocument();
  });
});

describe("BotWelcomeCard", () => {
  it("shows the Bot identity, persona summary, and inherited model", () => {
    const bot = botSummary({
      id: "writer",
      name: "Writer Bot",
      persona_summary: "Drafts concise product copy.",
    });
    render(<BotWelcomeCard bot={bot} modelLabel="DeepSeek Flash" />);

    expect(screen.getByRole("img", { name: "Writer Bot" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Writer Bot" })).toBeInTheDocument();
    expect(screen.getByText("Drafts concise product copy.")).toBeInTheDocument();
    expect(screen.getByText("Model: DeepSeek Flash")).toBeInTheDocument();
  });
});
