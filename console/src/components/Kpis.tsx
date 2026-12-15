import type { Snapshot } from "../lib/api";
import { pathSummary, type Row } from "../lib/derive";
import { cn, Hint } from "./ui";

interface Tile {
  label: string;
  value: string;
  unit?: string;
  tone?: "exit" | "alarm" | "amber";
  hint: string;
}

export function Kpis({ snapshot, rows }: { snapshot: Snapshot; rows: Row[] }) {
  const { latency, counts } = snapshot;
  const { readsWithoutModel, nativeToolCalls } = pathSummary(snapshot.events);
  const done = rows.filter((r) => r.status === "paid" || r.status === "held").length;
  const refused = snapshot.events.filter((e) => e.kind === "blocked").length;
  const twice = counts.paid_twice.length;
  const started = snapshot.events.length > 0;

  const tiles: Tile[] = [
    {
      label: "First token, median",
      value: latency ? String(Math.round(latency.p50)) : "",
      unit: latency ? "ms" : "no calls yet",
      tone: latency ? (latency.p50 < 200 ? "exit" : "amber") : undefined,
      hint: "Median time from sending a request to Moss Inference to its first streamed token, over every model call in this run.",
    },
    {
      label: "Calls under 200 ms",
      value: latency ? `${latency.under_200}` : "",
      unit: latency ? `of ${latency.count}` : "no calls yet",
      tone: latency ? (latency.under_200 === latency.count ? "exit" : "amber") : undefined,
      hint: latency ? `Slowest call: ${Math.round(latency.max)} ms.` : "No calls measured yet.",
    },
    {
      label: "Invoices handled",
      value: String(done),
      unit: `of ${rows.length}`,
      hint: "Invoices the agent has finished, paid or held.",
    },
    {
      label: "Paid twice",
      value: String(twice),
      tone: twice ? "alarm" : started ? "exit" : undefined,
      hint: twice
        ? `Paid twice: ${counts.paid_twice.join(", ")}`
        : "Counted from the payment service's own records, not from what the agent reports.",
    },
    {
      label: "Reads with no model call",
      value: String(readsWithoutModel),
      hint: "Reads the harness ran from a compiled path, without asking the model.",
    },
    {
      label: "Native tool calls",
      value: String(nativeToolCalls),
      tone: nativeToolCalls ? "amber" : started ? "exit" : undefined,
      hint: "Moss returns a native tool call whole, 400 to 550 ms after the request. The agent makes its tool calls as streamed text and keeps native calls as a fallback.",
    },
    {
      label: "Writes refused",
      value: String(refused),
      tone: refused ? "alarm" : undefined,
      hint: "Writes the policy guard refused before anything was rehearsed or sent.",
    },
  ];

  return (
    <dl className="panel grid grid-cols-2 overflow-hidden rounded-xl ring-1 ring-rule sm:grid-cols-4 xl:grid-cols-7">
      {tiles.map((tile) => (
        <Hint key={tile.label} label={tile.hint}>
          <div tabIndex={0} className="border-b border-r border-rule-soft px-5 py-4 last:col-span-2 xl:border-b-0 xl:last:col-span-1 xl:last:border-r-0">
            <dt className="text-[12.5px] text-ink-soft">{tile.label}</dt>
            <dd className="mt-1.5 flex items-baseline gap-1.5">
              <span
                className={cn(
                  "wide tabular text-[34px] font-bold leading-none tracking-tight",
                  tile.tone === "exit" && "text-exit",
                  tile.tone === "alarm" && "text-alarm",
                  tile.tone === "amber" && "text-amber",
                )}
              >
                {tile.value}
              </span>
              {tile.unit && (
                <span className={cn("tabular text-[13px] text-ink-soft", !tile.value && "leading-[34px]")}>
                  {tile.unit}
                </span>
              )}
            </dd>
          </div>
        </Hint>
      ))}
    </dl>
  );
}
