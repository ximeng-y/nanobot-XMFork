import { createContext } from "react";
import type { InteractiveUiActions, InteractiveUiMessageMeta } from "./types";

export const InteractiveUiActionsContext = createContext<InteractiveUiActions | null>(null);
export const InteractiveUiMessageContext = createContext<InteractiveUiMessageMeta | null>(null);
