import type { BotAccessMode } from "./bots-types";

export type { BotAccessMode } from "./bots-types";

export interface BotSessionFields {
  botId?: string | null;
  botName?: string | null;
  botDeleted?: boolean;
  botLocked?: boolean;
  readOnly?: boolean;
  sourceChannel?: string;
}

export interface BotSelection {
  botId: string;
  accessMode?: BotAccessMode;
}

export function readBotSessionFields(value: object): BotSessionFields | undefined {
  const row = value as Record<string, unknown>;
  const fields: BotSessionFields = {};
  if (row.bot_id === null || typeof row.bot_id === "string") fields.botId = row.bot_id;
  if (row.bot_name === null || typeof row.bot_name === "string") fields.botName = row.bot_name;
  if (typeof row.bot_deleted === "boolean") fields.botDeleted = row.bot_deleted;
  if (typeof row.bot_locked === "boolean") fields.botLocked = row.bot_locked;
  if (typeof row.read_only === "boolean") fields.readOnly = row.read_only;
  if (typeof row.source_channel === "string") fields.sourceChannel = row.source_channel;
  return Object.keys(fields).length > 0 ? fields : undefined;
}
