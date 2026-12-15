import { useRef, useState, type KeyboardEvent, type MouseEvent, type PointerEvent, type RefObject } from "react";

const ACTIVATION_DISTANCE = 5;

interface BotGroupDrag {
  botId: string;
  pointerId: number;
  startY: number;
  active: boolean;
  order: string[];
}

/**
 * Pointer drag that reorders the sidebar Bot groups.
 *
 * Only the Bot headers are sort surfaces; pinned, project and archived groups
 * are outside the drag order and keep their place. The live preview feeds the
 * same `bot_order` list the persisted state uses, so dropping only has to save
 * the final array.
 */
export function useBotGroupDrag({
  containerRef,
  botIds,
  disabled,
  onReorder,
}: {
  containerRef: RefObject<HTMLElement | null>;
  botIds: string[];
  disabled: boolean;
  onReorder: (botIds: string[]) => void;
}) {
  const drag = useRef<BotGroupDrag | null>(null);
  const suppressClick = useRef(false);
  const [preview, setPreview] = useState<{ botId: string; order: string[] } | null>(null);

  const surfaces = () => Array.from(
    containerRef.current?.querySelectorAll<HTMLElement>("[data-bot-sort-surface]") ?? [],
  );

  const finish = (save: boolean) => {
    const current = drag.current;
    drag.current = null;
    if (!current) return;
    if (containerRef.current?.hasPointerCapture(current.pointerId)) {
      containerRef.current.releasePointerCapture(current.pointerId);
    }
    if (!current.active) return;
    setPreview(null);
    if (save && !disabled) onReorder(current.order);
  };

  return {
    previewOrder: preview?.order ?? null,
    draggingBotId: preview?.botId ?? null,
    start: (event: PointerEvent, botId: string) => {
      if (disabled || event.button !== 0 || !botIds.includes(botId)) return;
      drag.current = {
        botId,
        pointerId: event.pointerId,
        startY: event.clientY,
        active: false,
        order: botIds,
      };
    },
    move: (botId: string, delta: number) => {
      if (disabled) return;
      const index = botIds.indexOf(botId);
      const target = index + delta;
      if (index < 0 || target < 0 || target >= botIds.length) return;
      const next = botIds.filter((id) => id !== botId);
      next.splice(target, 0, botId);
      onReorder(next);
    },
    listProps: {
      onPointerDownCapture: () => { suppressClick.current = false; },
      onPointerMove: (event: PointerEvent<HTMLDivElement>) => {
        const current = drag.current;
        if (!current || current.pointerId !== event.pointerId || disabled) return;
        if (!event.buttons) { finish(false); return; }
        if (!current.active) {
          if (Math.abs(event.clientY - current.startY) < ACTIVATION_DISTANCE) return;
          current.active = true;
          suppressClick.current = true;
          event.currentTarget.setPointerCapture(event.pointerId);
          setPreview({ botId: current.botId, order: current.order });
        }
        event.preventDefault();
        const others = surfaces().filter((element) => (
          element.dataset.botSortSurface !== current.botId
          && current.order.includes(element.dataset.botSortSurface ?? "")
        ));
        const index = others.filter((element) => {
          const rect = element.getBoundingClientRect();
          return event.clientY > rect.top + rect.height / 2;
        }).length;
        if (index !== current.order.indexOf(current.botId)) {
          const next = current.order.filter((id) => id !== current.botId);
          next.splice(index, 0, current.botId);
          current.order = next;
          setPreview({ botId: current.botId, order: next });
        }
      },
      onPointerUp: () => finish(true),
      onPointerCancel: () => finish(false),
      onLostPointerCapture: () => finish(false),
      onClickCapture: (event: MouseEvent) => {
        if (!suppressClick.current) return;
        event.preventDefault();
        event.stopPropagation();
        suppressClick.current = false;
      },
      onKeyDownCapture: (event: KeyboardEvent) => {
        if (event.key !== "Escape" || !drag.current) return;
        event.preventDefault();
        event.stopPropagation();
        finish(false);
      },
    },
  };
}
