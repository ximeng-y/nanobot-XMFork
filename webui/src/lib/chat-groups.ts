import type { BotSummary } from "@/lib/bots-types";
import { deriveTitle } from "@/lib/format";
import type { ChatSummary, SidebarSortMode } from "@/lib/types";
import { normalizeWorkspacePath, projectNameFromPath, sameWorkspacePath } from "@/lib/workspace";

export const COLLAPSED_CHATS_VISIBLE_COUNT = 8;
export const DEFAULT_BOT_ID = "default";

export interface SessionGroup {
  id: string;
  label: string;
  sessions: ChatSummary[];
  kind?: "project" | "bot";
  projectPath?: string;
  projectKey?: string;
  updatedAt?: string | null;
  botId?: string | null;
  botName?: string | null;
  botDeleted?: boolean;
  botLocked?: boolean;
  botAvatarVersion?: string;
  botAvatarSeed?: string | null;
  channelLabel?: string | null;
  /** 分组内会话的渠道去重列表，供行内提示判断是否为混合渠道分组。 */
  channels?: string[];
  sessionCount?: number;
}

export interface ChatGroupLabels {
  pinned: string;
  all: string;
  today: string;
  yesterday: string;
  earlier: string;
  archived: string;
  projects: string;
  fallbackTitle: string;
  defaultBot: string;
  deletedBots: string;
}

export interface ChatGroupingOptions {
  pinnedKeys: string[];
  archivedKeys: string[];
  titleOverrides: Record<string, string>;
  projectNameOverrides: Record<string, string>;
  sessionOrder: string[];
  /** Manual Bot group order; unlisted Bots fall back to the automatic order. */
  botOrder?: string[];
  showArchived: boolean;
  sort: SidebarSortMode;
  defaultWorkspacePath?: string | null;
  bots?: readonly BotSummary[];
}

export interface SessionBotIdentity {
  id: string;
  name: string;
  deleted: boolean;
  locked: boolean;
  channel?: string;
  avatarVersion?: string;
  avatarSeed?: string | null;
  summary?: BotSummary;
}

export function buildBotLookup(
  bots?: readonly BotSummary[],
): ReadonlyMap<string, BotSummary> {
  return new Map((bots ?? []).map((bot) => [bot.id, bot]));
}

export function shouldGroupSessionsByBot(
  sessions: readonly ChatSummary[],
  bots?: readonly BotSummary[],
): boolean {
  return bots !== undefined || sessions.some((session) => (
    Boolean(session.botId)
    || Boolean(session.botName)
    || Boolean(session.botDeleted)
    || Boolean(session.botLocked)
    || Boolean(session.sourceChannel)
  ));
}

export function resolveSessionBot(
  session: ChatSummary,
  botLookup: ReadonlyMap<string, BotSummary>,
  defaultBotName = "Default Bot",
): SessionBotIdentity {
  const id = session.botId?.trim() || DEFAULT_BOT_ID;
  const summary = botLookup.get(id);
  const name = summary?.name.trim()
    || session.botName?.trim()
    || (id === DEFAULT_BOT_ID ? defaultBotName : id);
  const channel = session.sourceChannel?.trim()
    || summary?.channel_origin?.trim()
    || summary?.bound_channels.find((value) => value.trim())?.trim()
    || undefined;
  return {
    id,
    name,
    deleted: session.botDeleted === true || Boolean(summary?.deleted_at),
    locked: session.botLocked === true,
    channel,
    avatarVersion: summary?.avatar.version,
    avatarSeed: summary?.avatar.seed,
    summary,
  };
}

export function groupSessions(
  sessions: ChatSummary[],
  labels: ChatGroupLabels,
  options: ChatGroupingOptions,
): SessionGroup[] {
  if (shouldGroupSessionsByBot(sessions, options.bots)) {
    return groupSessionsByBot(sessions, labels, options);
  }
  if (sessions.some((session) => session.workspaceScope?.project_path)) {
    return groupSessionsByProject(sessions, labels, options);
  }

  const now = new Date();
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const startOfYesterday = startOfToday - 24 * 60 * 60 * 1000;
  const buckets = new Map<string, ChatSummary[]>();
  const pinned = new Set(options.pinnedKeys);
  const archived = new Set(options.archivedKeys);

  const pinnedSessions: ChatSummary[] = [];
  const archivedSessions: ChatSummary[] = [];
  const normalSessions: ChatSummary[] = [];

  for (const session of sessions) {
    if (archived.has(session.key)) {
      if (options.showArchived) archivedSessions.push(session);
      continue;
    }
    if (pinned.has(session.key)) {
      pinnedSessions.push(session);
      continue;
    }
    if (options.sort === "title_asc" || options.sort === "manual") {
      normalSessions.push(session);
      continue;
    }
    const timestamp = Date.parse(session.updatedAt ?? session.createdAt ?? "");
    const label = Number.isFinite(timestamp) && timestamp >= startOfToday
      ? labels.today
      : Number.isFinite(timestamp) && timestamp >= startOfYesterday
        ? labels.yesterday
        : labels.earlier;
    const bucket = buckets.get(label) ?? [];
    bucket.push(session);
    buckets.set(label, bucket);
  }

  const groups: SessionGroup[] = [labels.today, labels.yesterday, labels.earlier]
    .map((label) => ({
      id: `date:${label}`,
      label,
      sessions: sortSessions(
        buckets.get(label) ?? [],
        options.sort,
        options.titleOverrides,
        options.sessionOrder,
      ),
    }))
    .filter((group) => group.sessions.length > 0);

  if ((options.sort === "title_asc" || options.sort === "manual") && normalSessions.length) {
    groups.push({
      id: "date:all",
      label: labels.all,
      sessions: sortSessions(
        normalSessions,
        options.sort,
        options.titleOverrides,
        options.sessionOrder,
      ),
    });
  }
  if (pinnedSessions.length) {
    groups.unshift({
      id: "pinned",
      label: labels.pinned,
      sessions: sortSessions(
        pinnedSessions,
        options.sort,
        options.titleOverrides,
        options.sessionOrder,
      ),
    });
  }
  if (archivedSessions.length) {
    groups.push({
      id: "archived",
      label: labels.archived,
      sessions: sortSessions(
        archivedSessions,
        options.sort,
        options.titleOverrides,
        options.sessionOrder,
      ),
    });
  }
  return groups;
}

export function limitGroups(
  groups: SessionGroup[],
  limit: number,
  activeKey: string | null,
  collapsedGroups: Record<string, boolean>,
): SessionGroup[] {
  let remaining = Math.max(0, limit);
  let activeVisible = !activeKey;
  const out: SessionGroup[] = [];

  for (const group of groups) {
    if (isCollapsedProject(group, collapsedGroups)) {
      out.push({ ...group, sessions: [] });
      continue;
    }
    const visible = remaining > 0
      ? group.sessions.slice(0, remaining)
      : [];
    remaining -= visible.length;
    if (activeKey && visible.some((session) => session.key === activeKey)) {
      activeVisible = true;
    }
    if (visible.length > 0) {
      out.push({ ...group, sessions: visible });
    }
  }

  if (activeVisible || !activeKey) return out;

  for (const group of groups) {
    if (isCollapsedProject(group, collapsedGroups)) continue;
    const active = group.sessions.find((session) => session.key === activeKey);
    if (!active) continue;
    const existing = out.find((item) => item.id === group.id);
    if (existing) {
      existing.sessions = [...existing.sessions, active];
    } else {
      out.push({ ...group, sessions: [active] });
    }
    return out;
  }

  return out;
}

export function isCollapsedProject(
  group: SessionGroup,
  collapsedGroups: Record<string, boolean>,
): boolean {
  return (
    (group.kind === "project" || group.kind === "bot")
    && Boolean(collapsedGroups[group.id])
  );
}

export function isFoldableChatsGroup(group: SessionGroup): boolean {
  return group.id === "workspace:chats" || group.id === "date:all";
}

export function isFoldedChatsGroup(
  group: SessionGroup,
  collapsedGroups: Record<string, boolean>,
): boolean {
  return (
    isFoldableChatsGroup(group)
    && group.sessions.length > COLLAPSED_CHATS_VISIBLE_COUNT
    && collapsedGroups[group.id] !== false
  );
}

export function visibleSessionsForGroup(
  group: SessionGroup,
  activeKey: string | null,
  collapsedGroups: Record<string, boolean>,
): ChatSummary[] {
  if (!isFoldedChatsGroup(group, collapsedGroups)) {
    return group.sessions;
  }
  const visible = group.sessions.slice(0, COLLAPSED_CHATS_VISIBLE_COUNT);
  if (!activeKey || visible.some((session) => session.key === activeKey)) {
    return visible;
  }
  const active = group.sessions.find((session) => session.key === activeKey);
  return active ? [...visible, active] : visible;
}

export function displayTitle(
  session: Pick<ChatSummary, "key" | "title" | "preview">,
  titleOverrides: Record<string, string>,
  fallbackTitle: string,
): string {
  return (
    titleOverrides[session.key]?.trim()
    || session.title?.trim()
    || deriveTitle(session.preview, fallbackTitle)
  );
}

function groupSessionsByBot(
  sessions: ChatSummary[],
  labels: ChatGroupLabels,
  options: ChatGroupingOptions,
): SessionGroup[] {
  const pinned = new Set(options.pinnedKeys);
  const archived = new Set(options.archivedKeys);
  const botLookup = buildBotLookup(options.bots);
  const pinnedSessions: ChatSummary[] = [];
  const archivedSessions: ChatSummary[] = [];
  const deletedSessions: ChatSummary[] = [];
  const buckets = new Map<string, {
    id: string;
    name: string;
    deleted: boolean;
    locked: boolean;
    avatarVersion?: string;
    avatarSeed?: string | null;
    channels: Set<string>;
    sessions: ChatSummary[];
    updatedAt: string | null;
  }>();

  for (const session of sessions) {
    const bot = resolveSessionBot(session, botLookup, labels.defaultBot);
    if (archived.has(session.key)) {
      if (options.showArchived) archivedSessions.push(session);
      continue;
    }
    if (pinned.has(session.key)) {
      pinnedSessions.push(session);
      continue;
    }
    if (bot.deleted) {
      deletedSessions.push(session);
      continue;
    }
    const bucket = buckets.get(bot.id) ?? {
      id: bot.id,
      name: bot.name,
      deleted: false,
      locked: bot.locked,
      avatarVersion: bot.avatarVersion,
      avatarSeed: bot.avatarSeed,
      channels: new Set<string>(),
      sessions: [],
      updatedAt: null,
    };
    if (bot.channel) bucket.channels.add(bot.channel);
    bucket.locked ||= bot.locked;
    bucket.sessions.push(session);
    const candidate = session.updatedAt ?? session.createdAt ?? null;
    if (isNewerDate(candidate, bucket.updatedAt)) {
      bucket.updatedAt = candidate;
    }
    buckets.set(bot.id, bucket);
  }

  const groups: SessionGroup[] = Array.from(buckets.values()).map((bucket) => {
    const channels = Array.from(bucket.channels);
    return {
      id: `bot:${bucket.id}`,
      label: bucket.name,
      kind: "bot" as const,
      botId: bucket.id,
      botName: bucket.name,
      botDeleted: false,
      botLocked: bucket.locked,
      botAvatarVersion: bucket.avatarVersion,
      botAvatarSeed: bucket.avatarSeed,
      channelLabel: channels.join(" / ") || null,
      channels,
      updatedAt: bucket.updatedAt,
      sessionCount: bucket.sessions.length,
      sessions: sortSessions(
        bucket.sessions,
        options.sort,
        options.titleOverrides,
        options.sessionOrder,
      ),
    };
  });

  const botOrderIndex = new Map(
    (options.botOrder ?? []).map((botId, index) => [botId, index]),
  );
  groups.sort((a, b) => {
    // A manual order wins for the Bots it names; the rest keep the automatic order.
    const aIndex = a.botId ? botOrderIndex.get(a.botId) : undefined;
    const bIndex = b.botId ? botOrderIndex.get(b.botId) : undefined;
    if (aIndex !== undefined && bIndex !== undefined && aIndex !== bIndex) {
      return aIndex - bIndex;
    }
    if (aIndex !== undefined && bIndex === undefined) return -1;
    if (aIndex === undefined && bIndex !== undefined) return 1;
    const defaultOrder = Number(a.botId !== DEFAULT_BOT_ID)
      - Number(b.botId !== DEFAULT_BOT_ID);
    if (defaultOrder !== 0) return defaultOrder;
    const timeOrder = dateToTime(b.updatedAt) - dateToTime(a.updatedAt);
    if (timeOrder !== 0) return timeOrder;
    return a.label.localeCompare(b.label, "en", {
      numeric: true,
      sensitivity: "base",
    });
  });

  if (pinnedSessions.length) {
    groups.unshift({
      id: "pinned",
      label: labels.pinned,
      sessions: sortSessions(
        pinnedSessions,
        options.sort,
        options.titleOverrides,
        options.sessionOrder,
      ),
    });
  }
  if (archivedSessions.length) {
    groups.push({
      id: "archived",
      label: labels.archived,
      sessions: sortSessions(
        archivedSessions,
        options.sort,
        options.titleOverrides,
        options.sessionOrder,
      ),
    });
  }
  if (deletedSessions.length) {
    const channels = channelsForSessions(deletedSessions, botLookup, labels.defaultBot);
    groups.push({
      id: "bot:deleted",
      label: labels.deletedBots,
      kind: "bot",
      botId: null,
      botDeleted: true,
      channelLabel: channels.join(" / ") || null,
      channels,
      sessionCount: deletedSessions.length,
      sessions: sortSessions(
        deletedSessions,
        options.sort,
        options.titleOverrides,
        options.sessionOrder,
      ),
    });
  }
  return groups;
}

function channelsForSessions(
  sessions: readonly ChatSummary[],
  botLookup: ReadonlyMap<string, BotSummary>,
  defaultBotName: string,
): string[] {
  const channels = new Set<string>();
  for (const session of sessions) {
    const channel = resolveSessionBot(session, botLookup, defaultBotName).channel;
    if (channel) channels.add(channel);
  }
  return Array.from(channels);
}

function groupSessionsByProject(
  sessions: ChatSummary[],
  labels: Pick<ChatGroupLabels, "all">,
  options: ChatGroupingOptions,
): SessionGroup[] {
  const archived = new Set(options.archivedKeys);
  const conversations: ChatSummary[] = [];
  const buckets = new Map<string, {
    path?: string;
    label: string;
    sessions: ChatSummary[];
    updatedAt: string | null;
  }>();

  for (const session of sessions) {
    if (archived.has(session.key) && !options.showArchived) {
      continue;
    }
    const scope = session.workspaceScope;
    const path = scope?.project_path || "";
    if (!path || sameWorkspacePath(path, options.defaultWorkspacePath)) {
      conversations.push(session);
      continue;
    }
    const key = normalizeWorkspacePath(path);
    const label = options.projectNameOverrides[key]?.trim()
      || scope?.project_name?.trim()
      || projectNameFromPath(path);
    const bucket = buckets.get(key) ?? {
      path,
      label,
      sessions: [],
      updatedAt: null,
    };
    bucket.sessions.push(session);
    const candidate = session.updatedAt ?? session.createdAt ?? null;
    if (isNewerDate(candidate, bucket.updatedAt)) {
      bucket.updatedAt = candidate;
    }
    buckets.set(key, bucket);
  }

  const pinned = new Set(options.pinnedKeys);
  const groups: SessionGroup[] = Array.from(buckets.entries()).map(([key, bucket]) => ({
    id: `project:${key}`,
    label: bucket.label,
    kind: "project" as const,
    projectPath: bucket.path,
    projectKey: key,
    updatedAt: bucket.updatedAt,
    sessions: sortProjectSessions(
      bucket.sessions,
      options.sort,
      options.titleOverrides,
      options.sessionOrder,
      pinned,
      archived,
    ),
  }));

  if (conversations.length) {
    const chatsUpdatedAt = conversations.reduce<string | null>(
      (best, s) => {
        const candidate = s.updatedAt ?? s.createdAt ?? null;
        return isNewerDate(candidate, best) ? candidate : best;
      },
      null,
    );
    groups.push({
      id: "workspace:chats",
      label: labels.all,
      updatedAt: chatsUpdatedAt,
      sessions: sortProjectSessions(
        conversations,
        options.sort,
        options.titleOverrides,
        options.sessionOrder,
        pinned,
        archived,
      ),
    });
  }

  groups.sort((a, b) => {
    const timeOrder = dateToTime(b.updatedAt) - dateToTime(a.updatedAt);
    if (timeOrder !== 0) return timeOrder;
    return a.label.localeCompare(b.label, "en", {
      numeric: true,
      sensitivity: "base",
    });
  });

  return groups;
}

function sortProjectSessions(
  sessions: ChatSummary[],
  sort: SidebarSortMode,
  titleOverrides: Record<string, string>,
  sessionOrder: string[],
  pinned: Set<string>,
  archived: Set<string>,
): ChatSummary[] {
  return sortSessions(sessions, sort, titleOverrides, sessionOrder).sort((a, b) => {
    const pinOrder = Number(pinned.has(b.key)) - Number(pinned.has(a.key));
    if (pinOrder !== 0) return pinOrder;
    const archiveOrder = Number(archived.has(a.key)) - Number(archived.has(b.key));
    if (archiveOrder !== 0) return archiveOrder;
    return 0;
  });
}

export function sortSessions(
  sessions: ChatSummary[],
  sort: SidebarSortMode,
  titleOverrides: Record<string, string>,
  sessionOrder: string[],
): ChatSummary[] {
  const copy = [...sessions];
  const order = new Map(sessionOrder.map((key, index) => [key, index]));
  copy.sort((a, b) => {
    if (sort === "manual") {
      const aIndex = order.get(a.key);
      const bIndex = order.get(b.key);
      if (aIndex !== undefined && bIndex !== undefined) return aIndex - bIndex;
      if (aIndex === undefined && bIndex !== undefined) return -1;
      if (aIndex !== undefined && bIndex === undefined) return 1;
      return sessionTime(b, "updatedAt") - sessionTime(a, "updatedAt");
    }
    if (sort === "title_asc") {
      const titleOrder = titleForSort(a, titleOverrides).localeCompare(
        titleForSort(b, titleOverrides),
        "en",
        { numeric: true, sensitivity: "base" },
      );
      if (titleOrder !== 0) return titleOrder;
      return sessionTime(b, "updatedAt") - sessionTime(a, "updatedAt");
    }
    const aTime = sessionTime(a, sort === "created_desc" ? "createdAt" : "updatedAt");
    const bTime = sessionTime(b, sort === "created_desc" ? "createdAt" : "updatedAt");
    return bTime - aTime;
  });
  return copy;
}

function isNewerDate(a: string | null, b: string | null): boolean {
  return dateToTime(a) > dateToTime(b);
}

function dateToTime(value: string | null | undefined): number {
  const ts = Date.parse(value ?? "");
  return Number.isFinite(ts) ? ts : 0;
}

function titleForSort(
  session: ChatSummary,
  titleOverrides: Record<string, string>,
): string {
  return (
    titleOverrides[session.key]?.trim()
    || session.title?.trim()
    || deriveTitle(session.preview, "new chat")
  ).toLocaleLowerCase("en");
}

function sessionTime(session: ChatSummary, field: "createdAt" | "updatedAt"): number {
  const ts = Date.parse(session[field] ?? "");
  return Number.isFinite(ts) ? ts : 0;
}
