export type Payment = {
  id: string;
  order_id: string | null;
  status: "initiated" | "unknown" | "pending" | "failed" | "authorized" | "captured";
  amount: number;
  currency: string;
  refunded: number;
  gateway_payment_id: string | null;
  method: string;
  error: string;
  booked_to: string;
  created_at: string;
  captured_at: string | null;
  next_check_at: string | null;
};

export type Order = {
  id: string;
  reference: string;
  description: string;
  note: string;
  amount: number;
  currency: string;
  status: string;
  gateway_order_id: string | null;
  created_at: string;
  paid_at: string | null;
  payments: Payment[];
};

export type Entry = {
  id: string;
  source: string;
  text: string;
  currency: string;
  order_id: string | null;
  at: string;
  lines: { account: string; debit: number; credit: number }[];
};

export type AuditEvent = {
  id: string;
  number: number;
  at: string;
  actor: string;
  action: string;
  order: string | null;
  payment: string | null;
  details: Record<string, unknown>;
  previous: string;
  hash: string;
};

export type Incident = {
  id: string;
  kind: string;
  text: string;
  status: "open" | "closed";
  order_id: string | null;
  payment_id: string | null;
  amount: number;
  currency: string;
  opened_at: string;
  closed_at: string | null;
  closing_note: string;
};

export type Report = {
  id: string;
  payment_id: string;
  written_by: string;
  rejected_reports: string[];
  summary: string;
  facts: { evidence: string; claim: string }[];
  evidence: { id: string; kind: string; text: string; trusted: boolean }[];
  recommendation: string;
  refund_amount: number;
  gate: { allowed: boolean; rule: string; why: string };
  action: "check" | "retry" | "refund" | "review" | "nothing";
  proposal_id: string | null;
  at: string;
};

export type Refund = {
  id: string;
  payment_id: string;
  amount: number;
  currency: string;
  status: string;
  created_at: string;
};

export type SettlementRow = {
  entity_id: string;
  kind: string;
  amount: number;
  debit: number;
  credit: number;
  fee: number;
  tax: number;
  payment_id: string | null;
  verdict: string;
  why: string;
};

export type OrderDetail = Order & {
  refunds: Refund[];
  incidents: Incident[];
  events: AuditEvent[];
  entries: Entry[];
  settled: SettlementRow[];
  investigation: Report | null;
};

export type Proposal = {
  id: string;
  action: "refund" | "retry";
  order_id: string | null;
  payment_id: string | null;
  amount: number;
  currency: string;
  reason: string;
  proposed_by: string;
  status: string;
  decided_by: string;
  result: string;
  created_at: string;
  expires_at: string;
};

export type MoneyMap = {
  currency: string;
  sold: number;
  refunded: number;
  at_gateway: number;
  on_its_way: number;
  in_bank: number;
  fees: number;
  tax_to_claim: number;
  adjustments: number;
  owed_to_customers: number;
  unexplained: number;
  uncertain: number;
  late: {
    payment_id: string;
    gateway_payment_id: string;
    amount: number;
    due_at: string;
    days_late: number;
  }[];
  late_amount: number;
  orders: Record<string, number>;
  proposals_waiting: number;
  incidents_open: number;
};

export type Settlement = {
  id: string;
  gateway_settlement_id: string;
  utr: string;
  currency: string;
  net: number;
  fee: number;
  tax: number;
  bank_amount: number | null;
  bank_at: string | null;
  created_at: string;
  rows: SettlementRow[];
};

export type Me = {
  actor: string;
  role: string;
  can: string[];
  gateway: { id: string; provider: string; key_id: string; webhook_path: string };
  demo: boolean;
  ai: string | null;
};
