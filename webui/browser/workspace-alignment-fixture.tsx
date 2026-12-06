import { useState } from "react";
import { ThreadComposer } from "@/components/thread/ThreadComposer";
import { ComposerUsagePopover } from "@/components/thread/ComposerUsagePopover";
import type { BotSummary } from "@/lib/bots-types";
import type { WorkspaceScopePayload } from "@/lib/types";
import { ingressLimitsFixture } from "./ingress-limits-fixture";

const initialScope: WorkspaceScopePayload = { project_path: "/workspace", access_mode: "full" };
const defaultBot: BotSummary = {
  id: "default",
  name: "Default Bot",
  kind: "default",
  channel_origin: null,
  avatar: { type: "svg", file: "", seed: "workspace-alignment", version: "v1" },
  default_model_preset: "default",
  default_model_missing: false,
  access_mode: "full",
  memory: { use_global: true, contribute_global: false, enable_local: false },
  persona_summary: "",
  bound_channels: [],
  has_local_memory: false,
  created_at: "2026-12-05T00:00:00Z",
  updated_at: "2026-12-05T00:00:00Z",
  deleted_at: null,
};

export function WorkspaceAlignmentFixture({ parameters }: { parameters: URLSearchParams }) {
  const [scope, setScope] = useState(initialScope);
  const [bot, setBot] = useState(defaultBot);
  return <main className="mx-auto w-full max-w-5xl px-4 pt-24" style={{ maxWidth: parameters.has("containerWidth") ? Number(parameters.get("containerWidth")) : undefined }}>
    <ComposerUsagePopover context={parameters.has("usage") ? { contextTokens: 500, contextWindowTokens: 1000 } : null} rounds={[]}>
      {(renderContextUsage) => <ThreadComposer variant={parameters.get("composerVariant") === "thread" ? "thread" : "hero"}
        onSend={() => {}} workspaceScope={scope}
        renderContextUsage={renderContextUsage}
        ingressLimits={ingressLimitsFixture}
        onWorkspaceScopeChange={setScope}
        bots={[defaultBot]} selectedBot={bot} onBotSelect={setBot} />}
    </ComposerUsagePopover>
  </main>;
}
