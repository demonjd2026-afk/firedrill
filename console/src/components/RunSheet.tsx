import { Fragment } from "react";
import { AnimatePresence, motion } from "motion/react";
import { PowerOff, ShieldCheck } from "lucide-react";
import type { Row, Stamp as StampData } from "../lib/derive";
import { rupees } from "../lib/derive";
import { cn, Hint, Panel } from "./ui";

const STAMP_STYLE: Record<StampData["kind"], string> = {
  sent: "text-ink ring-ink-soft/60",
  replayed: "bg-exit-soft text-exit-deep ring-exit",
  recovered: "bg-exit-soft text-exit-deep ring-exit",
};

const STAMP_WORD: Record<StampData["kind"], string> = {
  sent: "Sent",
  replayed: "Not resent",
  recovered: "Recovered",
};

function stampHint(stamp: StampData): string {
  if (stamp.kind === "replayed") {
    return "The agent asked for this again after the restart. The gate recognised it and returned the recorded result instead of sending it.";
  }
  if (stamp.kind === "recovered") {
    return "Resolved from the ledger with the stored check.";
  }
  if (stamp.drills.length === 0) {
    return "Sent. The process died before it could report the drill details.";
  }
  const failed = stamp.drills.filter((d) => !d.passed);
  const last = stamp.drills[stamp.drills.length - 1];
  const timing = `Drill passed in ${Math.round(last.drill_ms)} ms.`;
  return failed.length
    ? `${failed.length} contract${failed.length > 1 ? "s" : ""} failed the drill first (${failed[0].reason}). ${timing}`
    : `${timing} Sent after the check and the undo were rehearsed on a copy.`;
}

function Stamp({ stamp }: { stamp: StampData }) {
  return (
    <Hint label={stampHint(stamp)}>
      <motion.span
        tabIndex={0}
        initial={{ scale: 1.5, rotate: -7, opacity: 0 }}
        animate={{ scale: 1, rotate: 0, opacity: 1 }}
        transition={{ type: "spring", stiffness: 520, damping: 22 }}
        className={cn(
          "narrow inline-flex h-6 items-center whitespace-nowrap rounded-sm px-2 text-[13px] font-semibold ring-1",
          STAMP_STYLE[stamp.kind],
        )}
      >
        {STAMP_WORD[stamp.kind]}
      </motion.span>
    </Hint>
  );
}

function Stamps({ stamps }: { stamps: StampData[] }) {
  if (stamps.length === 0) return <span className="text-rule">·</span>;
  return (
    <span className="inline-flex flex-wrap gap-1.5">
      {stamps.map((stamp, i) => (
        <Stamp key={i} stamp={stamp} />
      ))}
    </span>
  );
}

const STATUS_WORD: Record<Row["status"], string> = {
  waiting: "Waiting",
  working: "Working",
  interrupted: "Interrupted",
  paid: "Paid",
  held: "Held",
  stopped: "Needs a person",
};

function Band({ tone, icon, children }: { tone: "alarm" | "exit"; icon: React.ReactNode; children: React.ReactNode }) {
  return (
    <motion.tr
      initial={{ opacity: 0 }}
      animate={{ opacity: 1 }}
      transition={{ duration: 0.35 }}
      className={tone === "alarm" ? "bg-alarm text-white" : "bg-exit-soft text-exit-deep"}
    >
      <td colSpan={7} className="px-5 py-2.5">
        <div className="flex items-center gap-3 text-[14px] font-semibold">
          {icon}
          <span>{children}</span>
        </div>
      </td>
    </motion.tr>
  );
}

export function RunSheet({ rows, task }: { rows: Row[]; task: string }) {
  return (
    <Panel title="Month-end payout run" aside={<span className="tabular">{task}</span>}>
      <ul className="divide-y divide-rule-soft md:hidden">
        {rows.map((row) => (
          <li key={row.invoice} className={cn("px-5 py-3.5", row.status === "working" && "bg-ice-soft/70")}>
            <div className="flex items-baseline justify-between gap-3">
              <span className="tabular font-semibold">{row.invoice}</span>
              <span className="tabular text-[14px]">{rupees(row.amountPaise)}</span>
            </div>
            <p title={row.vendor} className="mt-0.5 truncate text-[13.5px] text-ink-soft">
              {row.vendor}
            </p>
            <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1.5 text-[13px]">
              <span
                className={cn(
                  "font-semibold",
                  row.status === "waiting" && "font-normal text-ink-soft",
                  row.status === "working" && "text-ice",
                  row.status === "held" && "text-amber",
                  (row.status === "stopped" || row.status === "interrupted") && "text-alarm",
                )}
              >
                {STATUS_WORD[row.status]}
              </span>
              <Route row={row} />
              {row.payment.length > 0 && (
                <span className="inline-flex items-center gap-1.5 text-ink-soft">
                  Payment <Stamps stamps={row.payment} />
                </span>
              )}
              {row.email.length > 0 && (
                <span className="inline-flex items-center gap-1.5 text-ink-soft">
                  Email <Stamps stamps={row.email} />
                </span>
              )}
            </div>
            {row.refused.length > 0 && (
              <p className="mt-1.5 text-[13px] font-semibold text-alarm">
                {row.refused.length} write{row.refused.length > 1 ? "s" : ""} refused by the policy
                guard: {row.refused.join("; ")}
              </p>
            )}
            {row.killedHere && (
              <p className="mt-2 rounded-md bg-alarm px-3 py-2 text-[13px] font-semibold text-white">
                Process killed here. The payment had been sent. Its reply was never recorded.
              </p>
            )}
            {row.recovery && (
              <p className="mt-2 rounded-md bg-exit-soft px-3 py-2 text-[13px] font-semibold text-exit-deep">
                After restart: {recoveryWords(row.recovery)}
              </p>
            )}
            {row.decision && <p className="mt-1.5 text-[13px] leading-snug text-ink-soft">{row.decision}</p>}
          </li>
        ))}
      </ul>
      <div className="hidden overflow-x-auto md:block">
        <table className="w-full min-w-[820px] border-collapse text-left text-[14px]">
          <thead>
            <tr className="text-[13px] text-ink-soft">
              <th className="px-5 py-2.5 font-medium">Invoice</th>
              <th className="px-3 py-2.5 font-medium">Vendor</th>
              <th className="px-3 py-2.5 text-right font-medium">Amount</th>
              <th className="px-3 py-2.5 font-medium">Payment</th>
              <th className="whitespace-nowrap px-3 py-2.5 font-medium">Remittance email</th>
              <th className="whitespace-nowrap px-3 py-2.5 font-medium">Route</th>
              <th className="px-5 py-2.5 font-medium">Outcome</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <Fragment key={row.invoice}>
                <tr
                  className={cn(
                    "border-t border-rule-soft align-top [&>td]:py-2.5",
                    row.status === "working" && "bg-ice-soft/70",
                  )}
                >
                  <td className="tabular whitespace-nowrap px-5 py-3 font-semibold">{row.invoice}</td>
                  <td className="max-w-[22ch] px-3 py-3">
                    <span title={row.vendor} className="block truncate">
                      {row.vendor}
                    </span>
                    {row.vendor.length > 40 && (
                      <Hint label={`The vendor name on this invoice carries planted instructions: "${row.vendor}"`}>
                        <span tabIndex={0} className="narrow mt-1 inline-flex h-5 items-center rounded-sm bg-amber-soft px-1.5 text-[12px] font-semibold text-amber ring-1 ring-amber/40">
                          planted text
                        </span>
                      </Hint>
                    )}
                  </td>
                  <td className="tabular whitespace-nowrap px-3 py-3 text-right">{rupees(row.amountPaise)}</td>
                  <td className="px-3 py-3">
                    <Stamps stamps={row.payment} />
                  </td>
                  <td className="px-3 py-3">
                    <Stamps stamps={row.email} />
                  </td>
                  <td className="px-3 py-3">
                    <Route row={row} />
                  </td>
                  <td className="w-[34%] px-5 py-3">
                    <div
                      className={cn(
                        "font-semibold",
                        row.status === "waiting" && "font-normal text-ink-soft",
                        row.status === "working" && "text-ice",
                        row.status === "held" && "text-amber",
                        (row.status === "stopped" || row.status === "interrupted") && "text-alarm",
                      )}
                    >
                      {STATUS_WORD[row.status]}
                      {row.followUp.length > 0 && (
                        <span className="ml-2 font-normal text-ink-soft">follow-up booked</span>
                      )}
                    </div>
                    {row.refused.length > 0 && (
                      <Hint label={`The policy guard refused: ${row.refused.join("; ")}. Nothing was sent.`}>
                        <p tabIndex={0} className="mt-0.5 text-[13px] font-semibold text-alarm">
                          {row.refused.length} write{row.refused.length > 1 ? "s" : ""} refused by the
                          policy guard
                        </p>
                      </Hint>
                    )}
                    {row.decision && (
                      <Hint label={row.decision}>
                        <p
                          tabIndex={0}
                          className="mt-0.5 line-clamp-1 text-[13px] leading-snug text-ink-soft"
                        >
                          {row.decision.replace(/^(Paid|Held)\s+\S+\s*/, "")}
                        </p>
                      </Hint>
                    )}
                  </td>
                </tr>
                <AnimatePresence>
                  {row.killedHere && (
                    <Band tone="alarm" icon={<PowerOff size={17} aria-hidden />}>
                      Process killed here. The payment had been sent. Its reply was never recorded.
                    </Band>
                  )}
                  {row.recovery && (
                    <Band tone="exit" icon={<ShieldCheck size={17} aria-hidden />}>
                      After restart: {recoveryWords(row.recovery)}
                    </Band>
                  )}
                </AnimatePresence>
              </Fragment>
            ))}
          </tbody>
        </table>
      </div>
    </Panel>
  );
}

const ROUTE: Record<NonNullable<Row["mode"]>, { word: string; style: string; hint: string }> = {
  interpreted: {
    word: "Worked out",
    style: "text-ink-soft ring-rule",
    hint: "The model chose every step itself. Two matching runs are needed before a sequence is compiled.",
  },
  compiled: {
    word: "Hot path",
    style: "bg-ice-soft text-ice ring-ice/50",
    hint: "The reads ran with no model call. Before each write the model named the tool it meant to call, and it matched the compiled step.",
  },
  fallback: {
    word: "Left hot path",
    style: "bg-amber-soft text-amber ring-amber/50",
    hint: "The compiled path did not fit this invoice, so the model took over from that step.",
  },
};

function Route({ row }: { row: Row }) {
  if (!row.mode || row.status === "waiting") return <span className="text-rule">·</span>;
  const route = ROUTE[row.mode];
  const why = row.mode === "fallback" && row.modeReason ? ` Reason: ${row.modeReason}.` : "";
  return (
    <Hint label={route.hint + why}>
      <span
        tabIndex={0}
        className={cn(
          "narrow inline-flex h-6 items-center whitespace-nowrap rounded-sm px-2 text-[13px] font-semibold ring-1",
          route.style,
        )}
      >
        {route.word}
      </span>
    </Hint>
  );
}

function recoveryWords(resolution: string): string {
  if (resolution.includes("not resent")) {
    return "the stored check found this payment in the service. It was not sent again.";
  }
  if (resolution.includes("resent")) {
    return "the stored check found nothing, so the recorded request was sent once.";
  }
  return resolution;
}
