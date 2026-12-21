import type { InteractiveUiRepairRequest, InteractiveUiRepairResponse } from "@/lib/types";
export type { InteractiveUiRepairRequest, InteractiveUiRepairResponse } from "@/lib/types";
export type InteractiveUiPalette = Record<string, string>;

export interface InteractiveUiMessageMeta {
  messageId: string;
  turnId?: string;
  nodeId?: string;
  rawContent: string;
  readonly: boolean;
  blockOffset?: number;
  completed?: boolean;
}

export interface InteractiveUiActions {
  messageSources?: ReadonlyMap<string, { content: string; blockOffset: number }>;
  completedTurnIds?: ReadonlySet<string>;
  chatId: string;
  storageScope: string;
  fillComposer(sourceKey: string, text: string): void;
  submitFromCard(sourceKey: string, text: string): void;
  repairCard(request: InteractiveUiRepairRequest): Promise<InteractiveUiRepairResponse>;
  canRepair: boolean;
  readonly?: boolean;
}

export type IframeToHostMessage = { channel: "nanobot-ui-html"; instanceId: string } & (
  | { type: "ui:ready" | "ui:resize"; height: number }
  | { type: "ui:error"; kind: string; message: string; line?: number; column?: number }
  | { type: "ui:fill" | "ui:copy"; text: string }
  | { type: "ui:submit"; text: string; proof: string }
  | { type: "ui:openExternal"; url: string; proof: string }
  | { type: "ui:saveState"; state: unknown }
  | { type: "ui:stateFlushed"; flushId: string }
);
