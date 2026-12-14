import type { DrillEvent, RunEvent, Snapshot } from "./api";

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
      case "invoice_done":
        if (row) {
          row.decision = event.decision ?? "";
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

export function modelCalls(events: RunEvent[]) {
  return events
    .filter((e) => e.kind === "model_call" && typeof e.ttft_ms === "number")
    .map((e) => ({ ms: e.ttft_ms as number, purpose: e.purpose ?? "agent" }));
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
