import { useEffect, useId, useRef, useState } from "react";
import { Check, ChevronDown, ChevronRight, CircleDashed } from "lucide-react";
import { useTranslation } from "react-i18next";

import { formControlFocusClassName } from "@/components/ui/form-control";
import { StreamingLabelSheen } from "@/components/ui/streaming-label-sheen";
import { cn } from "@/lib/utils";

import { ActivityStep } from "./ActivityStep";
import { compactReasoningPreview } from "./reasoning-preview";

export function ReasoningRow({
  text,
  streaming,
  className,
  collapsible = false,
}: {
  text: string;
  streaming: boolean;
  className?: string;
  collapsible?: boolean;
}) {
  const { t } = useTranslation();
  const bodyId = useId();
  const [open, setOpen] = useState(false);
  const fallback = streaming
    ? t("message.reasoningStreaming", { defaultValue: "Thinking…" })
    : t("message.reasoning", { defaultValue: "Thinking" });
  const preview = compactReasoningPreview(text) || fallback;
  // CSS ellipsis still lays out the full string, including the animated copy.
  const truncated = preview.length > 512;
  const label = truncated
    ? preview.slice(0, 512).replace(/[\uD800-\uDBFF]$/, "") + "…"
    : preview;

  if (collapsible) {
    return (
      <div className={cn("min-w-0 py-0.5 text-[13px] leading-5", className)}>
        <button
          type="button"
          data-thread-disclosure=""
          aria-expanded={open}
          aria-controls={bodyId}
          className={cn(
            "grid w-full min-w-0 grid-cols-[1.125rem_minmax(0,1fr)_0.875rem] items-center gap-1.5",
            "rounded-sm text-start",
            formControlFocusClassName,
          )}
          onClick={() => setOpen((value) => !value)}
        >
          <span className="flex h-5 shrink-0 items-start justify-center pt-[3px]">
            <ReasoningMarker streaming={streaming} />
          </span>
          <StreamingLabelSheen
            active={streaming && !truncated}
            className="min-w-0 truncate font-medium italic text-muted-foreground/78"
          >
            {label}
          </StreamingLabelSheen>
          {open
            ? <ChevronDown className="h-3.5 w-3.5 shrink-0 text-muted-foreground/60" aria-hidden />
            : <ChevronRight className="h-3.5 w-3.5 shrink-0 text-muted-foreground/60" aria-hidden />}
        </button>
        {open ? (
          <div
            id={bodyId}
            data-testid="reasoning-body"
            className="ms-[1.625rem] mt-1 min-w-0 whitespace-pre-wrap break-words text-[13px] italic leading-5 text-muted-foreground/78"
          >
            {text || fallback}
          </div>
        ) : null}
      </div>
    );
  }
  return (
    <ActivityStep
      marker={<ReasoningMarker streaming={streaming} />}
      active={streaming}
      animateLabel={!truncated}
      tone={streaming ? "active" : "success"}
      label={label}
      labelClassName="italic text-muted-foreground/78"
      contentClassName="overflow-hidden"
      className={className}
    />
  );
}

function ReasoningMarker({ streaming }: { streaming: boolean }) {
  const wasStreamingRef = useRef(streaming);
  const [justCompleted, setJustCompleted] = useState(false);

  useEffect(() => {
    if (wasStreamingRef.current && !streaming) {
      setJustCompleted(true);
      const timeout = window.setTimeout(() => setJustCompleted(false), 300);
      wasStreamingRef.current = streaming;
      return () => window.clearTimeout(timeout);
    }
    wasStreamingRef.current = streaming;
    return undefined;
  }, [streaming]);

  if (streaming) {
    return (
      <CircleDashed
        data-testid="activity-reasoning-marker"
        data-state="thinking"
        className="h-3.5 w-3.5 shrink-0 animate-spin text-muted-foreground/55"
        strokeWidth={1.8}
        aria-hidden
      />
    );
  }
  return (
    <span
      data-testid="activity-reasoning-marker"
      data-state="done"
      className={cn(
        "grid h-3.5 w-3.5 shrink-0 place-items-center rounded-full border border-emerald-500/28 text-emerald-500/78",
        "bg-emerald-500/[0.035] transition-[border-color,background-color,box-shadow,transform] duration-300 ease-out",
        justCompleted
          && "animate-in fade-in-0 zoom-in-75 shadow-[0_0_0_3px_rgba(16,185,129,0.10)] motion-reduce:animate-none",
      )}
      aria-hidden
    >
      <Check
        className={cn(
          "h-2.5 w-2.5 stroke-[2.4]",
          justCompleted && "animate-in fade-in-0 zoom-in-50 duration-300 motion-reduce:animate-none",
        )}
      />
    </span>
  );
}
