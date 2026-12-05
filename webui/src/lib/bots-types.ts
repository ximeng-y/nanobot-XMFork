export type BotKind = "default" | "custom" | "channel";
export type BotAccessMode = "restricted" | "full";
export type BotSyncMemoryMode = "merge" | "overwrite";

export interface BotAvatar {
  type: "svg" | "image";
  file: string;
  seed: string | null;
  version: string;
}

export type BotAvatarInput =
  | { type: "svg"; seed: string }
  | { type: "image"; filename: string; content_base64: string };

export interface BotMemorySettings {
  use_global: boolean;
  contribute_global: boolean;
  enable_local: boolean;
}

export interface BotSummary {
  id: string;
  name: string;
  kind: BotKind;
  channel_origin: string | null;
  avatar: BotAvatar;
  default_model_preset: string | null;
  default_model_missing: boolean;
  access_mode: BotAccessMode;
  memory: BotMemorySettings;
  persona_summary: string;
  bound_channels: string[];
  has_local_memory: boolean;
  created_at: string;
  updated_at: string;
  deleted_at: string | null;
}

export interface BotDetail extends BotSummary {
  agents_md: string;
}

export interface BotsPayload {
  bots: BotSummary[];
  deleted_bots: BotSummary[];
  default_bot_id: "default";
  default_agents_md: string;
}

export interface BotMutationInput {
  name: string;
  agents_md: string;
  avatar: BotAvatarInput;
  default_model_preset: string | null;
  access_mode: BotAccessMode;
  memory: BotMemorySettings;
}

export interface BotMutationPayload {
  bot: BotSummary;
}

export interface BotSyncMemoryPayload {
  status: string;
  summary?: string;
  error?: string;
  commit_sha?: string;
}
