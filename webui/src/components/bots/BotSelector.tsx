import { Check, ChevronDown, LockKeyhole, Plus, Sparkles } from "lucide-react";
import { useTranslation } from "react-i18next";

import { BotAvatar } from "@/components/bots/BotAvatar";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import type { BotSummary } from "@/lib/bots-types";
import { cn } from "@/lib/utils";

export interface BotSelectorProps {
  bots: readonly BotSummary[];
  selectedBot: BotSummary | null;
  locked?: boolean;
  disabled?: boolean;
  token?: string;
  onSelect: (bot: BotSummary) => void;
  onCreate?: () => void;
}

function BotIdentity({
  bot,
  token,
  compact = false,
}: {
  bot: BotSummary;
  token?: string;
  compact?: boolean;
}) {
  return (
    <>
      <BotAvatar
        botId={bot.id}
        version={bot.avatar.version}
        seed={bot.avatar.seed}
        token={token}
        name={bot.name}
        className={compact ? "h-5 w-5" : "h-7 w-7"}
      />
      <span className="min-w-0 flex-1 truncate">{bot.name}</span>
    </>
  );
}

export function BotSelector({
  bots,
  selectedBot,
  locked = false,
  disabled = false,
  token,
  onSelect,
  onCreate,
}: BotSelectorProps) {
  const { t } = useTranslation();
  const lockedHint = t("thread.composer.bot.locked");
  const selectedName = selectedBot?.name ?? t("thread.composer.bot.empty");

  if (locked) {
    return (
      <button
        type="button"
        data-testid="bot-selector"
        aria-label={t("thread.composer.bot.currentAria", { name: selectedName })}
        title={lockedHint}
        disabled
        className="thread-composer-bot inline-flex h-8 min-w-0 max-w-full items-center gap-1.5 rounded-md px-2 text-[12px] font-medium text-muted-foreground disabled:opacity-100"
      >
        {selectedBot ? <BotIdentity bot={selectedBot} token={token} compact /> : null}
        {!selectedBot ? <span className="truncate">{selectedName}</span> : null}
        <LockKeyhole className="h-3 w-3 shrink-0" aria-hidden />
      </button>
    );
  }

  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild disabled={disabled}>
        <button
          type="button"
          data-testid="bot-selector"
          aria-label={t("thread.composer.bot.selectorAria", { name: selectedName })}
          className={cn(
            "thread-composer-bot touch-target inline-flex h-8 min-w-0 max-w-full items-center gap-1.5 rounded-md px-2 text-[12px] font-medium text-muted-foreground outline-none transition-colors",
            "hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring disabled:pointer-events-none disabled:opacity-55",
          )}
        >
          {selectedBot ? <BotIdentity bot={selectedBot} token={token} compact /> : (
            <span className="truncate">{selectedName}</span>
          )}
          <ChevronDown className="h-3 w-3 shrink-0" aria-hidden />
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent
        side="top"
        align="start"
        sideOffset={8}
        className="w-[min(18rem,calc(100vw-2rem))]"
        aria-label={t("thread.composer.bot.menuAria")}
      >
        {bots.map((bot) => {
          const active = bot.id === selectedBot?.id;
          return (
            <DropdownMenuItem
              key={bot.id}
              role="menuitemradio"
              aria-checked={active}
              onSelect={() => {
                if (!active) onSelect(bot);
              }}
              className="touch-target gap-2.5"
            >
              <BotIdentity bot={bot} token={token} />
              {bot.channel_origin ? (
                <span className="max-w-24 shrink-0 truncate rounded-full bg-muted px-1.5 py-0.5 text-[10px] text-muted-foreground">
                  {bot.channel_origin}
                </span>
              ) : null}
              <span aria-hidden className="flex h-3.5 w-3.5 shrink-0 items-center justify-center">
                {active ? <Check className="h-3.5 w-3.5" /> : null}
              </span>
            </DropdownMenuItem>
          );
        })}
        {onCreate ? (
          <>
            {bots.length > 0 ? <DropdownMenuSeparator /> : null}
            <DropdownMenuItem
              onSelect={onCreate}
              className="touch-target gap-2 text-sm"
            >
              <Plus className="h-4 w-4" />
              <span>{t("thread.composer.bot.new")}</span>
            </DropdownMenuItem>
          </>
        ) : null}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

export function BotWelcomeCard({
  bot,
  fallbackName,
  modelLabel,
  token,
}: {
  bot: BotSummary | null;
  fallbackName?: string | null;
  modelLabel: string;
  token?: string;
}) {
  const { t } = useTranslation();
  const name = bot?.name || fallbackName || t("thread.composer.bot.empty");
  const summary = bot?.persona_summary?.trim();
  return (
    <section
      data-testid="bot-welcome-card"
      className="mx-auto flex w-full max-w-[32rem] flex-col items-center px-4 text-center"
    >
      <BotAvatar
        botId={bot?.id}
        version={bot?.avatar.version}
        seed={bot?.avatar.seed}
        token={token}
        name={name}
        className="h-16 w-16 rounded-[1.35rem] shadow-sm"
      />
      <h2 className="mt-4 text-xl font-semibold tracking-tight text-foreground">{name}</h2>
      {summary ? (
        <p className="mt-2 line-clamp-3 text-sm leading-6 text-muted-foreground">{summary}</p>
      ) : null}
      <span className="mt-3 inline-flex max-w-full items-center gap-1.5 rounded-full bg-muted px-2.5 py-1 text-xs text-muted-foreground">
        <Sparkles className="h-3.5 w-3.5 shrink-0" aria-hidden />
        <span className="truncate">{t("thread.botWelcome.model", { model: modelLabel })}</span>
      </span>
    </section>
  );
}
