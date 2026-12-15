import { motion } from "motion/react";
import { CALL_KINDS, recorderGroups, type RecorderItem } from "../lib/derive";
import type { CallPurpose, Snapshot } from "../lib/api";
import { cn, Panel } from "./ui";

const CEILING_MS = 300;
const TARGET_MS = 200;
const HEIGHT = 132;

const BAR: Record<CallPurpose, string> = {
  guard: "bg-exit",
  arguments: "bg-ice",
  agent: "bg-ink",
  contract: "bg-exit-deep/60",
};

function describe(item: RecorderItem): string {
  switch (item.kind) {
    case "call": {
      const kind = CALL_KINDS.find((k) => k.purpose === item.purpose)?.label ?? item.purpose;
      return `${kind}: first token in ${Math.round(item.ms)} ms${item.native ? " (native tool call)" : ""}`;
    }
    case "skip":
      return `${item.tool}: read with no model call`;
    case "refused":
      return `Refused by the policy guard: ${item.reason}`;
    case "killed":
      return "Process killed here";
    case "recovered":
      return "Recovered from the ledger after restart";
  }
}

function Mark({ item }: { item: RecorderItem }) {
  const title = describe(item);
  if (item.kind === "call") {
    const over = item.ms >= TARGET_MS;
    const height = Math.max(4, (Math.min(item.ms, CEILING_MS) / CEILING_MS) * HEIGHT);
    return (
      <motion.span
        title={title}
        initial={{ height: 0 }}
        animate={{ height }}
        transition={{ duration: 0.3, ease: "easeOut" }}
        className={cn("w-full max-w-3 min-w-[3px] flex-1 rounded-t-[2px]", over ? "bg-amber" : BAR[item.purpose])}
      />
    );
  }
  if (item.kind === "skip") {
    return (
      <span title={title} className="flex w-full max-w-3 min-w-[3px] flex-1 justify-center pb-0.5">
        <span className="h-1.5 w-1.5 rounded-full ring-1 ring-ink-soft" />
      </span>
    );
  }
  if (item.kind === "refused") {
    return (
      <span title={title} className="flex w-full max-w-3 min-w-[3px] flex-1 justify-center pb-0.5">
        <span className="h-2.5 w-2.5 rotate-45 bg-alarm" />
      </span>
    );
  }
  return (
    <span
      title={title}
      style={{ height: HEIGHT }}
      className={cn("w-0.5 shrink-0 rounded-full", item.kind === "killed" ? "bg-alarm" : "bg-exit")}
    />
  );
}

export function Recorder({ snapshot }: { snapshot: Snapshot }) {
  const groups = recorderGroups(snapshot.events);
  const empty = groups.length === 0;
  // Leave room for the invoices still to come, so the strip fills left to right.
  const seen = new Set(groups.map((g) => g.invoice)).size;
  const room = Math.max(snapshot.invoices.length - seen, 0) * 9;
  return (
    <Panel
      title="Flight recorder"
      aside="every model call in order, by time to first token"
    >
      <div className="relative px-5 pb-3 pt-5">
        <div className="relative" style={{ height: HEIGHT }}>
          <div
            className="pointer-events-none absolute inset-x-0 border-t border-dashed border-alarm/70"
            style={{ bottom: (TARGET_MS / CEILING_MS) * HEIGHT }}
          >
            <span className="absolute -top-5 right-0 text-[12px] text-alarm">200 ms target</span>
          </div>
          <div
            className="pointer-events-none absolute inset-x-0 border-t border-rule-soft"
            style={{ bottom: (100 / CEILING_MS) * HEIGHT }}
          >
            <span className="absolute -top-5 right-0 text-[12px] text-ink-soft">100 ms</span>
          </div>
          <div className="pointer-events-none absolute inset-x-0 bottom-0 border-t border-rule" />
          {empty ? (
            <p className="absolute inset-x-0 bottom-3 text-[14px] text-ink-soft">
              <span className="rounded bg-sheet pr-2">
                Nothing recorded yet. Every model call will appear here as a bar whose height is
                its time to first token.
              </span>
            </p>
          ) : (
            <div className="absolute inset-0 flex items-end gap-2">
              {groups.map((group, g) => (
                <div
                  key={`${group.invoice}-${g}`}
                  style={{ flexGrow: Math.max(group.items.length, 1) }}
                  className="flex min-w-0 basis-0 items-end gap-[2px]"
                >
                  {group.items.map((item, i) => (
                    <Mark key={i} item={item} />
                  ))}
                </div>
              ))}
              {room > 0 && <div style={{ flexGrow: room }} className="basis-0" />}
            </div>
          )}
        </div>
        {!empty && (
          <div className="mt-1.5 flex gap-2">
            {groups.map((group, g) => (
              <div
                key={`${group.invoice}-${g}`}
                style={{ flexGrow: Math.max(group.items.length, 1) }}
                className="tabular min-w-0 basis-0 truncate border-t border-rule-soft pt-1 text-[11.5px] text-ink-soft"
              >
                <span className="hidden md:inline">{group.invoice.replace("INV-", "")}</span>
                <span className="md:hidden">{group.invoice.slice(-2)}</span>
              </div>
            ))}
            {room > 0 && <div style={{ flexGrow: room }} className="basis-0" />}
          </div>
        )}
        <div className="mt-3 flex flex-wrap items-center gap-x-4 gap-y-1 border-t border-rule-soft pt-3 text-[12.5px] text-ink-soft">
          <Key className="bg-exit" label="Names the next tool" />
          <Key className="bg-ice" label="Writes arguments" />
          <Key className="bg-ink" label="Decision" />
          <Key className="bg-exit-deep/60" label="Recovery contract" />
          <Key className="bg-amber" label="Over 200 ms" />
          <span className="inline-flex items-center gap-1.5">
            <span className="h-1.5 w-1.5 rounded-full ring-1 ring-ink-soft" />
            Read, no model call
          </span>
          <span className="inline-flex items-center gap-1.5">
            <span className="h-2 w-2 rotate-45 bg-alarm" />
            Write refused
          </span>
          <span className="inline-flex items-center gap-1.5">
            <span className="h-3 w-0.5 rounded-full bg-alarm" />
            Killed
          </span>
          <span className="inline-flex items-center gap-1.5">
            <span className="h-3 w-0.5 rounded-full bg-exit" />
            Recovered
          </span>
        </div>
      </div>
    </Panel>
  );
}

function Key({ className, label }: { className: string; label: string }) {
  return (
    <span className="inline-flex items-center gap-1.5">
      <span className={cn("h-2.5 w-2.5 rounded-[2px]", className)} />
      {label}
    </span>
  );
}
