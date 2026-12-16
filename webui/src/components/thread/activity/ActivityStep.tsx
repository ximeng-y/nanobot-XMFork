import { useRef, useState, type CSSProperties, type ReactNode } from "react";
import { ChevronDown, ChevronRight, type LucideIcon } from "lucide-react";

import { StreamingLabelSheen } from "@/components/ui/streaming-label-sheen";
import { formControlFocusClassName } from "@/components/ui/form-control";
import { HoverHint, Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";

export type ActivityStepTone = "neutral" | "active" | "success" | "error";

/** Row-owned disclosure state, shared by every row component that expands details. */
export interface ActivityDisclosure {
  expanded: boolean;
  onActivate: () => void;
  controlsId: string;
}

export interface ActivityStepProps {
  icon?: LucideIcon;
  marker?: ReactNode;
  markerLabel?: string;
  showMarker?: boolean;
  label: ReactNode;
  detail?: string;
  detailClassName?: string;
  tooltipContent?: ReactNode;
  ariaLabel?: string;
  active?: boolean;
  animateLabel?: boolean;
  tone?: ActivityStepTone;
  className?: string;
  contentClassName?: string;
  labelClassName?: string;
  markerClassName?: string;
  style?: CSSProperties;
  /** Makes the whole row the disclosure trigger. Omit it to keep the row plain text. */
  disclosure?: ActivityDisclosure;
  /** Control placed at the row end when the row itself is not a trigger. */
  trailing?: ReactNode;
}

export function ActivityStep({
  icon: Icon,
  marker,
  markerLabel,
  showMarker = true,
  label,
  detail,
  detailClassName,
  tooltipContent,
  ariaLabel,
  active = false,
  animateLabel = true,
  tone = active ? "active" : "neutral",
  className,
  contentClassName,
  labelClassName,
  markerClassName,
  style,
  disclosure,
  trailing,
}: ActivityStepProps) {
  const lineRef = useRef<HTMLElement | null>(null);
  const [hintOpen, setHintOpen] = useState(false);
  const textLabel = typeof label === "string" ? [label, detail].filter(Boolean).join("\n") : undefined;
  const activityMarker = (
    <span
      data-activity-marker=""
      className={cn(
        "flex h-5 w-[1.125rem] shrink-0 items-start justify-center pt-[3px]",
        markerLabel && ["rounded-sm", formControlFocusClassName],
      )}
      aria-hidden={markerLabel ? undefined : true}
      role={markerLabel ? "img" : undefined}
      aria-label={markerLabel}
      tabIndex={markerLabel ? 0 : undefined}
    >
      {marker ?? (
        <span
          className={cn(
            "grid h-3.5 w-3.5 place-items-center transition-colors",
            tone === "error" ? "text-destructive/[0.78]" : "text-muted-foreground",
            markerClassName,
          )}
        >
          {Icon ? <Icon className="h-3.5 w-3.5" strokeWidth={1.75} aria-hidden /> : null}
        </span>
      )}
    </span>
  );
  const content = (
    <span className={cn("flex min-w-0 flex-1 items-baseline", detail && "gap-2")}>
      <StreamingLabelSheen
        active={active && animateLabel}
        className={cn(
          "min-w-0 truncate font-medium",
          detail ? "max-w-[70%] shrink-0" : "flex-1",
          tone === "error" ? "text-destructive/[0.78]" : "text-muted-foreground",
          labelClassName,
        )}
      >
        {label}
      </StreamingLabelSheen>
      {detail ? (
        <>
          {" "}
          <span className={cn("min-w-0 flex-1 truncate font-normal text-muted-foreground", detailClassName)}>{detail}</span>
        </>
      ) : null}
    </span>
  );
  const lineAriaLabel = detail && typeof label === "string" ? `${label}, ${detail}` : undefined;
  // Only a truncated row needs the hint; a wide viewport must not pop it on click.
  const readTruncated = () => Array.from(
    lineRef.current?.querySelectorAll<HTMLElement>(".truncate") ?? [],
  ).some((element) => element.scrollWidth > element.clientWidth);
  const hintOpenChange = (open: boolean) => {
    setHintOpen(open && (readTruncated() || tooltipContent !== undefined && tooltipContent !== textLabel));
  };

  if (disclosure) {
    const row = (
      <button
        ref={(element) => { lineRef.current = element; }}
        type="button"
        data-testid="activity-line"
        data-thread-disclosure=""
        aria-expanded={disclosure.expanded}
        aria-controls={disclosure.controlsId}
        aria-label={lineAriaLabel}
        onClick={disclosure.onActivate}
        className={cn(
          "flex w-full min-w-0 items-center gap-1.5 overflow-hidden whitespace-nowrap rounded-sm text-start",
          "touch-target transition-colors media-hover:hover:bg-foreground/[0.04]",
          formControlFocusClassName,
        )}
      >
        {showMarker ? activityMarker : null}
        <span className={cn("flex min-w-0 flex-1", contentClassName)}>{content}</span>
        <span className="flex h-5 w-3.5 shrink-0 items-center justify-center">
          {disclosure.expanded
            ? <ChevronDown className="h-3.5 w-3.5 shrink-0 text-muted-foreground/60" aria-hidden />
            : <ChevronRight className="h-3.5 w-3.5 shrink-0 text-muted-foreground/60" aria-hidden />}
        </span>
      </button>
    );
    return (
      <div
        data-testid="activity-step"
        aria-label={ariaLabel}
        className={cn("relative min-w-0 py-0.5 text-[13px] leading-5", className)}
        style={style}
      >
        {typeof label === "string" ? (
          <TooltipProvider>
            <Tooltip open={hintOpen} onOpenChange={hintOpenChange}>
              <TooltipTrigger asChild>{row}</TooltipTrigger>
              <TooltipContent side="top" className="max-w-[min(32rem,calc(100vw-2rem))] whitespace-pre-wrap break-words">
                {tooltipContent ?? textLabel}
              </TooltipContent>
            </Tooltip>
          </TooltipProvider>
        ) : row}
      </div>
    );
  }

  const line = (
    <div
      ref={(element) => { lineRef.current = element; }}
      data-testid="activity-line"
      tabIndex={typeof label === "string" ? 0 : undefined}
      aria-label={lineAriaLabel}
      className={cn(
        "flex min-w-0 items-center gap-1.5 overflow-hidden whitespace-nowrap",
        formControlFocusClassName,
      )}
    >
      {content}
    </div>
  );

  return (
    <div
      data-testid="activity-step"
      aria-label={ariaLabel}
      className={cn(
        "relative grid min-w-0 py-0.5 text-[13px] leading-5",
        showMarker ? "grid-cols-[1.125rem_minmax(0,1fr)] gap-2" : "grid-cols-1",
        trailing && (showMarker
          ? "grid-cols-[1.125rem_minmax(0,1fr)_0.875rem]"
          : "grid-cols-[minmax(0,1fr)_0.875rem]"),
        className,
      )}
      style={style}
    >
      {showMarker ? markerLabel ? (
        <HoverHint content={markerLabel}>{activityMarker}</HoverHint>
      ) : activityMarker : null}
      <div className={cn("min-w-0", contentClassName)}>
        {typeof label === "string" ? (
          <TooltipProvider>
            <Tooltip open={hintOpen} onOpenChange={hintOpenChange}>
              <TooltipTrigger asChild>{line}</TooltipTrigger>
              <TooltipContent side="top" className="max-w-[min(32rem,calc(100vw-2rem))] whitespace-pre-wrap break-words">
                {tooltipContent ?? textLabel}
              </TooltipContent>
            </Tooltip>
          </TooltipProvider>
        ) : line}
      </div>
      {trailing ? <span className="flex h-5 shrink-0 items-center justify-center">{trailing}</span> : null}
    </div>
  );
}
