import { useState, type FormEvent } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { motion } from "motion/react";
import { CornerDownLeft } from "lucide-react";
import { toast } from "sonner";
import { post, type Ask, type Snapshot } from "../lib/api";
import { modelCalls } from "../lib/derive";
import { cn, Hint, Panel } from "./ui";

const TARGET_MS = 200;
const CEILING_MS = 400;

export function FirstToken({ snapshot }: { snapshot: Snapshot }) {
  const calls = modelCalls(snapshot.events);
  const latency = snapshot.latency;
  const width = 340;
  const height = 96;
  const shown = calls.slice(-85);
  const step = width / Math.max(shown.length, 40);
  const y = (ms: number) => height - (Math.min(ms, CEILING_MS) / CEILING_MS) * height;

  return (
    <Panel title="Time to first token" aside="every model call, this run">
      <div className="px-5 pb-5 pt-4">
        <div className="flex items-end gap-3">
          <span className="wide tabular text-[64px] font-bold leading-none tracking-tight">
            {latency ? Math.round(latency.p50) : "–"}
          </span>
          <span className="pb-1.5 text-[15px] text-ink-soft">ms, median</span>
        </div>
        <p className="mt-2 text-[14px] text-ink-soft">
          {latency
            ? `${latency.under_200} of ${latency.count} calls answered in under 200 ms. Slowest: ${Math.round(latency.max)} ms.`
            : "Nothing measured yet. Each bar will be one call to Moss Inference."}
        </p>

        <svg
          viewBox={`0 0 ${width} ${height + 18}`}
          className="mt-4 w-full"
          role="img"
          aria-label="Time to first token for each model call, against the 200 millisecond target"
        >
          <line x1="0" x2={width} y1={height} y2={height} className="stroke-rule" />
          {shown.map((call, i) => {
            const over = call.ms >= TARGET_MS;
            return (
              <motion.rect
                key={calls.length - shown.length + i}
                initial={{ height: 0, y: height }}
                animate={{ height: height - y(call.ms), y: y(call.ms) }}
                transition={{ duration: 0.25 }}
                x={i * step + 0.5}
                width={Math.max(step - 1.5, 1.5)}
                className={cn(
                  over ? "fill-amber" : call.purpose === "contract" ? "fill-exit" : "fill-ink",
                )}
              />
            );
          })}
          <line
            x1="0"
            x2={width}
            y1={y(TARGET_MS)}
            y2={y(TARGET_MS)}
            className="stroke-alarm"
            strokeDasharray="4 3"
          />
        </svg>
        <div className="flex flex-wrap gap-x-4 gap-y-1 text-[12.5px] text-ink-soft">
          <Key swatch="bg-ink" label="Agent turn" />
          <Key swatch="bg-exit" label="Recovery contract" />
          <Key swatch="bg-amber" label="Over target" />
          <span className="inline-flex items-center gap-1.5 text-alarm">
            <span className="w-4 border-t border-dashed border-alarm" />
            200 ms target
          </span>
        </div>
      </div>
    </Panel>
  );
}

function Key({ swatch, label }: { swatch: string; label: string }) {
  return (
    <span className="inline-flex items-center gap-1.5">
      <span className={cn("h-2.5 w-2.5 rounded-[2px]", swatch)} />
      {label}
    </span>
  );
}

export function Records({ snapshot }: { snapshot: Snapshot }) {
  const { counts, baseline } = snapshot;
  const twice = counts.paid_twice.length;
  return (
    <Panel title="Service records" aside="read from the services, not the agent">
      <dl className="grid grid-cols-2">
        <Figure label="Payments made" value={counts.payments} />
        <Figure
          label="Invoices paid twice"
          value={twice}
          tone={twice ? "alarm" : counts.payments ? "exit" : undefined}
          detail={twice ? counts.paid_twice.join(", ") : undefined}
        />
        <Figure label="Remittance emails" value={counts.emails} border />
        <Figure label="Follow-ups booked" value={counts.calendar_events} border />
      </dl>
      {baseline && (
        <p className="border-t border-rule px-5 py-3 text-[13.5px] leading-snug text-ink-soft">
          The same kill against plain retry pays{" "}
          <strong className="font-semibold text-alarm">
            {baseline.duplicates} invoice{baseline.duplicates === 1 ? "" : "s"} twice
          </strong>
          . That comparison is simulated and calls no model.
        </p>
      )}
    </Panel>
  );
}

function Figure({
  label,
  value,
  tone,
  detail,
  border,
}: {
  label: string;
  value: number;
  tone?: "exit" | "alarm";
  detail?: string;
  border?: boolean;
}) {
  return (
    <div className={cn("px-5 py-4 odd:border-r odd:border-rule", border && "border-t border-rule")}>
      <dt className="text-[13px] text-ink-soft">{label}</dt>
      <dd
        className={cn(
          "wide tabular mt-1 text-[34px] font-bold leading-none",
          tone === "exit" && "text-exit",
          tone === "alarm" && "text-alarm",
        )}
      >
        {value}
      </dd>
      {detail && <p className="mt-1 text-[12.5px] text-alarm">{detail}</p>}
    </div>
  );
}

const SUGGESTIONS = ["Why was invoice INV-2109 held?", "How much was paid to Eastern Steel?"];

export function AskAgent({ asks }: { asks: Ask[] }) {
  const [question, setQuestion] = useState("");
  const queryClient = useQueryClient();
  const ask = useMutation({
    mutationFn: (q: string) => post<{ ok: boolean; error?: string }>("/api/ask", { question: q }),
    onSuccess: (result) => {
      if (!result.ok) toast.error(result.error ?? "The question could not be answered.");
      else setQuestion("");
      queryClient.invalidateQueries({ queryKey: ["state"] });
    },
  });

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (question.trim()) ask.mutate(question.trim());
  };

  return (
    <Panel title="Ask the agent why" aside="answered from its decision history">
      <div className="px-5 py-4">
        <form onSubmit={submit} className="flex gap-2">
          <label className="sr-only" htmlFor="question">
            Question for the agent
          </label>
          <input
            id="question"
            value={question}
            onChange={(e) => setQuestion(e.target.value)}
            maxLength={240}
            placeholder="Why was an invoice held?"
            className="h-11 min-w-0 flex-1 rounded-md bg-paper px-3 text-[15px] ring-1 ring-rule placeholder:text-ink-soft/70"
          />
          <Hint label="Ask">
            <button
              type="submit"
              disabled={ask.isPending || !question.trim()}
              aria-label="Ask"
              className="inline-flex h-11 w-11 items-center justify-center rounded-md bg-ink text-sheet disabled:bg-rule disabled:text-ink-soft"
            >
              <CornerDownLeft size={18} aria-hidden />
            </button>
          </Hint>
        </form>
        {asks.length === 0 && (
          <div className="mt-3 flex flex-wrap gap-2">
            {SUGGESTIONS.map((s) => (
              <button
                key={s}
                type="button"
                onClick={() => setQuestion(s)}
                className="rounded-full px-3 py-1 text-[13px] text-ink-soft ring-1 ring-rule hover:bg-rule-soft"
              >
                {s}
              </button>
            ))}
          </div>
        )}
        <ul className="mt-1 divide-y divide-rule-soft">
          {[...asks].reverse().map((entry) => (
            <motion.li
              key={entry.t}
              initial={{ opacity: 0, y: 6 }}
              animate={{ opacity: 1, y: 0 }}
              className="py-3"
            >
              <p className="text-[13.5px] text-ink-soft">{entry.question}</p>
              <p className="mt-1 text-[15px] leading-snug">{entry.answer}</p>
              <p className="tabular mt-1.5 text-[13px] font-semibold text-exit">
                First token in {entry.ttft_ms === null ? "–" : Math.round(entry.ttft_ms)} ms
                <span className="font-normal text-ink-soft">
                  , complete in {Math.round(entry.total_ms)} ms
                </span>
              </p>
            </motion.li>
          ))}
        </ul>
      </div>
    </Panel>
  );
}
