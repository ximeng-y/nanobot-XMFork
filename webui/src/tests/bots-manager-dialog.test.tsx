import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { BotsManagerDialog } from "@/components/bots/BotsManagerDialog";
import {
  createBot,
  deleteBot,
  duplicateBot,
  fetchBot,
  fetchBotAvatarBlob,
  fetchBotAvatarPreviewBlob,
  syncBotMemory,
  updateBot,
} from "@/lib/api";
import type {
  BotDetail,
  BotMutationInput,
  BotSummary,
} from "@/lib/bots-types";
import type { WebUIMutationTransport } from "@/lib/api";

vi.mock("@/lib/api", () => ({
  fetchBot: vi.fn(),
  fetchBotAvatarBlob: vi.fn(),
  fetchBotAvatarPreviewBlob: vi.fn(),
  createBot: vi.fn(),
  updateBot: vi.fn(),
  duplicateBot: vi.fn(),
  deleteBot: vi.fn(),
  syncBotMemory: vi.fn(),
}));

const transport = {
  requestMutation: vi.fn(),
} as unknown as WebUIMutationTransport;

function summary(overrides: Partial<BotSummary> = {}): BotSummary {
  return {
    id: "bot-a",
    name: "Bot A",
    kind: "custom",
    channel_origin: null,
    avatar: {
      type: "svg",
      file: ".agents/avatar.svg",
      seed: "seed-a",
      version: "v1",
    },
    default_model_preset: "deepseek",
    default_model_missing: false,
    access_mode: "restricted",
    memory: {
      use_global: true,
      contribute_global: false,
      enable_local: true,
    },
    persona_summary: "Test persona",
    bound_channels: [],
    has_local_memory: true,
    created_at: "2026-12-01T00:00:00Z",
    updated_at: "2026-12-01T00:00:00Z",
    deleted_at: null,
    ...overrides,
  };
}

function detail(bot: BotSummary, agentsMd = "# Persona A"): BotDetail {
  return { ...bot, agents_md: agentsMd };
}

function renderDialog(options: {
  bots?: BotSummary[];
  initialCreate?: boolean;
  onChanged?: (bot: BotSummary) => void;
  onCreated?: (bot: BotSummary) => void;
} = {}) {
  return render(
    <BotsManagerDialog
      open
      onOpenChange={vi.fn()}
      bots={options.bots ?? [summary()]}
      defaultAgentsMd="# Default persona"
      modelPresets={[{ name: "deepseek" }, { name: "openai" }]}
      transport={transport}
      token="token-for-test"
      onChanged={options.onChanged}
      onCreated={options.onCreated}
      initialCreate={options.initialCreate}
    />,
  );
}

describe("BotsManagerDialog", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(fetchBotAvatarBlob).mockResolvedValue(
      new Blob(["avatar"], { type: "image/svg+xml" }),
    );
    vi.mocked(fetchBotAvatarPreviewBlob).mockResolvedValue(
      new Blob(["gateway-svg"], { type: "image/svg+xml" }),
    );
    vi.mocked(fetchBot).mockImplementation(async (_token, id) => {
      const name = id === "bot-b" ? "Bot B" : id === "bot-default" ? "Default Bot" : "Bot A";
      return detail(summary({ id, name }), `# Persona ${name}`);
    });
    Object.defineProperty(URL, "createObjectURL", {
      configurable: true,
      value: vi.fn(() => "blob:test-avatar"),
    });
    Object.defineProperty(URL, "revokeObjectURL", {
      configurable: true,
      value: vi.fn(),
    });
  });

  it("loads details and saves the full Bot mutation", async () => {
    const onChanged = vi.fn();
    renderDialog({ onChanged });

    const dialog = screen.getByRole("dialog", { name: "Bot management" });
    expect(within(dialog).getByRole("button", { name: /Bot A/ })).toBeInTheDocument();
    await waitFor(() => expect(screen.getByDisplayValue("# Persona Bot A")).toBeInTheDocument());

    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Renamed Bot" } });
    expect(screen.getByText("Unsaved changes")).toBeInTheDocument();

    const saved = summary({ name: "Renamed Bot" });
    vi.mocked(updateBot).mockResolvedValue({ bot: saved });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));

    await waitFor(() => expect(updateBot).toHaveBeenCalledTimes(1));
    expect(updateBot).toHaveBeenCalledWith(
      transport,
      "bot-a",
      expect.objectContaining({
        name: "Renamed Bot",
        agents_md: "# Persona Bot A",
        default_model_preset: "deepseek",
        access_mode: "restricted",
        memory: {
          use_global: true,
          contribute_global: false,
          enable_local: true,
        },
      }),
    );
    await waitFor(() => expect(onChanged).toHaveBeenCalledWith(saved));
    expect(vi.mocked(updateBot).mock.calls[0][2]).not.toHaveProperty("avatar");
  });

  it("creates from the default persona and reports the new summary", async () => {
    const onCreated = vi.fn();
    vi.mocked(createBot).mockImplementation(async (_transport, input: BotMutationInput) => {
      const avatar = input.avatar.type === "svg"
        ? {
            type: "svg" as const,
            file: ".agents/avatar.svg",
            seed: input.avatar.seed,
            version: "v-new",
          }
        : {
            type: "image" as const,
            file: ".agents/avatar.png",
            seed: null,
            version: "v-new",
          };
      return {
        bot: summary({
          id: "bot-new",
          name: input.name,
          avatar,
          default_model_preset: input.default_model_preset,
          access_mode: input.access_mode,
          memory: input.memory,
        }),
      };
    });

    renderDialog({ bots: [], initialCreate: true, onCreated });
    expect(screen.getByDisplayValue("# Default persona")).toBeInTheDocument();
    await waitFor(() => expect(fetchBotAvatarPreviewBlob).toHaveBeenCalledTimes(1));
    const previewSeed = vi.mocked(fetchBotAvatarPreviewBlob).mock.calls[0][1];
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Fresh Bot" } });
    fireEvent.click(screen.getByRole("button", { name: "Create Bot" }));

    await waitFor(() => expect(createBot).toHaveBeenCalledTimes(1));
    expect(createBot).toHaveBeenCalledWith(
      transport,
      expect.objectContaining({
        name: "Fresh Bot",
        agents_md: "# Default persona",
        avatar: { type: "svg", seed: previewSeed },
      }),
    );
    await waitFor(() => expect(onCreated).toHaveBeenCalledWith(
      expect.objectContaining({ id: "bot-new", name: "Fresh Bot" }),
    ));
  });

  it("duplicates through the server without copying form data", async () => {
    const onCreated = vi.fn();
    const duplicated = summary({ id: "bot-copy", name: "Bot A 副本" });
    vi.mocked(duplicateBot).mockResolvedValue({ bot: duplicated });

    renderDialog({ onCreated });
    await waitFor(() => expect(screen.getByDisplayValue("# Persona Bot A")).toBeInTheDocument());
    fireEvent.click(screen.getByRole("button", { name: "Duplicate Bot" }));

    await waitFor(() => expect(duplicateBot).toHaveBeenCalledWith(transport, "bot-a"));
    await waitFor(() => expect(onCreated).toHaveBeenCalledWith(duplicated));
  });

  it("review regression: keeps edits when duplicate is cancelled and copies the saved version after confirmation", async () => {
    const duplicated = summary({ id: "bot-copy", name: "Saved Bot copy" });
    vi.mocked(duplicateBot).mockResolvedValue({ bot: duplicated });
    vi.mocked(fetchBot).mockImplementation(async (_token, id) => id === "bot-copy"
      ? detail(duplicated, "# Persona Saved Bot copy")
      : detail(summary(), "# Persona Bot A"));
    renderDialog();
    await screen.findByDisplayValue("# Persona Bot A");
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Unsaved name" } });
    fireEvent.change(screen.getByLabelText("Persona instructions"), { target: { value: "Unsaved persona" } });
    fireEvent.click(screen.getByRole("button", { name: "Duplicate Bot" }));
    expect(screen.getByText(/Duplicating uses the saved Bot version/)).toBeInTheDocument();
    expect(duplicateBot).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Keep editing" }));
    expect(screen.getByLabelText("Name")).toHaveValue("Unsaved name");
    expect(screen.getByLabelText("Persona instructions")).toHaveValue("Unsaved persona");
    expect(screen.getByText("Unsaved changes")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Duplicate Bot" }));
    fireEvent.click(screen.getByRole("button", { name: "Discard and continue" }));
    await waitFor(() => expect(duplicateBot).toHaveBeenCalledWith(transport, "bot-a"));
    expect(updateBot).not.toHaveBeenCalled();
    await screen.findByDisplayValue("# Persona Saved Bot copy");
    expect(screen.getByLabelText("Name")).toHaveValue("Saved Bot copy");
  });

  it("review regression: renames an image Bot without reading or resending its existing image", async () => {
    const imageBot = summary({ avatar: { type: "image", file: ".agents/avatar.png", seed: null, version: "missing" } });
    vi.mocked(fetchBot).mockResolvedValue(detail(imageBot, "# Persona Bot A"));
    vi.mocked(fetchBotAvatarBlob).mockRejectedValue(new Error("missing image"));
    vi.mocked(updateBot).mockResolvedValue({ bot: { ...imageBot, name: "Renamed image Bot" } });
    renderDialog({ bots: [imageBot] });
    await screen.findByDisplayValue("# Persona Bot A");
    // 普通头像组件可读取图片用于展示；保存操作不能再次下载或重传。
    await waitFor(() => expect(fetchBotAvatarBlob).toHaveBeenCalledTimes(2));
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Renamed image Bot" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(updateBot).toHaveBeenCalledTimes(1));
    expect(fetchBotAvatarBlob).toHaveBeenCalledTimes(2);
    expect(vi.mocked(updateBot).mock.calls[0][2]).not.toHaveProperty("avatar");
    await screen.findByText("Bot saved.");
  });

  it("review regression: sends an avatar update when a new PNG is explicitly chosen", async () => {
    const imageAvatar = { type: "image" as const, file: ".agents/avatar.png", seed: null, version: "new-image" };
    vi.mocked(updateBot).mockResolvedValue({ bot: summary({ avatar: imageAvatar }) });
    renderDialog();
    await screen.findByDisplayValue("# Persona Bot A");
    const file = new File([new Uint8Array([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a])], "chosen.png", { type: "image/png" });
    fireEvent.change(document.querySelector<HTMLInputElement>('input[type="file"]')!, {
      target: { files: [file] },
    });
    await screen.findByText("Unsaved changes");
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(updateBot).toHaveBeenCalledWith(transport, "bot-a",
      expect.objectContaining({ avatar: { type: "image", filename: "chosen.png", content_base64: "iVBORw0KGgo=" } })));
  });

  it("review regression: uses the saved SVG until an explicit refresh previews and saves a gateway seed", async () => {
    const savedBlob = new Blob(["saved-svg"], { type: "image/svg+xml" });
    const gatewayBlob = new Blob(["gateway-svg"], { type: "image/svg+xml" });
    vi.mocked(fetchBotAvatarBlob).mockResolvedValue(savedBlob);
    vi.mocked(fetchBotAvatarPreviewBlob).mockResolvedValue(gatewayBlob);
    const legacySeed = "legacy seed:+";
    const legacyBot = summary({
      avatar: {
        type: "svg",
        file: ".agents/avatar.svg",
        seed: legacySeed,
        version: "v-legacy",
      },
    });
    vi.mocked(fetchBot).mockResolvedValue(detail(legacyBot, "# Persona Bot A"));
    let previewCount = 0;
    vi.mocked(URL.createObjectURL).mockImplementation((blob) => {
      return blob === gatewayBlob ? `blob:gateway-${++previewCount}` : "blob:saved-avatar";
    });
    vi.mocked(updateBot).mockResolvedValue({ bot: { ...legacyBot, name: "Renamed Bot" } });
    renderDialog({ bots: [legacyBot] });
    await screen.findByDisplayValue("# Persona Bot A");
    const preview = within(screen.getByTestId("bot-avatar-preview"));
    await waitFor(() => expect(preview.getByAltText("Bot A")).toHaveAttribute("src", "blob:saved-avatar"));
    expect(fetchBotAvatarPreviewBlob).not.toHaveBeenCalled();
    expect(fetchBotAvatarBlob).toHaveBeenCalledWith(
      "token-for-test",
      "bot-a",
      "v-legacy",
      "",
      expect.anything(),
    );

    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Renamed Bot" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(updateBot).toHaveBeenCalledTimes(1));
    expect(vi.mocked(updateBot).mock.calls[0][2]).not.toHaveProperty("avatar");
    expect(fetchBotAvatarPreviewBlob).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Refresh random" }));
    await waitFor(() => expect(fetchBotAvatarPreviewBlob).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(preview.getByAltText("Renamed Bot")).toHaveAttribute("src", "blob:gateway-1"));
    const seed = vi.mocked(fetchBotAvatarPreviewBlob).mock.calls[0][1];
    expect(seed).not.toBe(legacySeed);
    expect(URL.createObjectURL).toHaveBeenCalledWith(gatewayBlob);
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(updateBot).toHaveBeenCalledTimes(2));
    expect(vi.mocked(updateBot).mock.calls[1][2]).toEqual(
      expect.objectContaining({
        avatar: { type: "svg", seed },
      }),
    );
  });

  it("review regression: shows a failed explicit preview and can retry with a new seed", async () => {
    vi.mocked(fetchBotAvatarPreviewBlob).mockRejectedValueOnce(new Error("preview unavailable"));
    renderDialog();
    await screen.findByDisplayValue("# Persona Bot A");
    expect(fetchBotAvatarPreviewBlob).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Refresh random" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Avatar preview failed");
    const preview = within(screen.getByTestId("bot-avatar-preview"));
    expect(preview.queryByRole("img")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Refresh random" }));
    await waitFor(() => expect(fetchBotAvatarPreviewBlob).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(preview.getByAltText("Bot A")).toHaveAttribute("src", "blob:test-avatar"));
    expect(screen.queryByText(/Avatar preview failed/)).not.toBeInTheDocument();
  });

  it("keeps the delete workspace checkbox off by default and sends the choice", async () => {
    const deleted = summary();
    vi.mocked(deleteBot).mockResolvedValue({ bot: deleted });

    renderDialog();
    await waitFor(() => expect(screen.getByDisplayValue("# Persona Bot A")).toBeInTheDocument());
    fireEvent.click(screen.getByRole("button", { name: "Delete Bot" }));

    const confirm = await screen.findByRole("alertdialog", { name: "Delete this Bot?" });
    const checkbox = within(confirm).getByRole("checkbox", {
      name: /Also delete the Bot's disk workspace/,
    });
    expect(checkbox).not.toBeChecked();
    fireEvent.click(checkbox);
    fireEvent.click(within(confirm).getByRole("button", { name: "Delete Bot" }));

    await waitFor(() => expect(deleteBot).toHaveBeenCalledWith(transport, "bot-a", true));
  });

  it("protects default and channel-bound Bots from deletion", async () => {
    const bound = summary({
      id: "bot-bound",
      name: "Bound Bot",
      bound_channels: ["telegram"],
    });
    const defaultBot = summary({
      id: "bot-default",
      name: "Default Bot",
      kind: "default",
    });
    vi.mocked(fetchBot).mockImplementation(async (_token, id) => (
      detail(id === "bot-default" ? defaultBot : bound, `# Persona ${id}`)
    ));
    renderDialog({ bots: [bound, defaultBot] });

    await waitFor(() => expect(screen.getByDisplayValue("# Persona bot-bound")).toBeInTheDocument());
    expect(screen.getByRole("button", { name: "Delete Bot" })).toBeDisabled();
    expect(screen.getByText("This Bot is bound to enabled channels: telegram.")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Default Bot/ }));
    await waitFor(() => expect(screen.getByDisplayValue("# Persona bot-default")).toBeInTheDocument());
    expect(screen.getByRole("button", { name: "Delete Bot" })).toBeDisabled();
    expect(screen.getByText("The default Bot cannot be deleted.")).toBeInTheDocument();
  });

  it("syncs local memory using the selected mode and shows the result", async () => {
    vi.mocked(syncBotMemory).mockResolvedValue({
      status: "ok",
      summary: "Merged 2 files",
      commit_sha: "abc123",
    });
    renderDialog();
    await waitFor(() => expect(screen.getByDisplayValue("# Persona Bot A")).toBeInTheDocument());

    fireEvent.click(screen.getByRole("button", { name: "Sync memory to global" }));
    const syncDialog = await screen.findByRole("alertdialog", { name: "Sync Bot memory to global" });
    fireEvent.click(within(syncDialog).getByRole("radio", {
      name: /Overwrite global memory/,
    }));
    fireEvent.click(within(syncDialog).getByRole("button", { name: "Start sync" }));

    await waitFor(() => expect(syncBotMemory).toHaveBeenCalledWith(transport, "bot-a", "overwrite"));
    expect(await within(syncDialog).findByText("Sync completed.")).toBeInTheDocument();
    expect(within(syncDialog).getByText("Summary: Merged 2 files")).toBeInTheDocument();
    expect(within(syncDialog).getByText("Backup commit: abc123")).toBeInTheDocument();
  });

  it("confirms before discarding unsaved edits when switching Bots", async () => {
    renderDialog({ bots: [summary(), summary({ id: "bot-b", name: "Bot B" })] });
    await waitFor(() => expect(screen.getByDisplayValue("# Persona Bot A")).toBeInTheDocument());
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Draft name" } });
    fireEvent.click(screen.getByRole("button", { name: /Bot B/ }));

    const confirm = await screen.findByRole("alertdialog", { name: "Discard unsaved changes?" });
    expect(fetchBot).toHaveBeenCalledTimes(1);
    fireEvent.click(within(confirm).getByRole("button", { name: "Discard and continue" }));

    await waitFor(() => expect(fetchBot).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(screen.getByDisplayValue("# Persona Bot B")).toBeInTheDocument());
  });

  it("rejects images larger than 2 MiB before upload", async () => {
    renderDialog();
    await waitFor(() => expect(screen.getByDisplayValue("# Persona Bot A")).toBeInTheDocument());
    const input = screen.getByLabelText("Choose image");
    const tooLarge = new File(
      ["x".repeat(2 * 1024 * 1024 + 1)],
      "too-large.png",
      { type: "image/png" },
    );
    fireEvent.change(input, { target: { files: [tooLarge] } });
    expect(await screen.findByText("The image exceeds the 2 MiB limit.")).toBeInTheDocument();
  });
});
