import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { fetchBots } from "@/lib/api";
import type { BotsPayload } from "@/lib/bots-types";
import type { NanobotClient } from "@/lib/nanobot-client";

type BotsScope = {
  client: NanobotClient;
  token: string;
};

interface BotsState {
  scope: BotsScope;
  catalog: BotsPayload | null;
  loading: boolean;
  error: Error | null;
}

function asError(reason: unknown): Error {
  return reason instanceof Error ? reason : new Error(String(reason));
}

export function useBots(
  client: NanobotClient,
  token: string,
  onBotsUpdated?: () => void,
) {
  const scope = useMemo(() => ({ client, token }), [client, token]);
  const scopeRef = useRef(scope);
  scopeRef.current = scope;
  const onBotsUpdatedRef = useRef(onBotsUpdated);
  onBotsUpdatedRef.current = onBotsUpdated;
  const requestIdRef = useRef(0);
  const [state, setState] = useState<BotsState>(() => ({
    scope,
    catalog: null,
    loading: true,
    error: null,
  }));

  const refresh = useCallback(async (): Promise<void> => {
    const requestScope = scopeRef.current;
    const requestId = ++requestIdRef.current;
    setState((current) => current.scope === requestScope
      ? { ...current, loading: true, error: null }
      : { scope: requestScope, catalog: null, loading: true, error: null });

    try {
      const catalog = await fetchBots(requestScope.token);
      if (requestIdRef.current !== requestId || scopeRef.current !== requestScope) return;
      setState({ scope: requestScope, catalog, loading: false, error: null });
    } catch (reason) {
      if (requestIdRef.current !== requestId || scopeRef.current !== requestScope) return;
      setState((current) => current.scope === requestScope
        ? { ...current, loading: false, error: asError(reason) }
        : { scope: requestScope, catalog: null, loading: false, error: asError(reason) });
    }
  }, []);

  useEffect(() => {
    const unsubscribeReady = client.onReady(() => {
      void refresh();
    });
    const unsubscribeBots = client.onBotsUpdated(() => {
      void refresh();
      onBotsUpdatedRef.current?.();
    });
    void refresh();

    return () => {
      requestIdRef.current += 1;
      unsubscribeReady();
      unsubscribeBots();
    };
  }, [client, refresh, scope]);

  const current = state.scope === scope ? state : null;
  return {
    catalog: current?.catalog ?? null,
    loading: current?.loading ?? true,
    error: current?.error ?? null,
    refresh,
  };
}
