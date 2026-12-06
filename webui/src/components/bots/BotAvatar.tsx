import * as React from "react";

import { fetchBotAvatarBlob } from "@/lib/api";
import { cn } from "@/lib/utils";

export interface BotAvatarProps {
  src?: string | null;
  botId?: string;
  version?: string;
  seed?: string | null;
  token?: string;
  base?: string;
  name?: string;
  className?: string;
}

function hashSeed(seed: string): number {
  let hash = 2166136261;
  for (const byte of new TextEncoder().encode(seed)) {
    hash ^= byte;
    hash = Math.imul(hash, 16777619);
  }
  return hash >>> 0;
}

const PALETTES = [
  "#8B5CF6",
  "#7C3AED",
  "#2563EB",
  "#0891B2",
  "#059669",
  "#65A30D",
  "#CA8A04",
  "#EA580C",
  "#DC2626",
  "#DB2777",
  "#A21CAF",
  "#475569",
] as const;

const IDENTICON_MARGIN = 7;
const IDENTICON_CELL_SIZE = 10;
const IDENTICON_GRID_ROWS = 5;
const IDENTICON_GRID_COLUMNS = 5;
const IDENTICON_MIRROR_COLUMNS = 3;

export function buildSeedAvatarSvg(seed: string): string {
  const hash = hashSeed(seed);
  const foreground = PALETTES[(hash >>> 15) % PALETTES.length];
  const squares: string[] = [];

  for (let row = 0; row < IDENTICON_GRID_ROWS; row++) {
    for (let column = 0; column < IDENTICON_MIRROR_COLUMNS; column++) {
      if (((hash >>> (row * IDENTICON_MIRROR_COLUMNS + column)) & 1) === 0) continue;
      const y = IDENTICON_MARGIN + row * IDENTICON_CELL_SIZE;
      const sides = [column];
      if (column < IDENTICON_MIRROR_COLUMNS - 1) {
        sides.push(IDENTICON_GRID_COLUMNS - 1 - column);
      }
      for (const side of sides) {
        const x = IDENTICON_MARGIN + side * IDENTICON_CELL_SIZE;
        squares.push(
          `<rect x="${x}" y="${y}" width="${IDENTICON_CELL_SIZE}" height="${IDENTICON_CELL_SIZE}" fill="${foreground}"/>`,
        );
      }
    }
  }

  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64" viewBox="0 0 64 64"><rect width="64" height="64" fill="#F0F0F0"/>${squares.join("")}</svg>`;
  return `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`;
}

export function BotAvatar({
  src,
  botId,
  version,
  seed,
  token,
  base = "",
  name,
  className,
}: BotAvatarProps) {
  const [objectUrl, setObjectUrl] = React.useState<string | null>(null);
  const [imageFailed, setImageFailed] = React.useState(false);
  const fallbackSeed = seed || botId || name || "nanobot";
  const fallbackSrc = React.useMemo(() => buildSeedAvatarSvg(fallbackSeed), [fallbackSeed]);

  React.useEffect(() => {
    setImageFailed(false);
    setObjectUrl(null);
    if (src || !botId || !version || !token) return;

    const controller = new AbortController();
    let createdUrl: string | null = null;
    let active = true;

    fetchBotAvatarBlob(token, botId, version, base, controller.signal)
      .then((blob) => {
        if (!active || typeof URL.createObjectURL !== "function") return;
        createdUrl = URL.createObjectURL(blob);
        setObjectUrl(createdUrl);
      })
      .catch((reason: unknown) => {
        const aborted = reason
          && typeof reason === "object"
          && "name" in reason
          && reason.name === "AbortError";
        if (!active || aborted) return;
        setImageFailed(true);
      });

    return () => {
      active = false;
      controller.abort();
      if (createdUrl) URL.revokeObjectURL(createdUrl);
    };
  }, [src, botId, version, token, base]);

  const resolvedSrc = imageFailed ? fallbackSrc : src || objectUrl || fallbackSrc;
  return (
    <span
      className={cn(
        "relative inline-flex h-10 w-10 shrink-0 overflow-hidden rounded-full bg-muted",
        className,
      )}
      title={name}
    >
      <img
        src={resolvedSrc}
        alt={name || ""}
        className="h-full w-full object-cover"
        draggable={false}
        onError={() => setImageFailed(true)}
      />
    </span>
  );
}
