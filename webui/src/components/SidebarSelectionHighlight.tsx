import {
  type HTMLAttributes,
  type RefObject,
  useLayoutEffect,
  useRef,
} from "react";
import { cn } from "@/lib/utils";

interface SidebarSelectionHighlightProps extends HTMLAttributes<HTMLDivElement> {
  targetRef?: RefObject<HTMLElement>;
  targetSelector?: string;
  activeId: string | null;
  scope: string;
  highlightClassName?: string;
}

export const SIDEBAR_SELECTION_ITEM_CLASS =
  "relative z-[1] transition-[color,background-color] duration-150 ease-out motion-reduce:transition-none";

// During a drag, animate only the shared highlight, not its measured target as well.
export const SIDEBAR_SELECTION_ACTION_ITEM_CLASS =
  "relative z-[1] transition-[width,padding,color,background-color] [transition-duration:300ms,300ms,150ms,150ms] ease-out group-data-[resizing=true]/sidebar:transition-none motion-reduce:transition-none";

export function SidebarSelectionHighlight({
  targetRef,
  targetSelector,
  activeId,
  scope,
  highlightClassName,
  children,
  ...containerProps
}: SidebarSelectionHighlightProps) {
  const containerRef = useRef<HTMLDivElement>(null);
  const highlightRef = useRef<HTMLDivElement>(null);
  const positionedRef = useRef(false);

  useLayoutEffect(() => {
    const highlight = highlightRef.current;
    const container = containerRef.current;
    const target = targetRef?.current ?? (targetSelector
      ? container?.querySelector<HTMLElement>(targetSelector)
      : null);
    if (!highlight) return;
    if (!activeId || !container || !target) {
      highlight.style.opacity = "0";
      highlight.style.clipPath = "";
      positionedRef.current = false;
      return;
    }

    let restoreTransitionFrame: number | null = null;
    let positionFrame: number | null = null;
    // Scroll repositioning must not animate: the target moves without the user
    // switching rows, so the highlight has to land on it in the same frame.
    let instantPosition = false;

    const scrollClip = (targetRect: DOMRect) => {
      let top = 0;
      let bottom = 0;
      for (
        let node = target.parentElement;
        node && node !== container;
        node = node.parentElement
      ) {
        if (node.scrollHeight <= node.clientHeight) continue;
        if (window.getComputedStyle(node).overflowY === "visible") continue;
        const bounds = node.getBoundingClientRect();
        top = Math.max(top, bounds.top - targetRect.top);
        bottom = Math.max(bottom, targetRect.bottom - bounds.bottom);
      }
      return top > 0 || bottom > 0
        ? `inset(${Math.max(0, top)}px 0 ${Math.max(0, bottom)}px 0)`
        : "";
    };

    const position = () => {
      const containerRect = container.getBoundingClientRect();
      const targetRect = target.getBoundingClientRect();
      if (targetRect.width === 0 || targetRect.height === 0) {
        highlight.style.opacity = "0";
        highlight.style.clipPath = "";
        positionedRef.current = false;
        return;
      }

      const instant = !positionedRef.current || instantPosition;
      instantPosition = false;
      if (instant) highlight.style.transitionProperty = "none";

      // Preserve fractional layout coordinates so the highlight shares the
      // target's edges, including where it meets an adjacent hover background.
      highlight.style.left = "0px";
      highlight.style.top = "0px";
      highlight.style.width = `${targetRect.width}px`;
      highlight.style.height = `${targetRect.height}px`;
      highlight.style.transform = `translate3d(${targetRect.left - containerRect.left}px, ${
        targetRect.top - containerRect.top
      }px, 0)`;
      highlight.style.clipPath = scrollClip(targetRect);
      highlight.style.opacity = "1";
      positionedRef.current = true;

      if (instant) {
        if (restoreTransitionFrame !== null) {
          window.cancelAnimationFrame(restoreTransitionFrame);
        }
        restoreTransitionFrame = window.requestAnimationFrame(() => {
          highlight.style.removeProperty("transition-property");
          restoreTransitionFrame = null;
        });
      }
    };

    // Measure once per animation frame so React rerenders do not repeatedly
    // retarget a transition before the browser has advanced its current frame.
    const schedulePosition = (instant = false) => {
      if (instant) instantPosition = true;
      if (positionFrame !== null) return;
      positionFrame = window.requestAnimationFrame(() => {
        positionFrame = null;
        position();
      });
    };

    // Resize and React rerenders transition to the new geometry; only scroll
    // needs the instant path.
    const scheduleResize = () => schedulePosition();
    if (!positionedRef.current) position();
    else schedulePosition();
    const resizeObserver =
      typeof ResizeObserver === "undefined" ? null : new ResizeObserver(scheduleResize);
    resizeObserver?.observe(container);
    resizeObserver?.observe(target);
    window.addEventListener("resize", scheduleResize);
    // Nested scroll areas (for example a capped bot session list) move the
    // target without resizing it; scroll does not bubble, so listen during
    // capture to catch scrolls from descendants too.
    const handleScroll = () => schedulePosition(true);
    container.addEventListener("scroll", handleScroll, true);

    return () => {
      if (restoreTransitionFrame !== null) {
        window.cancelAnimationFrame(restoreTransitionFrame);
      }
      if (positionFrame !== null) {
        window.cancelAnimationFrame(positionFrame);
      }
      highlight?.style.removeProperty("transition-property");
      resizeObserver?.disconnect();
      window.removeEventListener("resize", scheduleResize);
      container.removeEventListener("scroll", handleScroll, true);
    };
  });

  return (
    <div {...containerProps} ref={containerRef}>
      {children}
      <div
        ref={highlightRef}
        data-testid={`${scope}-selection-highlight`}
        data-active-id={activeId ?? undefined}
        aria-hidden="true"
        className={cn("sidebar-selection-highlight pointer-events-none absolute left-0 top-0 z-0 !mt-0 rounded-control bg-sidebar-foreground/[0.055] opacity-0 will-change-transform dark:bg-white/[0.07]", highlightClassName)}
      />
    </div>
  );
}
