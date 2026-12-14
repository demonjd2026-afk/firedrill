import type { ButtonHTMLAttributes, ReactNode } from "react";
import { clsx, type ClassValue } from "clsx";
import { twMerge } from "tailwind-merge";
import * as Tooltip from "@radix-ui/react-tooltip";

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

type Tone = "go" | "alarm" | "quiet";

const TONES: Record<Tone, string> = {
  go: "bg-exit text-white hover:bg-exit-deep disabled:bg-rule disabled:text-ink-soft",
  alarm:
    "bg-alarm text-white hover:brightness-90 disabled:bg-transparent disabled:text-ink-soft disabled:ring-1 disabled:ring-rule",
  quiet: "text-ink ring-1 ring-rule hover:bg-rule-soft disabled:text-ink-soft disabled:hover:bg-transparent",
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
        "inline-flex h-11 items-center gap-2 rounded-md px-4 text-[15px] font-semibold transition-colors disabled:cursor-not-allowed",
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
          className="z-50 max-w-72 rounded-md bg-ink px-3 py-2 text-[13px] leading-snug text-sheet shadow-lg"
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
    <section className={cn("rounded-lg bg-sheet ring-1 ring-rule", className)}>
      <header className="flex items-baseline justify-between gap-4 border-b border-rule px-5 py-3">
        <h2 className="text-[15px] font-semibold">{title}</h2>
        {aside && <div className="text-[13px] text-ink-soft">{aside}</div>}
      </header>
      {children}
    </section>
  );
}
