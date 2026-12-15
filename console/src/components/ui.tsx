import type { ButtonHTMLAttributes, ReactNode } from "react";
import { clsx, type ClassValue } from "clsx";
import { twMerge } from "tailwind-merge";
import * as Tooltip from "@radix-ui/react-tooltip";

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

type Tone = "go" | "alarm" | "quiet";

const TONES: Record<Tone, string> = {
  go: "bg-exit text-paper hover:bg-exit-deep disabled:bg-rule-soft disabled:text-ink-soft",
  alarm:
    "bg-alarm text-white hover:brightness-110 disabled:bg-transparent disabled:text-ink-soft disabled:ring-1 disabled:ring-rule",
  quiet:
    "text-ink ring-1 ring-rule hover:bg-raised disabled:text-ink-soft/60 disabled:hover:bg-transparent",
};

export function Button({
  tone = "quiet",
  className,
  children,
  ...props
}: ButtonHTMLAttributes<HTMLButtonElement> & { tone?: Tone }) {
  return (
    <button
      className={cn(
        "inline-flex h-10 items-center gap-2 rounded-lg px-4 text-[14px] font-semibold transition-colors disabled:cursor-not-allowed",
        TONES[tone],
        className,
      )}
      {...props}
    >
      {children}
    </button>
  );
}

export function Hint({ label, children }: { label: ReactNode; children: ReactNode }) {
  return (
    <Tooltip.Root>
      <Tooltip.Trigger asChild>{children}</Tooltip.Trigger>
      <Tooltip.Portal>
        <Tooltip.Content
          sideOffset={6}
          className="z-50 max-w-80 rounded-lg bg-ink px-3 py-2 text-[13px] leading-snug text-paper shadow-xl"
        >
          {label}
          <Tooltip.Arrow className="fill-ink" />
        </Tooltip.Content>
      </Tooltip.Portal>
    </Tooltip.Root>
  );
}

export function Panel({
  title,
  aside,
  children,
  className,
}: {
  title: string;
  aside?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <section className={cn("panel overflow-hidden rounded-xl ring-1 ring-rule", className)}>
      <header className="flex items-baseline justify-between gap-4 border-b border-rule-soft px-5 py-3">
        <h2 className="text-[14px] font-semibold tracking-wide">{title}</h2>
        {aside && <div className="text-[13px] text-ink-soft">{aside}</div>}
      </header>
      {children}
    </section>
  );
}
