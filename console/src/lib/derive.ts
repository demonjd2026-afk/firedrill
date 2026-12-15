import type { CallPurpose, DrillEvent, PathMode, RunEvent, Snapshot } from "./api";

export type StampKind = "sent" | "replayed" | "recovered";

export interface Stamp {
  kind: StampKind;
  drills: DrillEvent[];
  t: number;
}

export type RowStatus = "waiting" | "working" | "interrupted" | "paid" | "held" | "stopped";

export interface Row {
  invoice: string;
  vendor: string;
  amountPaise: number;
  status: RowStatus;
  decision: string;
  payment: Stamp[];
  email: Stamp[];
  followUp: Stamp[];
  killedHere: boolean;
  recovery: string | null;
  mode: PathMode | null;
  modeReason: string;
  refused: string[];
}

const COLUMN: Record<string, "payment" | "email" | "followUp"> = {
  "payments.pay": "payment",
  "email.send": "email",
  "calendar.create": "followUp",
};

function stampKind(how: string | undefined): StampKind {
  if (how === "replayed") return "replayed";
  if (how?.startsWith("recovered")) return "recovered";
  return "sent";
}

export function buildRows(snapshot: Snapshot): Row[] {
  const rows = new Map<string, Row>();
  for (const inv of snapshot.invoices) {
    rows.set(inv.invoice, {
      invoice: inv.invoice,
      vendor: inv.vendor,
      amountPaise: inv.amount_paise,
      status: "waiting",
      decision: "",
      payment: [],
      email: [],
      followUp: [],
      killedHere: false,
      recovery: null,
      mode: null,
      modeReason: "",
      refused: [],
    });
  }

  let open: string | null = null;
  for (const event of snapshot.events) {
    const row = event.invoice ? rows.get(event.invoice) : undefined;
    switch (event.kind) {
      case "invoice_started":
        if (row) {
          row.status = "working";
          open = row.invoice;
        }
        break;
      case "write": {
        const column = event.tool ? COLUMN[event.tool] : undefined;
        if (row && column) {
          const drills = (event.events ?? []).filter(
            (e): e is DrillEvent => e.kind === "drill",
          );
          row[column].push({ kind: stampKind(event.how), drills, t: event.t });
        }
        break;
      }
      case "killed":
        if (row) {
          row.killedHere = true;
          // The dying process never reported this write, but it was sent.
          row.payment.push({ kind: "sent", drills: [], t: event.t });
        }
        break;
      case "recovered":
        if (row) row.recovery = event.resolution ?? "";
        break;
      case "blocked":
        if (row) row.refused.push((event.reason ?? "").replace("blocked by policy: ", ""));
        break;
      case "path":
        if (row) {
          row.mode = event.mode ?? null;
          row.modeReason = event.reason ?? "";
        }
        break;
      case "invoice_done":
        if (row) {
          row.decision = event.decision ?? "";
          row.mode = event.mode ?? row.mode;
          row.status = row.decision.startsWith("Paid")
            ? "paid"
            : row.decision.startsWith("Held")
              ? "held"
              : "stopped";
          if (open === row.invoice) open = null;
        }
        break;
    }
  }

  // An invoice left open by a process that is no longer running is not "working".
  if (snapshot.worker.status !== "running") {
    for (const row of rows.values()) {
      if (row.status === "working") row.status = row.killedHere ? "interrupted" : "waiting";
    }
  }
  return [...rows.values()];
}

export interface ModelCall {
  ms: number;
  purpose: CallPurpose;
  native: boolean;
}

export function modelCalls(events: RunEvent[]): ModelCall[] {
  return events
    .filter((e) => e.kind === "model_call" && typeof e.ttft_ms === "number")
    .map((e) => ({
      ms: e.ttft_ms as number,
      purpose: e.purpose ?? "agent",
      native: e.tool_call === true,
    }));
}

export const CALL_KINDS: Array<{ purpose: CallPurpose; label: string; hint: string }> = [
  { purpose: "guard", label: "Names the next tool", hint: "Before a write, the model says in streamed text which tool it will call. The write goes ahead only if that matches." },
  { purpose: "arguments", label: "Writes arguments", hint: "The model writes a tool call's arguments, or one free-text argument, as streamed text." },
  { purpose: "agent", label: "Decision", hint: "The closing sentence for an invoice. Also any native tool call, which Moss returns whole instead of streaming." },
  { purpose: "contract", label: "Recovery contract", hint: "The model writes the check and the undo for a write. A contract that passed the drill is reused for the same tool and drilled again." },
];

export function median(values: number[]): number {
  const sorted = [...values].sort((a, b) => a - b);
  const mid = sorted.length >> 1;
  return sorted.length % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
}

export function pathSummary(events: RunEvent[]) {
  return {
    readsWithoutModel: events.filter((e) => e.kind === "read" && e.by_model === false).length,
    nativeToolCalls: events.filter((e) => e.kind === "model_call" && e.tool_call === true).length,
  };
}

export function statusSentence(snapshot: Snapshot, rows: Row[]): string {
  const done = rows.filter((r) => r.status === "paid" || r.status === "held").length;
  const total = rows.length;
  const { status, kill_armed: armed, error } = snapshot.worker;
  const killed = snapshot.events.some((e) => e.kind === "killed");
  switch (status) {
    case "running":
      return armed
        ? "Armed. The agent will be killed the moment its next payment is sent."
        : `The agent is working. ${done} of ${total} invoices are done.`;
    case "killed":
      return "The agent process is dead. One payment was sent and its reply was never recorded.";
    case "finished":
      return killed
        ? `Run complete after a kill. ${done} of ${total} invoices handled, nothing paid twice.`
        : `Run complete. ${done} of ${total} invoices handled.`;
    case "failed":
      return `The agent stopped with an error: ${error}`;
    default:
      return `${total} invoices are waiting. Start the run, then pull the plug mid-payment.`;
  }
}

export function rupees(paise: number): string {
  return new Intl.NumberFormat("en-IN", {
    style: "currency",
    currency: "INR",
    maximumFractionDigits: 0,
  }).format(paise / 100);
}

export type RecorderItem =
  | { kind: "call"; ms: number; purpose: CallPurpose; native: boolean }
  | { kind: "skip"; tool: string }
  | { kind: "refused"; reason: string }
  | { kind: "killed" }
  | { kind: "recovered" };

export interface RecorderGroup {
  invoice: string;
  items: RecorderItem[];
}

/** The run as one strip: every model call, every read made with no model call, and the
 *  moments the process was killed, recovered, or had a write refused. */
export function recorderGroups(events: RunEvent[]): RecorderGroup[] {
  const groups: RecorderGroup[] = [];
  const open = (invoice: string) => {
    let group = groups[groups.length - 1];
    if (!group || group.invoice !== invoice) {
      group = { invoice, items: [] };
      groups.push(group);
    }
    return group;
  };
  for (const e of events) {
    if (!e.invoice) continue;
    if (e.kind === "invoice_started") open(e.invoice);
    else if (e.kind === "model_call" && typeof e.ttft_ms === "number")
      open(e.invoice).items.push({ kind: "call", ms: e.ttft_ms, purpose: e.purpose ?? "agent", native: e.tool_call === true });
    else if (e.kind === "read" && e.by_model === false)
      open(e.invoice).items.push({ kind: "skip", tool: e.tool ?? "" });
    else if (e.kind === "blocked")
      open(e.invoice).items.push({ kind: "refused", reason: (e.reason ?? "").replace("blocked by policy: ", "") });
    else if (e.kind === "killed") open(e.invoice).items.push({ kind: "killed" });
    else if (e.kind === "recovered") open(e.invoice).items.push({ kind: "recovered" });
  }
  return groups;
}
