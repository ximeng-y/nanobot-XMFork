import { useCallback, useEffect, useRef, useState } from "react";

import { useProviderModelCatalog } from "@/hooks/useProviderModelCatalog";
import { orderReasoningEfforts, reasoningEffortValues } from "@/lib/provider-model-catalog";
import type { SessionModelOptions, SettingsPayload } from "@/lib/types";
import { useClient } from "@/providers/ClientProvider";

const NO_PROVIDER = {};
const PREFIX = "nanobot.model-options.v1.";
const INHERIT: SessionModelOptions = { reasoning_effort: null, codex_fast_mode: null };
export type ModelOptionsPreference = { preset: string; options: SessionModelOptions };
/** App-level choices for temporary chats; they never reach browser storage. */
export type ModelOptionsEntries = Map<string, ModelOptionsPreference | null>;
export const preferenceKey = (host: string, session: string | null) => `${PREFIX}${JSON.stringify([host, session])}`;

function normalizeOptions(
  options: SessionModelOptions,
  allowed: string[] | null | undefined,
): SessionModelOptions {
  return allowed !== undefined && allowed !== null
    && options.reasoning_effort !== null
    && !allowed.includes(options.reasoning_effort)
    ? { ...options, reasoning_effort: null }
    : options;
}

function readPreference(key: string): ModelOptionsPreference | null {
  try {
    const value = JSON.parse(localStorage.getItem(key) ?? "null");
    const options = value?.options;
    return typeof value?.preset === "string" && options
      && (options.reasoning_effort === null || typeof options.reasoning_effort === "string")
      && (options.codex_fast_mode === null || typeof options.codex_fast_mode === "boolean" || options.codex_fast_mode === "ultrafast")
      ? { preset: value.preset, options: { reasoning_effort: options.reasoning_effort, codex_fast_mode: options.codex_fast_mode } } : null;
  } catch { return null; }
}

function storePreference(key: string, value: ModelOptionsPreference | null) {
  try {
    if (value) localStorage.setItem(key, JSON.stringify(value));
    else localStorage.removeItem(key);
  } catch { /* Browser preferences must not block sending. */ }
}

/** Browser-only choices; the ordinary send is the only gateway persistence boundary. */
export function useSessionModelOptions({
  sessionKey, preset, settings, open, temporary = false, temporaryEntries, storedValue,
}: {
  sessionKey: string | null;
  preset: string;
  settings: SettingsPayload | null;
  open: boolean;
  temporary?: boolean;
  temporaryEntries?: ModelOptionsEntries;
  storedValue?: SessionModelOptions;
}) {
  const { client, token, webuiCapabilities } = useClient();
  const enabled = settings !== null && webuiCapabilities.includes("webui.model-options.v1");
  const host = client.preferenceScope;
  const key = preferenceKey(host, sessionKey);
  const persisted = useRef(new Map<string, ModelOptionsPreference | null>());
  const localTemporary = useRef<ModelOptionsEntries>(new Map());
  // Temporary choices live in an app-level map so navigation keeps them, but never in storage.
  const entries = temporary ? (temporaryEntries ?? localTemporary.current) : persisted.current;
  if (!temporary && !entries.has(key)) entries.set(key, readPreference(key));
  const saved = entries.get(key) ?? null;
  const localOptions = saved?.preset === preset ? saved.options : undefined;
  const configuration = settings?.model_presets.find((entry) => entry.name === preset);
  const capability = configuration?.model_options;
  const allowedEfforts = configuration?.allowed_reasoning_efforts;
  const hasExplicitEfforts = allowedEfforts !== undefined && allowedEfforts !== null;
  const value = normalizeOptions(localOptions ?? storedValue ?? INHERIT, allowedEfforts);
  const pending = useRef(new Map<string, ModelOptionsPreference | null>());
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const flush = useCallback(() => {
    if (timer.current) clearTimeout(timer.current);
    timer.current = null;
    pending.current.forEach((entry, entryKey) => storePreference(entryKey, entry));
    pending.current.clear();
  }, []);
  const [, redraw] = useState(0);
  const remember = useCallback((entryKey: string, entry: ModelOptionsPreference | null) => {
    entries.set(entryKey, entry);
    if (!temporary) {
      pending.current.set(entryKey, entry);
      if (timer.current) clearTimeout(timer.current);
      timer.current = setTimeout(flush, 250);
    }
    redraw((revision) => revision + 1);
  }, [entries, flush, temporary]);
  useEffect(() => {
    if (enabled && saved && saved.preset !== preset) remember(key, null);
  }, [enabled, key, preset, remember, saved]);
  useEffect(() => {
    window.addEventListener("pagehide", flush);
    return () => { window.removeEventListener("pagehide", flush); flush(); };
  }, [flush]);

  const providerName = configuration?.resolved_provider ?? configuration?.provider;
  const provider = settings?.providers.find((entry) => entry.name === providerName);
  const model = configuration?.model ?? "";
  const canLoadCatalog = enabled && !hasExplicitEfforts && !!capability && !!model
    && !!provider?.configured && provider.model_catalog !== "unsupported";
  const { payload, loading, failed } = useProviderModelCatalog({
    revision: provider ?? NO_PROVIDER, token, provider: provider?.name ?? "",
    enabled: canLoadCatalog && open,
  });
  const efforts = orderReasoningEfforts(
    hasExplicitEfforts
      ? allowedEfforts ?? []
      : reasoningEffortValues(payload, model, capability?.reasoning_effort.values),
  );
  // The popover renders its contents before it starts the lazy catalog request.
  const effortsPending = canLoadCatalog && (loading || (!payload && !failed));
  const select = useCallback((options: SessionModelOptions) => {
    if (enabled) remember(key, { preset, options });
  }, [enabled, key, preset, remember]);
  const reset = useCallback((nextPreset: string) => {
    if (enabled) remember(key, { preset: nextPreset, options: INHERIT });
  }, [enabled, key, remember]);
  const moveToSession = useCallback((target: string, sentValue: SessionModelOptions | undefined) => {
    if (!enabled || sessionKey || !sentValue) return;
    const targetKey = preferenceKey(host, target);
    const targetChoice = entries.get(targetKey)
      ?? (temporary ? null : readPreference(targetKey));
    if (!targetChoice) remember(targetKey, { preset, options: sentValue });
    remember(key, null);
    // A completed draft must not be resurrected by a reload before the debounce fires.
    if (!temporary) flush();
  }, [enabled, entries, flush, host, key, preset, remember, sessionKey, temporary]);

  // The Gateway owns persisted options. Omission preserves them; null fields explicitly clear them.
  const sendValue = useCallback(
    () => enabled && localOptions
      ? normalizeOptions(localOptions, allowedEfforts)
      : undefined,
    [allowedEfforts, enabled, localOptions],
  );
  return {
    data: enabled && capability ? { value, capability, efforts, effortsPending } : null,
    select, reset, moveToSession, sendValue,
  };
}
