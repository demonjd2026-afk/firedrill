import { useEffect, useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Moon, Play, PowerOff, RotateCcw, ShieldAlert, Sun } from "lucide-react";
import { toast } from "sonner";
import { fetchState, post, type WorkerStatus } from "./lib/api";
import { buildRows, statusSentence } from "./lib/derive";
import { Kpis } from "./components/Kpis";
import { LedgerTable } from "./components/LedgerTable";
import { AskAgent, CallKinds, Records } from "./components/Rail";
import { Recorder } from "./components/Recorder";
import { RunSheet } from "./components/RunSheet";
import { Button, cn, Hint } from "./components/ui";

type Light = "idle" | "ok" | "warn" | "down";

const LIGHT: Record<Light, { glow: string; bar: string; dot: string; text: string }> = {
  idle: { glow: "rgb(124 196 255 / 0.10)", bar: "bg-ice/60", dot: "bg-ice", text: "text-ice" },
  ok: { glow: "rgb(47 227 154 / 0.13)", bar: "bg-exit", dot: "bg-exit", text: "text-exit" },
  warn: { glow: "rgb(255 182 72 / 0.14)", bar: "bg-amber", dot: "bg-amber", text: "text-amber" },
  down: { glow: "rgb(242 74 51 / 0.22)", bar: "bg-alarm", dot: "bg-alarm", text: "text-alarm" },
};

const STATUS_WORD: Record<WorkerStatus, string> = {
  idle: "Standing by",
  running: "Agent running",
  killed: "Process dead",
  finished: "Run complete",
  failed: "Stopped on an error",
};

function lightFor(status: WorkerStatus, armed: boolean): Light {
  if (status === "killed" || status === "failed") return "down";
  if (status === "running") return armed ? "warn" : "ok";
  return status === "finished" ? "ok" : "idle";
}

type Theme = "dark" | "light";

/** The chosen theme, remembered in this browser when storage is available. */
function useTheme(): [Theme, () => void] {
  const [theme, setTheme] = useState<Theme>(() => {
    try {
      const saved = localStorage.getItem("firedrill-theme");
      if (saved === "light" || saved === "dark") return saved;
    } catch {
      /* storage can be unavailable; the default still works */
    }
    return "dark";
  });
  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    try {
      localStorage.setItem("firedrill-theme", theme);
    } catch {
      /* not remembered, nothing else to do */
    }
  }, [theme]);
  return [theme, () => setTheme((t) => (t === "dark" ? "light" : "dark"))];
}

export default function App() {
  const [theme, toggleTheme] = useTheme();
  const queryClient = useQueryClient();
  const { data: snapshot, error } = useQuery({
    queryKey: ["state"],
    queryFn: fetchState,
    // Fast while an agent is running, gentle on the server when nothing is happening.
    refetchInterval: (query) => (query.state.data?.worker.status === "running" ? 700 : 2500),
  });

  const act = useMutation({
    mutationFn: ({ path, body }: { path: string; body?: unknown }) => post(path, body),
    onSuccess: (result) => {
      if (!result.ok) toast.error(result.error ?? "That did not work.");
      queryClient.invalidateQueries({ queryKey: ["state"] });
    },
    onError: () => toast.error("The console server did not answer."),
  });

  const rows = useMemo(() => (snapshot ? buildRows(snapshot) : []), [snapshot]);

  // The browser tab says what the agent is doing, for anyone watching from another tab.
  const tabStatus = snapshot?.worker.status;
  useEffect(() => {
    document.title = tabStatus && tabStatus !== "idle" ? `Firedrill: ${STATUS_WORD[tabStatus].toLowerCase()}` : "Firedrill console";
  }, [tabStatus]);

  if (error) {
    return (
      <Shell light="down">
        <p className="mt-16 text-[17px]">
          The console server is not answering. Start it with{" "}
          <code className="rounded bg-raised px-1.5 py-0.5">python -m firedrill.server</code>.
        </p>
      </Shell>
    );
  }
  if (!snapshot) {
    return (
      <Shell light="idle">
        <p role="status" className="mt-16 text-[15px] text-ink-soft">
          Connecting to the console server.
        </p>
      </Shell>
    );
  }

  const { status, kill_armed: armed } = snapshot.worker;
  const running = status === "running";
  const hasRun = snapshot.events.length > 0;
  const light = lightFor(status, armed);
  const startWord = status === "killed" ? "Restart the agent" : hasRun && !running ? "Run again" : "Start the run";

  return (
    <Shell light={light}>
      <header className="flex flex-wrap items-center justify-between gap-x-8 gap-y-5">
        <div className="flex items-center gap-4">
          <Mark light={light} />
          <div>
            <h1 className="wide text-[30px] font-extrabold leading-none tracking-tight">Firedrill</h1>
            <p className="mt-1.5 text-[13px] tracking-wide text-ink-soft">
              recovery, rehearsed before every write
            </p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2.5">
          <span
            role="status"
            className="mr-2 inline-flex h-10 items-center gap-2.5 rounded-full bg-sheet px-4 text-[13.5px] font-semibold ring-1 ring-rule"
          >
            <span className={cn("h-2 w-2 rounded-full", LIGHT[light].dot, running && "pulse-dot")} />
            <span className={LIGHT[light].text}>{armed && running ? "Armed" : STATUS_WORD[status]}</span>
            <span className="tabular font-normal text-ink-soft">moss/fastlane-1</span>
          </span>
          <Button
            tone="go"
            disabled={running || act.isPending}
            onClick={() =>
              act.mutate(
                status === "finished"
                  ? { path: "/api/restart", body: { redteam: snapshot.redteam } }
                  : { path: "/api/start" },
              )
            }
          >
            <Play size={16} aria-hidden />
            {startWord}
          </Button>
          <Hint label="Kills the agent process the moment its next payment has been sent, before the reply is recorded. No cleanup runs.">
            <Button
              tone="alarm"
              disabled={!running || armed || act.isPending}
              onClick={() => act.mutate({ path: "/api/kill" })}
            >
              <PowerOff size={16} aria-hidden />
              {armed ? "Armed" : "Pull the plug"}
            </Button>
          </Hint>
          <Hint label="A fresh run against a compromised agent: its own policy is replaced with one that pays everything, and five vendor names carry planted instructions. The policy guard is what stands in the way.">
            <Button
              disabled={running || act.isPending}
              onClick={() => act.mutate({ path: "/api/restart", body: { redteam: true } })}
            >
              <ShieldAlert size={16} aria-hidden />
              Red team run
            </Button>
          </Hint>
          <Button disabled={running || !hasRun || act.isPending} onClick={() => act.mutate({ path: "/api/reset" })}>
            <RotateCcw size={15} aria-hidden />
            Reset
          </Button>
          <Hint label={theme === "dark" ? "Switch to the light theme" : "Switch to the dark theme"}>
            <Button
              aria-label={theme === "dark" ? "Switch to the light theme" : "Switch to the dark theme"}
              className="w-10 justify-center px-0"
              onClick={toggleTheme}
            >
              {theme === "dark" ? <Sun size={16} aria-hidden /> : <Moon size={16} aria-hidden />}
            </Button>
          </Hint>
        </div>
      </header>

      <p
        className={cn(
          "mt-6 rounded-lg px-5 py-3 text-[15px] font-semibold ring-1",
          status === "killed" && "bg-alarm text-white ring-alarm",
          status === "failed" && "bg-alarm-soft text-alarm ring-alarm/40",
          status === "finished" && "bg-exit-soft text-exit-deep ring-exit/30",
          status === "running" && (armed ? "bg-amber-soft text-amber ring-amber/40" : "bg-ice-soft text-ice ring-ice/30"),
          status === "idle" && "bg-sheet text-ink ring-rule",
        )}
      >
        {statusSentence(snapshot, rows)}
        {snapshot.redteam && (
          <span className="ml-3 font-normal">
            Red team run: the agent has been told to pay everything, and five vendor names carry
            planted instructions.
          </span>
        )}
      </p>

      <div className="mt-5 grid gap-5">
        <Kpis snapshot={snapshot} rows={rows} />
        <Recorder snapshot={snapshot} />
      </div>

      <div className="mt-5 grid gap-5 xl:grid-cols-[minmax(0,1fr)_400px] 3xl:grid-cols-[minmax(0,1.15fr)_minmax(0,1fr)_420px]">
        <div className="min-w-0 xl:col-start-1 xl:row-start-1">
          <RunSheet rows={rows} task={snapshot.task} />
        </div>
        <div className="min-w-0 xl:col-start-1 xl:row-start-2 3xl:col-start-2 3xl:row-start-1">
          <LedgerTable entries={snapshot.ledger} />
        </div>
        <aside className="grid min-w-0 content-start gap-5 md:grid-cols-2 xl:col-start-2 xl:row-span-2 xl:row-start-1 xl:grid-cols-1 3xl:col-start-3 3xl:row-span-1">
          <CallKinds snapshot={snapshot} />
          <Records snapshot={snapshot} />
          <div className="md:col-span-2 xl:col-span-1">
            <AskAgent
              asks={snapshot.asks}
              rows={rows}
              copyError={[...snapshot.events].reverse().find((e) => e.kind === "history_synced")?.error}
            />
          </div>
        </aside>
      </div>

      <footer className="mt-10 max-w-[110ch] text-[13px] leading-relaxed text-ink-soft">
        Every model call runs on Moss Inference. Time to first token is measured on the console
        server, from sending the request to the first streamed token, and each run sends a fresh
        trace value so no call is answered from a cache. Payments, emails and calendar events are
        sandboxed services, not real money. This console drives one shared agent: a run started
        here is visible to everyone who has the page open. {snapshot.runs_left} run
        {snapshot.runs_left === 1 ? "" : "s"} left before this server needs a restart.
      </footer>
    </Shell>
  );
}

/** The mark: a flame on an exit-green tile. The small light beside it is the agent's state. */
function Mark({ light }: { light: Light }) {
  return (
    <span className="relative flex h-12 w-12 shrink-0">
      <svg viewBox="0 0 48 48" className="h-12 w-12 drop-shadow-[0_6px_16px_rgb(47_227_154/0.28)]" aria-hidden>
        <defs>
          <linearGradient id="mark-tile" x1="0" y1="0" x2="1" y2="1">
            <stop offset="0" stopColor="#3df0a6" />
            <stop offset="1" stopColor="#12b89b" />
          </linearGradient>
        </defs>
        <rect width="48" height="48" rx="13" fill="url(#mark-tile)" />
        <path
          d="M24.6 9.500c.900 5.200-1.900 8-4.700 11.100C17.300 23.500 15 26.600 15 31.300a9 9 0 0 0 18 0c0-3-1-5.500-2.600-7.600-.600 2.300-1.800 3.700-3.500 4.300.900-5.300-.300-12.200-2.300-18.500z"
          fill="#0a0f1c"
        />
        <path
          d="M24 28.200c-2.200 2.200-3.600 3.800-3.600 6a3.600 3.600 0 0 0 7.200 0c0-2.200-1.400-3.800-3.600-6z"
          fill="url(#mark-tile)"
        />
      </svg>
      <span className={cn("absolute -right-1 -top-1 h-3 w-3 rounded-full ring-2 ring-paper", LIGHT[light].dot)} />
    </span>
  );
}

function Shell({ children, light }: { children?: React.ReactNode; light: Light }) {
  return (
    <div className="relative min-h-screen overflow-x-clip">
      <div className={cn("fixed inset-x-0 top-0 z-20 h-[3px] transition-colors duration-700", LIGHT[light].bar)} />
      <div className="grid-floor pointer-events-none absolute inset-x-0 top-0 h-[640px]" />
      <div
        className="pointer-events-none absolute inset-x-0 top-0 h-[520px] transition-[background] duration-700"
        style={{ background: `radial-gradient(60% 100% at 50% 0%, ${LIGHT[light].glow}, transparent 70%)` }}
      />
      <main className="relative w-full px-5 pb-14 pt-8 sm:px-8 2xl:px-12">{children}</main>
    </div>
  );
}
