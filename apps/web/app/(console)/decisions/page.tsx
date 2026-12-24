"use client";

import { useState } from "react";

import { useMe } from "@/components/shell";
import { Done, Empty, Head, Loading, Money, OrderLink, Problem, Status } from "@/components/ui";
import { api, useAction, useLoad, when } from "@/lib/api";
import type { Incident, Proposal } from "@/lib/types";

export default function Decisions() {
  const me = useMe();
  const proposals = useLoad<{ items: Proposal[] }>("/v1/proposals");
  const incidents = useLoad<{ items: Incident[]; total: number }>("/v1/incidents?status=open");
  const { busy, error, done, run } = useAction();
  const [notes, setNotes] = useState<Record<string, string>>({});
  const mayDecide = me.can.includes("approve");
  const waiting = proposals.data?.items.filter((p) => p.status === "waiting") ?? [];
  const past = proposals.data?.items.filter((p) => p.status !== "waiting") ?? [];
  const reload = () => Promise.all([proposals.load(), incidents.load()]);

  const decide = (proposal: Proposal, answer: "approve" | "reject") =>
    run(proposal.id, async () => {
      const result = await api<Proposal>("POST", `/v1/proposals/${proposal.id}/${answer}`);
      await reload();
      return result.status === "rejected" ? "Said no. Nothing moved." : `${result.result}.`;
    });

  return (
    <>
      <Head title="Decisions">
        Programs and AIs can only propose. Money moves when a person says yes here, and the rules are
        checked once more in that moment.
      </Head>
      <Problem text={error ?? proposals.error ?? incidents.error} />
      <Done text={done} />
      <h2>Waiting for you</h2>
      {!proposals.data ? (
        <Loading />
      ) : waiting.length === 0 ? (
        <Empty>Nothing is waiting.</Empty>
      ) : (
        waiting.map((p) => (
          <div className="sheet" key={p.id} style={{ marginBottom: 14 }}>
            <p className="strong">
              <b>
                {p.action === "refund" ? "Refund " : "Charge again"}
                {p.action === "refund" ? <Money amount={p.amount} currency={p.currency} /> : null}
              </b>
              <br />
              {p.reason || "No reason was given"}
            </p>
            <p>
              Proposed by {p.proposed_by}, {when(p.created_at)}.{" "}
              {p.order_id ? <OrderLink id={p.order_id}>Look at the order</OrderLink> : null}
            </p>
            {mayDecide ? (
              <div className="row">
                <button className="main" disabled={busy !== null} onClick={() => decide(p, "approve")}>
                  {p.action === "refund" ? "Yes, refund it" : "Yes, charge again"}
                </button>
                <button disabled={busy !== null} onClick={() => decide(p, "reject")}>
                  No
                </button>
              </div>
            ) : null}
          </div>
        ))
      )}

      <h2>Things to look at</h2>
      {!incidents.data ? (
        <Loading />
      ) : incidents.data.items.length === 0 ? (
        <Empty>All money is explained.</Empty>
      ) : (
        incidents.data.items.map((i) => (
          <div className="sheet" key={i.id} style={{ marginBottom: 14 }}>
            <p>
              {i.text}{" "}
              <small>
                {when(i.opened_at)}.{" "}
                {i.order_id ? <OrderLink id={i.order_id}>Look at the order</OrderLink> : null}
              </small>
            </p>
            {mayDecide ? (
              <form
                className="row"
                onSubmit={(event) => {
                  event.preventDefault();
                  void run(i.id, async () => {
                    await api("POST", `/v1/incidents/${i.id}/close`, { note: notes[i.id] });
                    await reload();
                  });
                }}
              >
                <input
                  aria-label="How was it solved?"
                  placeholder="How was it solved?"
                  required
                  minLength={3}
                  style={{ flex: "1 1 240px" }}
                  value={notes[i.id] ?? ""}
                  onChange={(event) => setNotes({ ...notes, [i.id]: event.target.value })}
                />
                <button disabled={busy !== null}>Close it</button>
              </form>
            ) : null}
          </div>
        ))
      )}

      {past.length ? (
        <>
          <h2>Decided</h2>
          <div className="scroll">
            <table>
              <thead>
                <tr>
                  <th>What</th>
                  <th>Proposed by</th>
                  <th>Decided by</th>
                  <th>Status</th>
                  <th>Result</th>
                </tr>
              </thead>
              <tbody>
                {past.map((p) => (
                  <tr key={p.id}>
                    <td>
                      {p.action} {p.amount ? <Money amount={p.amount} currency={p.currency} /> : null}
                    </td>
                    <td>{p.proposed_by}</td>
                    <td>{p.decided_by}</td>
                    <td>
                      <Status value={p.status} />
                    </td>
                    <td className="id">{p.result}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      ) : null}
    </>
  );
}
