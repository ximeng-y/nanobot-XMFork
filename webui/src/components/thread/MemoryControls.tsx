import { useId } from "react";
import { useTranslation } from "react-i18next";

import { MemoryIcon } from "@/components/icons/product-icons";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { ToggleButton } from "@/components/ui/toggle-button";
import type { SessionMemoryPatch, SessionMemoryState } from "@/lib/types";
import { cn } from "@/lib/utils";

export function MemoryControls({
  settings,
  usePending = false,
  onChange,
}: {
  settings: SessionMemoryState;
  usePending?: boolean;
  onChange: (patch: SessionMemoryPatch) => void;
}) {
  const { t } = useTranslation();
  const id = useId();
  const useLabel = t("thread.composer.memory.use");
  const contributeLabel = t("thread.composer.memory.contribute");

  return (
    <Popover>
      <PopoverTrigger asChild>
        <Button
          type="button"
          size="icon"
          variant="icon"
          aria-label={t("thread.composer.memory.open")}
          className={cn(
            "thread-composer-action thread-composer-round-action touch-target shrink-0 rounded-xl text-muted-foreground hover:text-foreground",
            "h-[var(--composer-action-size)] w-[var(--composer-action-size)]",
          )}
        >
          <MemoryIcon className="h-3.5 w-3.5" />
        </Button>
      </PopoverTrigger>
      <PopoverContent
        side="top"
        align="start"
        sideOffset={8}
        aria-label={t("thread.composer.memory.title")}
        className="w-[min(19rem,calc(100vw-1.5rem))] p-0"
      >
        <div className="p-3">
          <p className="text-[13px] font-medium text-foreground">
            {t("thread.composer.memory.title")}
          </p>
          <div className="mt-2.5 space-y-3">
            <div className="flex items-start justify-between gap-4">
              <div className="min-w-0">
                <span id={`${id}-use-label`} className="text-[13px] text-foreground">
                  {useLabel}
                </span>
                {settings.started ? (
                  <p id={`${id}-use-locked`} className="mt-0.5 text-[11.5px] leading-relaxed text-muted-foreground">
                    {t("thread.composer.memory.useLocked")}
                  </p>
                ) : usePending ? (
                  <p id={`${id}-use-locked`} className="mt-0.5 text-[11.5px] leading-relaxed text-muted-foreground">
                    {t("thread.composer.memory.useSending")}
                  </p>
                ) : null}
              </div>
              <ToggleButton
                id={`${id}-use-toggle`}
                checked={settings.use_memory}
                disabled={settings.started || usePending}
                aria-describedby={settings.started || usePending ? `${id}-use-locked` : undefined}
                label={useLabel}
                onChange={(use_memory) => onChange({ use_memory })}
              />
            </div>
            <div className="flex items-start justify-between gap-4">
              <div className="min-w-0">
                <span id={`${id}-contribute-label`} className="text-[13px] text-foreground">
                  {contributeLabel}
                </span>
                {settings.contributed ? (
                  <p id={`${id}-contribute-locked`} className="mt-0.5 text-[11.5px] leading-relaxed text-muted-foreground">
                    {t("thread.composer.memory.contributeLocked")}
                  </p>
                ) : null}
              </div>
              <ToggleButton
                id={`${id}-contribute-toggle`}
                checked={settings.generate_memory}
                disabled={settings.contributed}
                aria-describedby={settings.contributed ? `${id}-contribute-locked` : undefined}
                label={contributeLabel}
                onChange={(generate_memory) => onChange({ generate_memory })}
              />
            </div>
          </div>
        </div>
      </PopoverContent>
    </Popover>
  );
}
