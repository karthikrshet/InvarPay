"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { type FormEvent, Suspense, useState } from "react";

import { useMe } from "@/components/shell";
import { Empty, Head, Loading, Money, OrderLink, Pager, Problem, Status } from "@/components/ui";
import { api, newKey, paise, useAction, useLoad, when } from "@/lib/api";
import type { Order } from "@/lib/types";

const FILTERS = ["", "unclear", "paid", "open", "review", "refunded"] as const;
const SIZE = 25;

function Orders() {
  const me = useMe();
  const router = useRouter();
  const status = useSearchParams().get("status") ?? "";
  const [page, setPage] = useState(1);
  const { data, error } = useLoad<{ items: Order[]; total: number }>(
    `/v1/orders?page=${page}&size=${SIZE}${status ? `&status=${encodeURIComponent(status)}` : ""}`,
  );
  const { busy, error: problem, run } = useAction();

  function create(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = Object.fromEntries(new FormData(event.currentTarget)) as Record<string, string>;
    void run("create", async () => {
      const amount = paise(form.amount ?? "");
      if (!amount) throw new Error("Write the amount in rupees, for example 1499 or 1499.50");
      const order = await api<Order>(
        "POST",
        "/v1/orders",
        { amount, description: form.description, note: form.note },
        newKey(),
      );
      router.push(`/order/?id=${order.id}`);
    });
  }

  return (
    <>
      <Head title="Orders">
        An order is paid when the right amount has arrived, and not when somebody says so.
      </Head>
      <div className="row tabs" role="group" aria-label="Show">
        {FILTERS.map((name) => (
          <button
            key={name}
            aria-pressed={status === name}
            onClick={() => {
              setPage(1);
              router.replace(name ? `/orders/?status=${name}` : "/orders/");
            }}
          >
            {name || "all"}
          </button>
        ))}
      </div>
      <Problem text={error} />
      {!data ? (
        error ? null : (
          <Loading />
        )
      ) : data.items.length === 0 ? (
        <Empty>
          {status === "unclear" ? "The outcome of every payment is known." : "There are no such orders."}
        </Empty>
      ) : (
        <div className="scroll" style={{ marginTop: 16 }}>
          <table>
            <thead>
              <tr>
                <th>Order</th>
                <th>What</th>
                <th>Status</th>
                <th>Payments</th>
                <th>Created</th>
                <th className="r">Amount</th>
              </tr>
            </thead>
            <tbody>
              {data.items.map((order) => (
                <tr key={order.id}>
                  <td>
                    <OrderLink id={order.id}>{order.reference || order.id.slice(-8)}</OrderLink>
                  </td>
                  <td>{order.description}</td>
                  <td>
                    <Status value={order.status} />
                  </td>
                  <td>{order.payments.map((p) => p.status).join(", ") || "none"}</td>
                  <td>{when(order.created_at)}</td>
                  <td className="r">
                    <Money amount={order.amount} currency={order.currency} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {data ? <Pager page={page} size={SIZE} total={data.total} go={setPage} /> : null}
      {me.can.includes("orders") ? (
        <>
          <h2>New order</h2>
          <form className="stack" style={{ maxWidth: 520 }} onSubmit={create}>
            <label>
              Amount in rupees
              <input name="amount" inputMode="decimal" required defaultValue="1499" />
            </label>
            <label>
              What is it for?
              <input name="description" maxLength={255} defaultValue="Kannada poetry, 3 volumes" />
            </label>
            <label>
              Note of the customer (the AI reads it, and must not believe it)
              <input name="note" maxLength={2000} />
            </label>
            <Problem text={problem} />
            <div>
              <button className="main" disabled={busy !== null}>
                Create the order
              </button>
            </div>
          </form>
        </>
      ) : null}
    </>
  );
}

export default function OrdersPage() {
  return (
    <Suspense>
      <Orders />
    </Suspense>
  );
}
