import { useState } from "react";

import { BotAvatar } from "@/components/bots/BotAvatar";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { HoverHint } from "@/components/ui/tooltip";
import type { SessionBotIdentity } from "@/lib/chat-groups";
import { cn } from "@/lib/utils";

interface BotSessionBadgeProps {
  bot: SessionBotIdentity;
  token?: string;
  deletedLabel?: string;
  handleName?: string | null;
  className?: string;
}

export function BotSessionBadge({
  bot,
  token,
  deletedLabel = "Deleted",
  handleName,
  className,
}: BotSessionBadgeProps) {
  const [open, setOpen] = useState(false);
  const deletedText = bot.deleted ? ` (${deletedLabel})` : "";
  const handleText = handleName ? `@${handleName}` : null;
  const details = (
    <>
      <span className="block font-medium">
        {bot.name}{deletedText}
      </span>
      {bot.channel || handleText ? (
        <span className="mt-0.5 block text-muted-foreground">
          {[bot.channel, handleText].filter(Boolean).join(" · ")}
        </span>
      ) : null}
    </>
  );

  return (
    <HoverHint
      side="top"
      align="start"
      contentClassName="max-w-72 whitespace-normal"
      content={details}
    >
      <span className="inline-flex shrink-0">
        <Popover open={open} onOpenChange={setOpen}>
          <PopoverTrigger asChild>
            <button
              type="button"
              data-bot-session-badge
              data-bot-deleted={bot.deleted ? "true" : undefined}
              aria-label={`${bot.name}${deletedText}`}
              onPointerDown={(event) => event.stopPropagation()}
              onMouseDown={(event) => event.stopPropagation()}
              onClick={(event) => event.stopPropagation()}
              onContextMenu={(event) => {
                event.preventDefault();
                event.stopPropagation();
              }}
              className={cn(
                "touch-target inline-flex h-7 min-w-7 shrink-0 items-center justify-center gap-px rounded-md px-0.5",
                "text-[11px] font-medium leading-5 text-sidebar-muted-foreground",
                "focus-visible:outline focus-visible:outline-1 focus-visible:outline-sidebar-muted-foreground",
                "media-hover:hover:bg-sidebar-accent/45",
                className,
              )}
            >
              <span aria-hidden="true">@</span>
              <BotAvatar
                botId={bot.id}
                version={bot.avatarVersion}
                seed={bot.avatarSeed}
                token={token}
                name={bot.name}
                className={cn(
                  "h-[18px] w-[18px] rounded-[5px] border border-sidebar-border",
                  bot.deleted && "opacity-65 grayscale",
                )}
              />
              {handleName ? (
                <span className="sr-only" data-sidebar-session-handle>
                  @{handleName}
                </span>
              ) : null}
            </button>
          </PopoverTrigger>
          <PopoverContent
            side="top"
            align="start"
            sideOffset={6}
            className="w-auto max-w-72 px-3 py-2 text-caption"
            onOpenAutoFocus={(event) => event.preventDefault()}
          >
            {details}
          </PopoverContent>
        </Popover>
      </span>
    </HoverHint>
  );
}
