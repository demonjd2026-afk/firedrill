import { useMemo } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Play, PowerOff, RotateCcw } from "lucide-react";
import { toast } from "sonner";
import { fetchState, post } from "./lib/api";
import { buildRows, statusSentence } from "./lib/derive";
import { LedgerTable } from "./components/LedgerTable";
import { AskAgent, FirstToken, Records } from "./components/Rail";
import { RunSheet } from "./components/RunSheet";
import { Button, cn, Hint } from "./components/ui";

export default function App() {
  const queryClient = useQueryClient();
  const { data: snapshot, error } = useQuery({
    queryKey: ["state"],
    queryFn: fetchState,
    refetchInterval: 700,
  });

  const act = useMutation({
    mutationFn: (path: string) => post(path),
    onSuccess: (result) => {
      if (!result.ok) toast.error(result.error ?? "That did not work.");
      queryClient.invalidateQueries({ queryKey: ["state"] });
    },
    onError: () => toast.error("The console server did not answer."),
  });

  const rows = useMemo(() => (snapshot ? buildRows(snapshot) : []), [snapshot]);

  if (error) {
    return (
      <Shell>
        <p className="mt-16 text-[17px]">
          The console server is not answering. Start it with{" "}
          <code className="rounded bg-rule-soft px-1.5 py-0.5">python -m firedrill.server</code>.
        </p>
      </Shell>
    );
  }
  if (!snapshot) return <Shell />;

  const { status, kill_armed: armed } = snapshot.worker;
  const running = status === "running";
  const hasRun = snapshot.events.length > 0;
  const startWord = status === "killed" ? "Restart the agent" : hasRun && !running ? "Run again" : "Start the run";

  return (
    <Shell>
      <header className="flex flex-wrap items-end justify-between gap-x-8 gap-y-5">
        <div className="max-w-[60ch]">
          <h1 className="wide text-[40px] font-extrabold leading-none tracking-tight">Firedrill</h1>
          <p className="mt-3 text-[17px] leading-snug text-ink-soft">
            An agent that rehearses crash recovery before every payment, email and booking. Kill it
            mid-payment and watch it resume without paying twice.
          </p>
        </div>
        <div className="flex flex-wrap gap-2.5">
          <Button
            tone="go"
            disabled={running || act.isPending}
            onClick={() => act.mutate(status === "finished" ? "/api/restart" : "/api/start")}
          >
            <Play size={17} aria-hidden />
            {startWord}
          </Button>
          <Hint label="Kills the agent process the moment its next payment has been sent, before the reply is recorded. No cleanup runs.">
            <Button tone="alarm" disabled={!running || armed || act.isPending} onClick={() => act.mutate("/api/kill")}>
              <PowerOff size={17} aria-hidden />
              {armed ? "Armed" : "Pull the plug"}
            </Button>
          </Hint>
          <Button disabled={running || !hasRun || act.isPending} onClick={() => act.mutate("/api/reset")}>
            <RotateCcw size={16} aria-hidden />
            Reset
          </Button>
        </div>
      </header>

      <p
        role="status"
        className={cn(
          "mt-7 rounded-md px-5 py-3 text-[16px] font-semibold",
          status === "killed" && "bg-alarm text-white",
          status === "failed" && "bg-alarm-soft text-alarm",
          status === "finished" && "bg-exit-soft text-exit-deep",
          status === "running" && (armed ? "bg-alarm-soft text-alarm" : "bg-amber-soft text-amber"),
          status === "idle" && "bg-rule-soft text-ink",
        )}
      >
        {statusSentence(snapshot, rows)}
      </p>

      <div className="mt-6 grid gap-6 xl:grid-cols-[minmax(0,1fr)_390px]">
        <div className="grid min-w-0 gap-6">
          <RunSheet rows={rows} task={snapshot.task} />
          <LedgerTable entries={snapshot.ledger} />
        </div>
        <aside className="grid content-start gap-6">
          <FirstToken snapshot={snapshot} />
          <Records snapshot={snapshot} />
          <AskAgent asks={snapshot.asks} />
        </aside>
      </div>

      <footer className="mt-10 text-[13.5px] leading-relaxed text-ink-soft">
        Every model call runs on Moss Inference with <span className="tabular">moss/fastlane-1</span>.
        Time to first token is measured on the console server, from sending the request to the first
        streamed token. Payments, emails and calendar events are sandboxed services, not real money.
      </footer>
    </Shell>
  );
}

function Shell({ children }: { children?: React.ReactNode }) {
  return <main className="mx-auto max-w-[1380px] px-5 pb-14 pt-9 sm:px-8">{children}</main>;
}
