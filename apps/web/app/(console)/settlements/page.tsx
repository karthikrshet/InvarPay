"use client";

import { type FormEvent, useState } from "react";

import { useMe } from "@/components/shell";
import { Done, Empty, Head, Loading, Money, Problem, Status } from "@/components/ui";
import { api, paise, useAction, useLoad, when } from "@/lib/api";
import type { Settlement } from "@/lib/types";

type Imported = { rows: number; new_rows: number; problems: number };
const told = (r: Imported) =>
  r.rows === 0
    ? "The gateway has nothing to report for this day."
    : `${r.rows} rows, ${r.new_rows} of them new, ${r.problems} with a problem.`;

export default function Settlements() {
  const me = useMe();
  const { data, error, load } = useLoad<{ items: Settlement[] }>("/v1/settlements");
  const { busy, error: problem, done, run } = useAction();
  const [bank, setBank] = useState<Record<string, string>>({});
  const may = me.can.includes("settlements");
  const sandbox = me.gateway.provider === "sandbox" && me.can.includes("sandbox");

  const fetchDay = (day: Date) =>
    api<Imported>("POST", "/v1/settlements/fetch", {
      year: day.getUTCFullYear(),
      month: day.getUTCMonth() + 1,
      day: day.getUTCDate(),
    });

  function upload(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const file = new FormData(form).get("file") as File;
    void run("upload", async () => {
      const result = await api<Imported>("POST", "/v1/settlements/import", {
        report: await file.text(),
      });
      form.reset();
      await load();
      return told(result);
    });
  }

  return (
    <>
      <Head title="Settlements">
        Your books, the report of the gateway and the bank account. Whatever does not fit is named, to
        the paisa.
      </Head>
      <Problem text={problem ?? error} />
      <Done text={done} />
      {may ? (
        <div className="row">
          <button
            disabled={busy !== null}
            onClick={() =>
              run("fetch", async () => {
                const result = await fetchDay(new Date());
                await load();
                return told(result);
              })
            }
          >
            Get today’s report from the gateway
          </button>
          {sandbox ? (
            <button
              disabled={busy !== null}
              onClick={() =>
                run("settle", async () => {
                  await api("POST", "/v1/sandbox/settle", { fee_bps: 236 });
                  const result = await fetchDay(new Date());
                  await load();
                  return `The sandbox paid out, and kept 2.36% instead of 2%. ${told(result)}`;
                })
              }
            >
              Let the sandbox pay out, with a fee that is too high
            </button>
          ) : null}
        </div>
      ) : null}
      {may ? (
        <form className="row" style={{ marginTop: 14 }} onSubmit={upload}>
          <label htmlFor="file">Or a file from the dashboard (CSV or JSON)</label>
          <input id="file" name="file" type="file" accept=".csv,.json,text/csv" required />
          <button disabled={busy !== null}>Import it</button>
        </form>
      ) : null}
      {!data ? (
        error ? null : (
          <Loading />
        )
      ) : data.items.length === 0 ? (
        <Empty>No settlement has been imported yet.</Empty>
      ) : (
        data.items.map((s) => {
          const problems = s.rows.filter((r) => r.verdict !== "fits");
          return (
            <section key={s.id}>
              <h2>
                {when(s.created_at)}: <Money amount={s.net} currency={s.currency} />
              </h2>
              <dl className="facts">
                <dt>Reference at the bank</dt>
                <dd className="num">{s.utr || "not known yet"}</dd>
                <dt>Fees and GST</dt>
                <dd>
                  <Money amount={s.fee} currency={s.currency} /> and{" "}
                  <Money amount={s.tax} currency={s.currency} />
                </dd>
                <dt>In the bank</dt>
                <dd>
                  {s.bank_amount === null ? (
                    may ? (
                      <form
                        className="row"
                        onSubmit={(event) => {
                          event.preventDefault();
                          void run(s.id, async () => {
                            const amount = paise(bank[s.id] ?? "");
                            if (!amount) throw new Error("Write the amount that arrived, in rupees");
                            const result = await api<{ missing: number }>(
                              "POST",
                              "/v1/settlements/bank",
                              { utr: s.utr, amount },
                            );
                            await load();
                            return result.missing
                              ? "It does not fit. The difference is under Decisions."
                              : "It fits, to the paisa.";
                          });
                        }}
                      >
                        <input
                          aria-label="Amount that arrived, in rupees"
                          placeholder="What arrived, in rupees"
                          inputMode="decimal"
                          required
                          value={bank[s.id] ?? ""}
                          onChange={(event) => setBank({ ...bank, [s.id]: event.target.value })}
                        />
                        <button disabled={busy !== null || !s.utr}>Confirm</button>
                      </form>
                    ) : (
                      "not confirmed yet"
                    )
                  ) : (
                    <>
                      <Money amount={s.bank_amount} currency={s.currency} />{" "}
                      {s.bank_amount === s.net ? (
                        <Status value="fits" />
                      ) : (
                        <span className="status bad">
                          <Money amount={s.net - s.bank_amount} currency={s.currency} /> missing
                        </span>
                      )}
                    </>
                  )}
                </dd>
              </dl>
              <details open={problems.length > 0} style={{ marginTop: 12 }}>
                <summary>
                  {s.rows.length} rows, {problems.length} with a problem
                </summary>
                <div className="scroll" style={{ marginTop: 8 }}>
                  <table>
                    <thead>
                      <tr>
                        <th>Id at the gateway</th>
                        <th>Kind</th>
                        <th>Compared with our books</th>
                        <th className="r">Amount</th>
                        <th className="r">Fee and GST</th>
                        <th className="r">Paid out</th>
                      </tr>
                    </thead>
                    <tbody>
                      {(problems.length ? problems : s.rows).map((r) => (
                        <tr key={r.entity_id}>
                          <td className="num id">{r.entity_id}</td>
                          <td>{r.kind}</td>
                          <td>
                            {r.verdict === "fits" ? (
                              <Status value="fits" />
                            ) : (
                              <>
                                <span className="status bad">{r.verdict}</span>
                                <br />
                                {r.why}
                              </>
                            )}
                          </td>
                          <td className="r">
                            <Money amount={r.amount} currency={s.currency} />
                          </td>
                          <td className="r">
                            <Money amount={r.fee + r.tax} currency={s.currency} />
                          </td>
                          <td className="r">
                            <Money amount={r.credit - r.debit} currency={s.currency} />
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </details>
            </section>
          );
        })
      )}
    </>
  );
}
