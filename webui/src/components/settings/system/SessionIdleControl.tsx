import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";

type IdleUnit = "minutes" | "hours" | "days";

const UNIT_MINUTES: Record<IdleUnit, number> = {
  minutes: 1,
  hours: 60,
  days: 24 * 60,
};

function splitMinutes(total: number): { amount: string; unit: IdleUnit } {
  if (Number.isSafeInteger(total) && total > 0) {
    if (total % UNIT_MINUTES.days === 0) {
      return { amount: String(total / UNIT_MINUTES.days), unit: "days" };
    }
    if (total % UNIT_MINUTES.hours === 0) {
      return { amount: String(total / UNIT_MINUTES.hours), unit: "hours" };
    }
  }
  return { amount: String(total), unit: "minutes" };
}

/** Whole-minute idle threshold with a local days/hours/minutes picker. */
export function SessionIdleControl({
  id,
  value,
  disabled,
  errorId,
  onChange,
}: {
  id: string;
  value: string;
  disabled: boolean;
  errorId?: string;
  onChange: (next: string) => void;
}) {
  const { t } = useTranslation();
  const tr = (key: string) => t(`settings.runtimeConfig.sessionIdle.${key}`);
  const initial = splitMinutes(Number(value));
  const [amount, setAmount] = useState(initial.amount);
  const [unit, setUnit] = useState<IdleUnit>(initial.unit);
  const lastEmitted = useRef<number>(Number(value));

  useEffect(() => {
    const total = Number(value);
    if (Number.isSafeInteger(total) && total === lastEmitted.current) return;
    const next = splitMinutes(total);
    setAmount(next.amount);
    setUnit(next.unit);
    lastEmitted.current = Number.isSafeInteger(total) ? total : Number.NaN;
  }, [value]);

  const emit = (nextAmount: string, nextUnit: IdleUnit) => {
    const parsed = Number(nextAmount);
    const total = parsed * UNIT_MINUTES[nextUnit];
    if (
      !nextAmount.trim()
      || !Number.isFinite(parsed)
      || !Number.isSafeInteger(parsed)
      || parsed <= 0
      || !Number.isSafeInteger(total)
    ) {
      lastEmitted.current = Number.NaN;
      onChange("");
      return;
    }
    lastEmitted.current = total;
    onChange(String(total));
  };

  return (
    <div className="flex items-center gap-2">
      <Input
        id={id}
        type="text"
        inputMode="numeric"
        value={amount}
        disabled={disabled}
        aria-label={tr("label")}
        aria-describedby={`${id}-unit${errorId ? ` ${errorId}` : ""}`}
        aria-invalid={Boolean(errorId) || undefined}
        className="h-9 w-24 rounded-full text-[13px]"
        autoComplete="off"
        onChange={(event) => {
          setAmount(event.target.value);
          emit(event.target.value, unit);
        }}
        onKeyDown={(event) => {
          if (event.key === "Enter") {
            event.preventDefault();
            emit(amount, unit);
          }
        }}
      />
      <select
        id={`${id}-unit`}
        value={unit}
        disabled={disabled}
        aria-label={tr("unit")}
        className={cn(
          "h-9 rounded-control border border-input bg-background px-2 text-[13px] text-foreground",
          "focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
        )}
        onChange={(event) => {
          const nextUnit = event.target.value as IdleUnit;
          setUnit(nextUnit);
          emit(amount, nextUnit);
        }}
      >
        <option value="days">{tr("days")}</option>
        <option value="hours">{tr("hours")}</option>
        <option value="minutes">{tr("minutes")}</option>
      </select>
    </div>
  );
}
