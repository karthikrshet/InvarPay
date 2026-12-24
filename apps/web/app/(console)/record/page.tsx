"use client";

import { useEffect, useState } from "react";

import { Done, Head, Loading, OrderLink, Pager, Problem } from "@/components/ui";
import { api, useAction, useLoad, when } from "@/lib/api";
import type { AuditEvent } from "@/lib/types";

type Noted = { count: number; hash: string; root: string };
type Verdict = {
  valid: boolean;
  count: number;
  problem: string;
  compared_with_noted_head: boolean;
  head: Noted | null;
};
const PLACE = "invarpay-noted-head";
const SIZE = 50;

function remembered(): Noted | null {
  try {
    return JSON.parse(localStorage.getItem(PLACE) ?? "null");
  } catch {
    return null;
  }
}

export default function RecordPage() {
  const [page, setPage] = useState(1);
  const { data, error } = useLoad<{ items: AuditEvent[]; total: number }>(
    `/v1/audit?page=${page}&size=${SIZE}`,
  );
  const [noted, setNoted] = useState<Noted | null>(null);
  const [verdict, setVerdict] = useState<Verdict | null>(null);
  const { busy, error: problem, done, run } = useAction();
  useEffect(() => setNoted(remembered()), []);

  const verify = () =>
    run("verify", async () => {
      setVerdict(await api<Verdict>("POST", "/v1/audit/verify", noted ?? undefined));
    });

  const note = (head: Noted) =>
    run("note", async () => {
      localStorage.setItem(PLACE, JSON.stringify(head));
      setNoted(head);
      return "Noted in this browser. From now on, a rewritten history up to here is found.";
    });

  const save = (event: AuditEvent) =>
    run(event.id, async () => {
      const proof = await api("GET", `/v1/audit/${event.id}/proof`);
      const link = document.createElement("a");
      link.href = URL.createObjectURL(
        new Blob([JSON.stringify(proof, null, 2)], { type: "application/json" }),
      );
      link.download = `proof-${event.number}.json`;
      link.click();
      URL.revokeObjectURL(link.href);
      return `Saved. Anybody can check it with: invarpay proof proof-${event.number}.json`;
    });

  return (
    <>
      <Head title="Record">
        Every event holds the hash of the one before it. Whoever changes one in the database breaks the
        chain, and the check names the place.
      </Head>
      <div className="row">
        <button className="main" disabled={busy !== null} onClick={verify}>
          {busy === "verify" ? "Computing…" : "Compute every hash again"}
        </button>
        {verdict?.valid && verdict.head?.count ? (
          <button disabled={busy !== null} onClick={() => verdict.head && note(verdict.head)}>
            Note the last hash in this browser
          </button>
        ) : null}
      </div>
      <Problem text={problem ?? error} />
      <Done text={done} />
      {verdict ? (
        verdict.valid ? (
          <p className="done">
            All {verdict.count} events are as they were written
            {verdict.compared_with_noted_head ? ", and they fit to the hash that you noted" : ""}.
          </p>
        ) : (
          <p className="problem">{verdict.problem}.</p>
        )
      ) : null}
      {noted ? (
        <p>
          <small className="empty">
            Noted here: event {noted.count}, <span className="num">{noted.hash.slice(0, 16)}…</span>
          </small>
        </p>
      ) : null}
      {!data ? (
        error ? null : (
          <Loading />
        )
      ) : (
        <>
          <div className="scroll" style={{ marginTop: 18 }}>
            <table>
              <thead>
                <tr>
                  <th className="r">No.</th>
                  <th>When</th>
                  <th>What</th>
                  <th>Who</th>
                  <th>Hash</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {data.items.map((event) => (
                  <tr key={event.id}>
                    <td className="r num">{event.number}</td>
                    <td>{when(event.at)}</td>
                    <td>
                      {event.order ? (
                        <OrderLink id={event.order}>{event.action.replace(".", " ")}</OrderLink>
                      ) : (
                        event.action.replace(".", " ")
                      )}
                    </td>
                    <td className="id">{event.actor}</td>
                    <td className="num">{event.hash.slice(0, 12)}</td>
                    <td className="r">
                      <button disabled={busy !== null} onClick={() => save(event)}>
                        Proof
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <Pager page={page} size={SIZE} total={data.total} go={setPage} />
        </>
      )}
    </>
  );
}
