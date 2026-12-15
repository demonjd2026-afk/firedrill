import type { LedgerEntry } from "../lib/api";
import { cn, Panel } from "./ui";

const TOOL_WORD: Record<string, string> = {
  "payments.pay": "Payment",
  "email.send": "Email",
  "calendar.create": "Calendar event",
};

const STATE_STYLE: Record<LedgerEntry["state"], string> = {
  PENDING: "bg-amber-soft text-amber ring-amber/40",
  CONFIRMED: "bg-exit-soft text-exit-deep ring-exit/40",
  ESCALATED: "bg-alarm-soft text-alarm ring-alarm/40",
};

const STATE_WORD: Record<LedgerEntry["state"], string> = {
  PENDING: "In doubt",
  CONFIRMED: "Confirmed",
  ESCALATED: "Needs a person",
};

function how(entry: LedgerEntry): string {
  if (entry.state === "PENDING") return "Recorded before sending. No reply stored yet.";
  if (entry.resolution === "acknowledged") return "Reply received";
  if (entry.resolution.includes("not resent")) return "Found by the stored check after a crash";
  if (entry.resolution.includes("resent")) return "Absent after a crash, sent once from the record";
  return entry.resolution;
}

export function LedgerTable({ entries }: { entries: LedgerEntry[] }) {
  const inDoubt = entries.filter((e) => e.state === "PENDING").length;
  return (
    <Panel
      title="Write-ahead ledger"
      aside={
        entries.length
          ? `${entries.length} writes recorded${inDoubt ? `, ${inDoubt} in doubt` : ""}`
          : "every write is recorded here before it is sent"
      }
    >
      {entries.length === 0 ? (
        <p className="px-5 py-6 text-[14px] text-ink-soft">
          Nothing recorded yet. Start the run to see each write land here before it reaches a service.
        </p>
      ) : (
        <div className="max-h-[420px] overflow-auto 3xl:max-h-[calc(100vh-15rem)]">
          <table className="w-full min-w-[720px] border-collapse text-left text-[14px]">
            <thead className="sticky top-0 bg-sheet text-[13px] text-ink-soft">
              <tr>
                <th className="px-5 py-2.5 font-medium">Effect ID</th>
                <th className="px-3 py-2.5 font-medium">Write</th>
                <th className="px-3 py-2.5 font-medium">For</th>
                <th className="px-3 py-2.5 font-medium">State</th>
                <th className="whitespace-nowrap px-3 py-2.5 font-medium">How it was settled</th>
                <th className="px-5 py-2.5 font-medium">Undo</th>
              </tr>
            </thead>
            <tbody>
              {[...entries].reverse().map((entry) => (
                <tr key={entry.effect_id} className="border-t border-rule-soft">
                  <td className="tabular px-5 py-2.5 text-ink-soft">{entry.effect_id}</td>
                  <td className="whitespace-nowrap px-3 py-2.5 font-semibold">{TOOL_WORD[entry.tool] ?? entry.tool}</td>
                  <td className="max-w-[26ch] truncate px-3 py-2.5">{entry.subject}</td>
                  <td className="px-3 py-2.5">
                    <span
                      className={cn(
                        "narrow inline-flex h-6 items-center rounded-sm px-2 text-[13px] font-semibold ring-1",
                        STATE_STYLE[entry.state],
                      )}
                    >
                      {STATE_WORD[entry.state]}
                    </span>
                  </td>
                  <td className="whitespace-nowrap px-3 py-2.5 text-ink-soft">{how(entry)}</td>
                  <td className="whitespace-nowrap px-5 py-2.5 text-ink-soft">
                    {entry.reversible ? "Rehearsed" : "None exists"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Panel>
  );
}
