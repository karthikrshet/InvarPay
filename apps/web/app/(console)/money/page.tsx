"use client";

import Link from "next/link";

import { Head, Loading, Money, Problem } from "@/components/ui";
import { money, useLoad, when } from "@/lib/api";
import type { MoneyMap } from "@/lib/types";

type Part = { name: string; amount: number; color: string };

/** The parts of one bar, with their amounts below. Parts of nothing are left out. */
function Bar({ title, parts }: { title: string; parts: Part[] }) {
  const shown = parts.filter((part) => part.amount !== 0);
  const total = parts.reduce((sum, part) => sum + part.amount, 0);
  return (
    <>
      <h3>
        {title}: <Money amount={total} />
      </h3>
      <div
        className="split"
        role="img"
        aria-label={shown.map((p) => `${p.name} ${money(p.amount)}`).join(", ")}
      >
        {shown.map((p) => (
          <i key={p.name} style={{ flexGrow: Math.max(p.amount, 0), background: p.color }} />
        ))}
      </div>
      <ul className="keys">
        {shown.map((p) => (
          <li key={p.name}>
            <i style={{ background: p.color }} />
            {p.name}
            <Money amount={p.amount} />
          </li>
        ))}
      </ul>
    </>
  );
}

export default function MoneyPage() {
  const { data: m, error, load } = useLoad<MoneyMap>("/v1/money");
  if (error) return <Problem text={error} />;
  if (!m) return <Loading />;
  return (
    <>
      <Head title="Where is the money?">
        Both bars have the same length, because every paisa that a customer paid has to be somewhere.
      </Head>
      <Bar
        title="What customers paid"
        parts={[
          { name: "Sales", amount: m.sold, color: "#0b4a33" },
          { name: "Owed to customers", amount: m.owed_to_customers, color: "#bf2a17" },
          { name: "Unexplained", amount: m.unexplained, color: "#e0a13a" },
        ]}
      />
      <Bar
        title="Where it is now"
        parts={[
          { name: "In the bank", amount: m.in_bank, color: "#0b4a33" },
          { name: "On its way", amount: m.on_its_way, color: "#3f8a62" },
          { name: "Held by the gateway", amount: m.at_gateway, color: "#8dc39a" },
          { name: "Refunded", amount: m.refunded, color: "#7a8f9e" },
          { name: "Gateway fees", amount: m.fees, color: "#5c4a72" },
          { name: "GST to claim back", amount: m.tax_to_claim, color: "#a99abb" },
          { name: "Adjustments", amount: m.adjustments, color: "#b9b9a8" },
        ]}
      />
      <div className="tiles">
        <Link href="/decisions/" className={m.incidents_open ? "bad" : ""}>
          <b>{m.incidents_open}</b> things to look at
        </Link>
        <Link href="/decisions/">
          <b>{m.proposals_waiting}</b> decisions waiting for you
        </Link>
        <Link href="/orders/?status=unclear">
          <b>{money(m.uncertain)}</b> nobody knows yet
        </Link>
        <Link href="#late" className={m.late_amount ? "bad" : ""}>
          <b>{money(m.late_amount)}</b> should have been paid out
        </Link>
      </div>
      <h2 id="late">Late payouts</h2>
      {m.late.length === 0 ? (
        <p className="empty">The gateway has paid out everything that was due.</p>
      ) : (
        <div className="scroll">
          <table>
            <thead>
              <tr>
                <th>Payment at the gateway</th>
                <th>Was due</th>
                <th className="r">Days late</th>
                <th className="r">Amount</th>
              </tr>
            </thead>
            <tbody>
              {m.late.map((row) => (
                <tr key={row.payment_id}>
                  <td className="num id">{row.gateway_payment_id}</td>
                  <td>{when(row.due_at)}</td>
                  <td className="r num">{row.days_late}</td>
                  <td className="r">
                    <Money amount={row.amount} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <p>
        <button onClick={load}>Look again</button>
      </p>
    </>
  );
}
