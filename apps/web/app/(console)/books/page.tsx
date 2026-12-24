"use client";

import { useState } from "react";

import { Head, Loading, Money, OrderLink, Pager, Problem } from "@/components/ui";
import { useLoad, when } from "@/lib/api";
import type { Entry } from "@/lib/types";

type Statement = {
  accounts: {
    code: string;
    name: string;
    kind: string;
    meaning: string;
    debit: number;
    credit: number;
  }[];
  debits: number;
  credits: number;
  balanced: boolean;
  broken_entries: string[];
};
const SIZE = 25;

export default function Books() {
  const [page, setPage] = useState(1);
  const books = useLoad<Statement>("/v1/ledger");
  const journal = useLoad<{ items: Entry[]; total: number }>(
    `/v1/ledger/entries?page=${page}&size=${SIZE}`,
  );
  const b = books.data;
  const names = Object.fromEntries(b?.accounts.map((a) => [a.code, a.name]) ?? []);
  return (
    <>
      <Head title="Books">
        Double entry: whatever leaves one account arrives in another. The sums below are added up from
        the entries every time this page opens.
      </Head>
      <Problem text={books.error ?? journal.error} />
      {!b ? (
        books.error ? null : (
          <Loading />
        )
      ) : (
        <>
          <p className={b.balanced ? "done" : "problem"}>
            {b.balanced
              ? "The two sides are equal."
              : `The two sides are not equal. ${b.broken_entries.length} entries were changed in the database.`}
          </p>
          <div className="scroll">
            <table>
              <thead>
                <tr>
                  <th>Account</th>
                  <th>What it means</th>
                  <th className="r">Debit</th>
                  <th className="r">Credit</th>
                </tr>
              </thead>
              <tbody>
                {b.accounts.map((a) => (
                  <tr key={a.code}>
                    <td>
                      <span className="num">{a.code}</span> {a.name}
                    </td>
                    <td>{a.meaning}</td>
                    <td className="r">{a.debit ? <Money amount={a.debit} /> : ""}</td>
                    <td className="r">{a.credit ? <Money amount={a.credit} /> : ""}</td>
                  </tr>
                ))}
                <tr>
                  <th colSpan={2}>Sum</th>
                  <th className="r">
                    <Money amount={b.debits} />
                  </th>
                  <th className="r">
                    <Money amount={b.credits} />
                  </th>
                </tr>
              </tbody>
            </table>
          </div>
        </>
      )}
      <h2>Journal</h2>
      {!journal.data ? (
        <Loading />
      ) : (
        <>
          <div className="scroll">
            <table>
              <thead>
                <tr>
                  <th>When</th>
                  <th>Why</th>
                  <th>Debit</th>
                  <th>Credit</th>
                </tr>
              </thead>
              <tbody>
                {journal.data.items.map((entry) => (
                  <tr key={entry.id}>
                    <td>{when(entry.at)}</td>
                    <td className="id">
                      {entry.order_id ? (
                        <OrderLink id={entry.order_id}>{entry.text}</OrderLink>
                      ) : (
                        entry.text
                      )}
                    </td>
                    {(["debit", "credit"] as const).map((side) => (
                      <td key={side}>
                        {entry.lines
                          .filter((line) => line[side])
                          .map((line) => (
                            <div key={line.account}>
                              <Money amount={line[side]} currency={entry.currency} />{" "}
                              {names[line.account] ?? line.account}
                            </div>
                          ))}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <Pager page={page} size={SIZE} total={journal.data.total} go={setPage} />
        </>
      )}
    </>
  );
}
