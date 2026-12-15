import { useId, useState } from "react";

import type { ActivityDisclosure } from "./ActivityStep";

/**
 * Row-owned disclosure state for a tool activity row.
 *
 * Each row keeps its own state so expanding one call never touches its
 * neighbours. Callers that need to coordinate rows (the folded command-check
 * group) pass `controlled` instead.
 */
export function useActivityDisclosure(
  enabled: boolean,
  controlled?: { expanded: boolean; onChange: (expanded: boolean) => void },
): ActivityDisclosure | undefined {
  const id = useId();
  const [localExpanded, setLocalExpanded] = useState(false);
  const expanded = controlled ? controlled.expanded : localExpanded;
  const onActivate = () => {
    if (controlled) controlled.onChange(!expanded);
    else setLocalExpanded((value) => !value);
  };
  return enabled ? { expanded, onActivate, controlsId: id } : undefined;
}
