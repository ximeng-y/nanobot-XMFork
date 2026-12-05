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
  for (let index = 0; index < seed.length; index++) {
    hash ^= seed.charCodeAt(index);
    hash = Math.imul(hash, 16777619);
  }
  return hash >>> 0;
}

const PALETTES = [
  ["#153243", "#f4d35e", "#ee964b", "#f95738"],
  ["#2b2d42", "#8d99ae", "#ef233c", "#edf2f4"],
  ["#123c69", "#bab2b5", "#edc7b7", "#ac3b61"],
  ["#1d3557", "#457b9d", "#a8dadc", "#e63946"],
  ["#264653", "#2a9d8f", "#e9c46a", "#e76f51"],
  ["#283618", "#606c38", "#dda15e", "#fefae0"],
] as const;

export function buildSeedAvatarSvg(seed: string): string {
  const hash = hashSeed(seed);
  const palette = PALETTES[hash % PALETTES.length];
  const [background, secondary, accent, foreground] = palette;
  const variant = (hash >>> 3) % 4;
  const rotation = (hash >>> 7) % 4;
  const eyeOffset = 15 + ((hash >>> 11) % 5);

  let geometry: string;
  if (variant === 0) {
    geometry = `
      <rect x="12" y="12" width="16" height="16" rx="5" fill="${secondary}"/>
      <rect x="36" y="12" width="16" height="16" rx="5" fill="${secondary}"/>
      <rect x="12" y="36" width="16" height="16" rx="5" fill="${accent}"/>
      <rect x="36" y="36" width="16" height="16" rx="5" fill="${accent}"/>
      <circle cx="32" cy="32" r="12" fill="${foreground}"/>`;
  } else if (variant === 1) {
    geometry = `
      <path d="M8 32 Q16 8 32 8 Q48 8 56 32 Q48 56 32 56 Q16 56 8 32Z" fill="${secondary}"/>
      <circle cx="24" cy="28" r="5" fill="${foreground}"/>
      <circle cx="40" cy="28" r="5" fill="${foreground}"/>
      <path d="M23 39 Q32 46 41 39" fill="none" stroke="${accent}" stroke-width="4" stroke-linecap="round"/>`;
  } else if (variant === 2) {
    geometry = `
      <circle cx="32" cy="32" r="24" fill="${secondary}"/>
      <rect x="18" y="20" width="28" height="23" rx="8" fill="${foreground}"/>
      <circle cx="${32 - eyeOffset / 2}" cy="30" r="3.5" fill="${accent}"/>
      <circle cx="${32 + eyeOffset / 2}" cy="30" r="3.5" fill="${accent}"/>
      <path d="M23 43 H41" stroke="${accent}" stroke-width="3" stroke-linecap="round"/>`;
  } else {
    geometry = `
      <path d="M32 6 58 50H6Z" fill="${secondary}"/>
      <circle cx="32" cy="32" r="13" fill="${foreground}"/>
      <circle cx="27" cy="29" r="3" fill="${accent}"/>
      <circle cx="37" cy="29" r="3" fill="${accent}"/>
      <path d="M27 39 L37 39" stroke="${accent}" stroke-width="3" stroke-linecap="round"/>`;
  }

  const svg = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" role="img">
  <rect width="64" height="64" rx="16" fill="${background}"/>
  <g transform="rotate(${rotation * 90} 32 32)">${geometry}</g>
</svg>`;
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
