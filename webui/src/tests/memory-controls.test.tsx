import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { ThreadComposer } from "@/components/thread/ThreadComposer";
import type { SessionMemoryState, WebUIIngressLimits } from "@/lib/types";

const ingressLimits: WebUIIngressLimits = {
  transport: { max_frame_bytes: 36 * 1024 * 1024, envelope_reserve_bytes: 64 * 1024 },
  message: { max_text_bytes: 64 * 1024 },
  attachments: {
    max_count: 4,
    max_file_bytes: 6 * 1024 * 1024,
    max_total_bytes: 24 * 1024 * 1024,
    max_video_count: 1,
    max_video_bytes: 20 * 1024 * 1024,
  },
};

function composer(settings: SessionMemoryState) {
  return (
    <ThreadComposer
      ingressLimits={ingressLimits}
      onSend={vi.fn()}
      memorySettings={settings}
      onMemorySettingsChange={vi.fn()}
    />
  );
}

describe("MemoryControls", () => {
  it("renders one optional entry with independently locked switches", async () => {
    const user = userEvent.setup();
    const onMemorySettingsChange = vi.fn();
    const view = render(<ThreadComposer ingressLimits={ingressLimits} onSend={vi.fn()} />);

    expect(screen.queryByRole("button", { name: "Memory settings" })).not.toBeInTheDocument();

    view.rerender(
      <ThreadComposer
        ingressLimits={ingressLimits}
        onSend={vi.fn()}
        memorySettings={{
          use_memory: true,
          generate_memory: true,
          started: false,
          contributed: false,
        }}
        onMemorySettingsChange={onMemorySettingsChange}
      />,
    );
    const trigger = screen.getByRole("button", { name: "Memory settings" });
    expect(screen.getAllByRole("button", { name: "Memory settings" })).toHaveLength(1);

    await user.click(trigger);
    let dialog = await screen.findByRole("dialog", { name: "Memory" });
    const useMemory = within(dialog).getByRole("switch", { name: "Use memory" });
    const contribute = within(dialog).getByRole("switch", { name: "Allow memory generation" });
    expect(useMemory).toBeEnabled();
    expect(contribute).toBeEnabled();

    await user.click(useMemory);
    expect(onMemorySettingsChange).toHaveBeenCalledWith({ use_memory: false });
    await user.click(contribute);
    expect(onMemorySettingsChange).toHaveBeenCalledWith({ generate_memory: false });

    view.rerender(composer({
      use_memory: true, generate_memory: true, started: true, contributed: false,
    }));
    dialog = screen.getByRole("dialog", { name: "Memory" });
    expect(within(dialog).getByRole("switch", { name: "Use memory" })).toBeDisabled();
    expect(within(dialog).getByRole("switch", { name: "Allow memory generation" })).toBeEnabled();

    view.rerender(composer({
      use_memory: true, generate_memory: true, started: false, contributed: true,
    }));
    dialog = screen.getByRole("dialog", { name: "Memory" });
    expect(within(dialog).getByRole("switch", { name: "Use memory" })).toBeEnabled();
    expect(within(dialog).getByRole("switch", { name: "Allow memory generation" })).toBeDisabled();

    view.rerender(composer({
      use_memory: true, generate_memory: true, started: true, contributed: true,
    }));
    dialog = screen.getByRole("dialog", { name: "Memory" });
    expect(within(dialog).getByRole("switch", { name: "Use memory" })).toBeDisabled();
    expect(within(dialog).getByRole("switch", { name: "Allow memory generation" })).toBeDisabled();
    expect(trigger).toBeEnabled();

    await user.click(trigger);
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Memory" })).not.toBeInTheDocument());
    await user.click(trigger);
    expect(await screen.findByRole("dialog", { name: "Memory" })).toBeVisible();
  });
});
