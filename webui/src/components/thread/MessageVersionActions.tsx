import {
  ChevronLeft,
  ChevronRight,
  GitBranch,
  Pencil,
  RotateCcw,
} from "lucide-react";
import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import type { UIMessage } from "@/lib/types";

const NON_ANSWER_KINDS = new Set(["trace", "compaction"]);

export interface MessageVersionActionsProps {
  message: UIMessage;
  disabled?: boolean;
  onEdit?: () => void;
  onRetry?: () => void;
  onSelectVersion?: (nodeId: string) => void;
  onFork?: () => void;
}

export function MessageVersionActions({
  message,
  disabled = false,
  onEdit,
  onRetry,
  onSelectVersion,
  onFork,
}: MessageVersionActionsProps) {
  const { t } = useTranslation();
  const isUser = message.role === "user";
  const isAssistantAnswer = message.role === "assistant"
    && !NON_ANSWER_KINDS.has(message.kind ?? "")
    && message.content.trim().length > 0;
  if (!message.nodeId || (!isUser && !isAssistantAnswer)) return null;

  const versionIds = message.versionIds ?? [];
  const versionIndex = Math.max(1, message.versionIndex ?? 1);
  const versionCount = Math.max(versionIndex, message.versionCount ?? versionIds.length, 1);
  const previousNodeId = versionIndex > 1 ? versionIds[versionIndex - 2] : undefined;
  const nextNodeId = versionIndex < versionCount ? versionIds[versionIndex] : undefined;
  const canEdit = Boolean(onEdit) && !message.readonly && (isUser || isAssistantAnswer);
  const canRetry = Boolean(onRetry) && isAssistantAnswer && message.canRetry === true
    && !message.readonly;
  const showVersions = versionCount > 1 && Boolean(onSelectVersion);

  return (
    <div
      className={cn(
        "mt-1 flex min-h-7 flex-wrap items-center gap-1 px-1",
        isUser && "justify-end",
        "text-xs text-muted-foreground",
      )}
      data-message-version-actions
    >
      {canEdit ? (
        <Button
          type="button"
          size="sm"
          variant="ghost"
          className="h-7 gap-1.5 px-2"
          disabled={disabled}
          onClick={onEdit}
        >
          <Pencil className="size-3.5" />
          {t("thread.messageEdit")}
        </Button>
      ) : null}
      {canRetry ? (
        <Button
          type="button"
          size="sm"
          variant="ghost"
          className="h-7 gap-1.5 px-2"
          disabled={disabled}
          onClick={onRetry}
        >
          <RotateCcw className="size-3.5" />
          {t("thread.messageRetry")}
        </Button>
      ) : null}
      {showVersions ? (
        <div className="inline-flex items-center gap-0.5">
          <Button
            type="button"
            size="sm"
            variant="ghost"
            className="size-7 p-0"
            disabled={disabled || !previousNodeId}
            aria-label={t("thread.messageVersionPrevious")}
            title={t("thread.messageVersionPrevious")}
            onClick={() => {
              if (previousNodeId) onSelectVersion?.(previousNodeId);
            }}
          >
            <ChevronLeft className="size-4" />
          </Button>
          <span className="min-w-10 text-center tabular-nums">
            {t("thread.messageVersion", { index: versionIndex, count: versionCount })}
          </span>
          <Button
            type="button"
            size="sm"
            variant="ghost"
            className="size-7 p-0"
            disabled={disabled || !nextNodeId}
            aria-label={t("thread.messageVersionNext")}
            title={t("thread.messageVersionNext")}
            onClick={() => {
              if (nextNodeId) onSelectVersion?.(nextNodeId);
            }}
          >
            <ChevronRight className="size-4" />
          </Button>
        </div>
      ) : null}
      {message.readonly ? (
        <span className="px-1 text-xs text-muted-foreground">
          {t("thread.messageReadonly")}
        </span>
      ) : null}
      {onFork ? (
        <Button
          type="button"
          size="sm"
          variant="ghost"
          className="h-7 gap-1.5 px-2"
          onClick={onFork}
        >
          <GitBranch className="size-3.5" />
          {t("thread.messageFork")}
        </Button>
      ) : null}
    </div>
  );
}
