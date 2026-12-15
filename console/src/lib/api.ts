export type WorkerStatus = "idle" | "running" | "killed" | "finished" | "failed";

export type CallPurpose = "agent" | "guard" | "arguments" | "contract";
export type PathMode = "interpreted" | "compiled" | "fallback";

export interface DrillEvent {
  kind: "drill";
  attempt: number;
  passed: boolean;
  reason: string;
  drill_ms: number;
}

export interface RunEvent {
  t: number;
  kind:
    | "run_started"
    | "run_finished"
    | "recovered"
    | "killed"
    | "invoice_started"
    | "invoice_done"
    | "model_call"
    | "read"
    | "write"
    | "history_synced"
    | "path"
    | "compiled"
    | "hotpath"
    | "blocked";
  invoice?: string;
  tool?: string;
  how?: string;
  decision?: string;
  resolution?: string;
  purpose?: CallPurpose;
  tool_call?: boolean;
  by_model?: boolean;
  mode?: PathMode;
  reason?: string;
  error?: string | null;
  ttft_ms?: number | null;
  total_ms?: number;
  events?: Array<DrillEvent | { kind: string }>;
}

export interface LedgerEntry {
  effect_id: string;
  tool: string;
  state: "PENDING" | "CONFIRMED" | "ESCALATED";
  resolution: string;
  reversible: boolean | null;
  drill_ms: number | null;
  subject: string | null;
}

export interface Ask {
  question: string;
  answer: string;
  ttft_ms: number | null;
  total_ms: number;
  t: number;
}

export interface Snapshot {
  task: string;
  redteam: boolean;
  runs_left: number;
  worker: { status: WorkerStatus; error: string; kill_armed: boolean };
  invoices: Array<{ invoice: string; vendor: string; amount_paise: number }>;
  events: RunEvent[];
  ledger: LedgerEntry[];
  counts: { payments: number; paid_twice: string[]; emails: number; calendar_events: number };
  latency: { count: number; p50: number; p90: number; max: number; under_200: number } | null;
  asks: Ask[];
  baseline: { duplicates: number; missing: number } | null;
}

export async function fetchState(): Promise<Snapshot> {
  const response = await fetch("/api/state");
  if (!response.ok) throw new Error(`The console server answered ${response.status}.`);
  return response.json();
}

export async function post<T = { ok: boolean; error?: string }>(
  path: string,
  body: unknown = {},
): Promise<T> {
  const response = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  return response.json();
}
