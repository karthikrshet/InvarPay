"use client";

import { useRouter } from "next/navigation";

import { Empty, Head, Loading, Money, OrderLink, Problem, Status } from "@/components/ui";
import { money, useLoad } from "@/lib/api";

type Group = {
  score: number;
  level: string;
  reasons: { points: number; text: string }[];
  amount: number;
  orders: { id: string; amount: number; status: string; score: number }[];
  shared: { kind: string; id: string; hint: string; orders: string[] }[];
};

/** What is shared stands in the middle, the orders around it. */
function Picture({ group }: { group: Group }) {
  const router = useRouter();
  const size = 380;
  const middle = size / 2;
  const at = (index: number, count: number, radius: number) => {
    const angle = (index / count) * 2 * Math.PI - Math.PI / 2;
    return [middle + radius * Math.cos(angle), middle + radius * Math.sin(angle)] as const;
  };
  const shared = group.shared.map((s, i) => ({
    ...s,
    at: at(i, group.shared.length, group.shared.length > 1 ? 52 : 0),
  }));
  return (
    <svg
      viewBox={`0 0 ${size} ${size}`}
      role="img"
      aria-label={`${group.orders.length} orders that share ${group.shared.map((s) => s.kind).join(", ")}`}
      style={{ width: "100%", maxWidth: size }}
    >
      {shared.map((s) =>
        s.orders.map((id) => {
          const index = group.orders.findIndex((order) => order.id === id);
          const [x, y] = at(index, group.orders.length, 152);
          return (
            <line key={s.id + id} x1={s.at[0]} y1={s.at[1]} x2={x} y2={y} stroke="#7fb08a" strokeWidth={1.4} />
          );
        }),
      )}
      {group.orders.map((order, i) => {
        const [x, y] = at(i, group.orders.length, 152);
        return (
          <circle
            key={order.id}
            cx={x}
            cy={y}
            r={13}
            fill={order.status === "paid" ? "#0b4a33" : "#fbfdf9"}
            stroke={order.score >= 30 ? "#bf2a17" : "#0b4a33"}
            strokeWidth={2.5}
            style={{ cursor: "pointer" }}
            onClick={() => router.push(`/order/?id=${order.id}`)}
          >
            <title>{`${money(order.amount)}, ${order.status}`}</title>
          </circle>
        );
      })}
      {shared.map((s) => (
        <g key={s.id}>
          <rect x={s.at[0] - 36} y={s.at[1] - 13} width={72} height={26} rx={4} fill="#bf2a17" />
          <text x={s.at[0]} y={s.at[1] + 5} textAnchor="middle" fill="#fff" fontSize={14}>
            {s.kind}
          </text>
        </g>
      ))}
    </svg>
  );
}

export default function Connected() {
  const { data, error } = useLoad<{ groups: Group[]; orders: number }>("/v1/risk");
  return (
    <>
      <Head title="Connected orders">
        One order looks harmless. Seven orders with seven emails and one phone do not. A score only adds
        up reasons that you can read, and it blocks nobody.
      </Head>
      <Problem text={error} />
      {!data ? (
        error ? null : (
          <Loading />
        )
      ) : data.groups.length === 0 ? (
        <Empty>None of the {data.orders} orders share an email, phone, device, card or address.</Empty>
      ) : (
        data.groups.map((group) => (
          <section className="cols" key={group.orders[0]?.id} style={{ marginBottom: 40 }}>
            <div>
              <h2>
                {group.orders.length} orders, {money(group.amount)}
              </h2>
              <p>
                Score <b className="num">{group.score}</b> of 100
              </p>
              <div className="sheet">
                {group.reasons.map((reason) => (
                  <p key={reason.text}>
                    <span className="num">+{reason.points}</span> {reason.text}
                  </p>
                ))}
                {group.shared.map((s) => (
                  <p key={s.id}>
                    {s.orders.length} orders share the {s.kind} <span className="num">{s.hint}</span>
                  </p>
                ))}
              </div>
              <details style={{ marginTop: 12 }}>
                <summary>The orders</summary>
                <table>
                  <tbody>
                    {group.orders.map((order) => (
                      <tr key={order.id}>
                        <td className="num">
                          <OrderLink id={order.id}>{order.id.slice(-8)}</OrderLink>
                        </td>
                        <td>
                          <Status value={order.status} />
                        </td>
                        <td className="r">
                          <Money amount={order.amount} />
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </details>
            </div>
            <Picture group={group} />
          </section>
        ))
      )}
    </>
  );
}
