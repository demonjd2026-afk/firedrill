import { useState, type FormEvent } from "react";
import { motion } from "motion/react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { CornerDownLeft } from "lucide-react";
import { toast } from "sonner";
import { post, type Ask, type Snapshot } from "../lib/api";
import { CALL_KINDS, median, modelCalls, type Row } from "../lib/derive";
import type { CallPurpose } from "../lib/api";
import { cn, Hint, Panel } from "./ui";


const KIND_SWATCH: Record<CallPurpose, string> = {
  guard: "bg-exit",
  arguments: "bg-ice",
  agent: "bg-ink",
  contract: "bg-exit-deep/60",
};

export function CallKinds({ snapshot }: { snapshot: Snapshot }) {
  const calls = modelCalls(snapshot.events);
  return (
    <Panel title="What the model was asked for" aside="first token, median">
      <table className="w-full border-collapse text-[13.5px]">
        <tbody>
          {CALL_KINDS.map((kind) => {
            const some = calls.filter((c) => c.purpose === kind.purpose);
            return (
              <tr key={kind.purpose} className="border-t border-rule-soft first:border-t-0">
                <td className="px-5 py-2.5">
                  <Hint label={kind.hint}>
                    <span tabIndex={0} className="inline-flex items-center gap-2">
                      <span className={cn("h-2.5 w-2.5 rounded-[2px]", KIND_SWATCH[kind.purpose])} />
                      {kind.label}
                    </span>
                  </Hint>
                </td>
                <td className="tabular py-2.5 text-right text-ink-soft">
                  {some.length} call{some.length === 1 ? "" : "s"}
                </td>
                <td className="tabular w-24 px-5 py-2.5 text-right font-semibold">
                  {some.length ? `${Math.round(median(some.map((c) => c.ms)))} ms` : ""}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </Panel>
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

/** Questions about this run's own invoices, not a fixed pair that may not exist in it. */
function suggestions(rows: Row[]): string[] {
  const held = rows.find((r) => r.status === "held");
  const paid = rows.find((r) => r.status === "paid");
  return [
    held ? `Why was invoice ${held.invoice} held?` : "Which invoices were held, and why?",
    paid ? `How much was paid for ${paid.invoice}?` : "Which invoices were paid?",
  ];
}

export function AskAgent({ asks, rows, copyError }: { asks: Ask[]; rows: Row[]; copyError?: string | null }) {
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
        {copyError && (
          <p className="mt-3 rounded-md bg-amber-soft px-3 py-2 text-[12.5px] leading-snug text-amber ring-1 ring-amber/30">
            The copy of this run's decisions to the Moss index did not go through ({copyError}).
            Questions are answered from the decision log directly.
          </p>
        )}
        {asks.length === 0 && (
          <div className="mt-3 flex flex-wrap gap-2">
            {suggestions(rows).map((s) => (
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
