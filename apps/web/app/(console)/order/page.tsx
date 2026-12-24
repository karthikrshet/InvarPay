"use client";

import { useSearchParams } from "next/navigation";
import { Suspense, useState } from "react";

import { useMe } from "@/components/shell";
import { Done, Empty, Head, Loading, Money, Problem, Status } from "@/components/ui";
import { api, money, newKey, paise, useAction, useLoad, when } from "@/lib/api";
import type { OrderDetail, Payment, Proposal, Report } from "@/lib/types";

const ACTIONS: Record<Report["action"], string> = {
  check: "Ask the gateway, and do not charge again",
  retry: "The customer can pay again",
  refund: "Give money back",
  review: "A person has to look at this",
  nothing: "Nothing to do",
};

function Investigation({ report }: { report: Report }) {
  return (
    <div className="sheet">
      <p className="strong">
        <b>{ACTIONS[report.action]}</b>
        <br />
        {report.summary}
      </p>
      {!report.gate.allowed ? (
        <p className="bad">
          {report.written_by} wanted “{report.recommendation}”
          {report.refund_amount ? ` over ${money(report.refund_amount)}` : ""}. The gate stopped it:{" "}
          {report.gate.why}.
        </p>
      ) : null}
      {report.rejected_reports.length ? (
        <div className="bad">
          {report.rejected_reports.length} reports of the model were thrown away:
          {report.rejected_reports.map((text) => (
            <div key={text}>{text}</div>
          ))}
        </div>
      ) : null}
      <div>
        {report.evidence.map((piece) => {
          const used = report.facts.some((fact) => fact.evidence === piece.id);
          return (
            <p key={piece.id} style={{ margin: "0 0 7px", opacity: used || !piece.trusted ? 1 : 0.72 }}>
              <b>{piece.id}</b>{" "}
              {piece.trusted ? null : <span className="status bad">not to be believed: </span>}
              <span className="note">{piece.text}</span>
            </p>
          );
        })}
      </div>
      <p>
        <small>
          Written by {report.written_by === "rules" ? "the built-in rules" : report.written_by},{" "}
          {when(report.at)}
        </small>
      </p>
    </div>
  );
}

function OrderPage() {
  const me = useMe();
  const id = useSearchParams().get("id");
  const { data: order, error, load } = useLoad<OrderDetail>(id ? `/v1/orders/${id}` : null);
  const { busy, error: problem, done, run } = useAction();
  const [refund, setRefund] = useState("");
  if (error) return <Problem text={error} />;
  if (!order) return <Loading />;

  const act = (name: string, work: () => Promise<string | void>) =>
    run(name, async () => {
      try {
        return await work();
      } finally {
        await load();
      }
    });
  const last: Payment | undefined = order.payments.at(-1);
  const captured = order.payments.find((p) => p.status === "captured" && p.refunded < p.amount);
  const pending = order.payments.find((p) => p.status === "pending" || p.status === "failed");
  const sandbox = me.gateway.provider === "sandbox" && me.can.includes("sandbox");
  const pay = () => api<Payment>("POST", `/v1/orders/${order.id}/pay`, undefined, newKey());
  const trouble = (what: string) => api("POST", "/v1/sandbox/trouble", { what });

  return (
    <>
      <Head title={order.reference || "Order"}>{order.description}</Head>
      <dl className="facts">
        <dt>Status</dt>
        <dd>
          <Status value={order.status} />
        </dd>
        <dt>Amount</dt>
        <dd>
          <Money amount={order.amount} currency={order.currency} />
        </dd>
        <dt>At the gateway</dt>
        <dd className="num">{order.gateway_order_id ?? "not registered yet"}</dd>
        <dt>Created</dt>
        <dd>{when(order.created_at)}</dd>
      </dl>

      <div className="row" style={{ margin: "20px 0 4px" }}>
        {me.can.includes("orders") ? (
          <button
            className="main"
            disabled={busy !== null}
            onClick={() =>
              act("pay", async () => {
                const payment = await pay();
                return `The payment is ${payment.status}.`;
              })
            }
          >
            Charge the customer
          </button>
        ) : null}
        <button
          disabled={busy !== null}
          onClick={() =>
            act("check", async () => {
              const answer = await api<{ gateway_knows: number }>(
                "POST",
                `/v1/orders/${order.id}/check`,
              );
              return `The gateway knows ${answer.gateway_knows} payments of this order.`;
            })
          }
        >
          Ask the gateway
        </button>
        <button
          disabled={busy !== null || !last}
          onClick={() =>
            act("ask", async () => {
              await api("POST", `/v1/payments/${last?.id}/investigate`, {
                propose: me.can.includes("propose"),
              });
            })
          }
        >
          {busy === "ask" ? "Investigating…" : "Investigate"}
        </button>
      </div>
      <Problem text={problem} />
      <Done text={done} />

      {sandbox ? (
        <details>
          <summary>Break something first</summary>
          <div className="row" style={{ margin: "10px 0" }}>
            {(
              [
                ["The answer gets lost", ["webhooks lost", "answer lost"]],
                ["The request gets lost", ["webhooks lost", "request lost"]],
                ["The card is declined", ["decline"]],
              ] as const
            ).map(([name, what]) => (
              <button
                key={name}
                disabled={busy !== null}
                onClick={() =>
                  act(name, async () => {
                    for (const item of what) await trouble(item);
                    try {
                      const payment = await pay();
                      return `${name}. InvarPay writes down: ${payment.status}. Now charge again, or ask the gateway.`;
                    } finally {
                      await trouble("webhooks work");
                    }
                  })
                }
              >
                {name}
              </button>
            ))}
            <button
              disabled={busy !== null}
              onClick={() =>
                act("cheap", async () => {
                  await api("POST", "/v1/sandbox/customer", { order_id: order.id, amount: 100 });
                  return "The customer changed the page, and paid ₹1.00.";
                })
              }
            >
              The customer pays ₹1
            </button>
            {pending ? (
              <button
                disabled={busy !== null}
                onClick={() =>
                  act("yes", async () => {
                    await api("POST", "/v1/sandbox/bank", { payment_id: pending.id, answer: "yes" });
                    return "The bank said yes after all.";
                  })
                }
              >
                The bank says yes, hours later
              </button>
            ) : null}
          </div>
        </details>
      ) : null}

      <h2>Payments</h2>
      {order.payments.length === 0 ? (
        <Empty>Nobody has tried to pay yet.</Empty>
      ) : (
        <div className="scroll">
          <table>
            <thead>
              <tr>
                <th>Payment at the gateway</th>
                <th>Status</th>
                <th>Started</th>
                <th>What was said</th>
                <th className="r">Refunded</th>
                <th className="r">Amount</th>
              </tr>
            </thead>
            <tbody>
              {order.payments.map((p) => (
                <tr key={p.id}>
                  <td className="num id">{p.gateway_payment_id ?? "no name yet"}</td>
                  <td>
                    <Status value={p.status} />
                  </td>
                  <td>{when(p.created_at)}</td>
                  <td>
                    {p.error}
                    {p.booked_to === "2020" ? "Belongs to the customer" : ""}
                    {p.booked_to === "2090" ? "Unexplained money" : ""}
                  </td>
                  <td className="r">{p.refunded ? <Money amount={p.refunded} /> : ""}</td>
                  <td className="r">
                    <Money amount={p.amount} currency={p.currency} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {captured && me.can.includes("propose") ? (
        <form
          className="row"
          style={{ marginTop: 14 }}
          onSubmit={(event) => {
            event.preventDefault();
            void act("refund", async () => {
              const amount = paise(refund);
              if (!amount) throw new Error("Write the amount in rupees, for example 500");
              await api<Proposal>("POST", "/v1/proposals", {
                action: "refund",
                payment_id: captured.id,
                amount,
                reason: "Asked for in the console",
              });
              setRefund("");
              return "The refund waits under Decisions. Nothing has moved yet.";
            });
          }}
        >
          <label htmlFor="refund">Refund, in rupees</label>
          <input
            id="refund"
            size={10}
            inputMode="decimal"
            value={refund}
            onChange={(event) => setRefund(event.target.value)}
          />
          <button disabled={busy !== null || !refund}>Propose it</button>
        </form>
      ) : null}

      {order.incidents.length ? (
        <>
          <h2>To look at</h2>
          <div className="sheet">
            {order.incidents.map((i) => (
              <p key={i.id} className={i.status === "open" ? "bad" : ""}>
                {i.text} {i.status === "closed" ? `Solved: ${i.closing_note}.` : ""}
              </p>
            ))}
          </div>
        </>
      ) : null}

      <div className="cols" style={{ marginTop: 30 }}>
        <div>
          <h2>What happened</h2>
          <ol className="time">
            {order.events.map((event) => (
              <li key={event.id}>
                <span className="num">{when(event.at)}</span>
                <span>
                  {event.action.replace(".", " ")}
                  <small>
                    {event.actor}
                    {event.details.why ? `: ${String(event.details.why)}` : ""}
                    {event.details.source ? `, learned from the ${String(event.details.source)}` : ""}
                  </small>
                </span>
              </li>
            ))}
          </ol>
        </div>
        <div>
          <h2>Investigation</h2>
          {order.investigation ? (
            <Investigation report={order.investigation} />
          ) : (
            <Empty>Nobody has investigated this order yet.</Empty>
          )}
          <h2>In the books</h2>
          {order.entries.length === 0 ? <Empty>No money has moved.</Empty> : null}
          {order.entries.map((entry) => (
            <div key={entry.id} className="scroll" style={{ marginBottom: 14 }}>
              <table>
                <thead>
                  <tr>
                    <th>{entry.text}</th>
                    <th className="r">Debit</th>
                    <th className="r">Credit</th>
                  </tr>
                </thead>
                <tbody>
                  {entry.lines.map((line) => (
                    <tr key={line.account}>
                      <td>{line.account}</td>
                      <td className="r">{line.debit ? <Money amount={line.debit} /> : ""}</td>
                      <td className="r">{line.credit ? <Money amount={line.credit} /> : ""}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ))}
        </div>
      </div>
    </>
  );
}

export default function Page() {
  return (
    <Suspense>
      <OrderPage />
    </Suspense>
  );
}
