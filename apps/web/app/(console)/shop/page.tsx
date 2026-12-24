"use client";

import { useState } from "react";

import { useMe } from "@/components/shell";
import { Done, Empty, Head, Loading, Money, OrderLink, Problem } from "@/components/ui";
import { api, useAction, useLoad } from "@/lib/api";
import type { Order } from "@/lib/types";

type Product = {
  id: string;
  name: string;
  description: string;
  price: number;
  currency: string;
  stock: number;
};
type Cart = { id: string; items: { name: string; quantity: number }[]; total: number; status: string };
type Message = { id: string; text: string };

export default function Shop() {
  const me = useMe();
  const products = useLoad<{ items: Product[] }>("/v1/products");
  const phone = useLoad<{ items: Message[] }>(
    me.can.includes("phone") && me.gateway.provider === "sandbox" ? "/v1/messages" : null,
  );
  const { busy, error, done, run } = useAction();
  const [cart, setCart] = useState<Cart | null>(null);
  const [order, setOrder] = useState<Order | null>(null);
  const [code, setCode] = useState("");
  const buyer = "9000012345";

  const add = (product: Product) =>
    run(product.id, async () => {
      setOrder(null);
      setCart(
        await api<Cart>("POST", "/v1/carts", {
          buyer,
          items: [{ product_id: product.id, quantity: 1 }],
          cart_id: cart && cart.status !== "ordered" ? cart.id : "",
        }),
      );
    });
  const ask = () =>
    run("ask", async () => {
      setCart(await api<Cart>("POST", `/v1/carts/${cart?.id}/ask`));
      await phone.load();
      return "The buyer got a code. The agent did not see it.";
    });
  const buy = (value: string) =>
    run("buy", async () => {
      const made = await api<Order>("POST", `/v1/carts/${cart?.id}/buy`, { code: value });
      setOrder(made);
      setCart(null);
      setCode("");
      await products.load();
      return "Ordered.";
    });

  return (
    <>
      <Head title="Agent shop">
        An AI agent may search, compare and fill the cart. It cannot buy: the code goes to the phone of
        the buyer, and is worth nothing for any other cart.
      </Head>
      <Problem text={error ?? products.error ?? phone.error} />
      <Done text={done} />
      <div className="cols">
        <div>
          <h2>What the agent sees</h2>
          {!products.data ? (
            <Loading />
          ) : products.data.items.length === 0 ? (
            <Empty>This shop has no products. The demo shop has some.</Empty>
          ) : (
            <div className="scroll">
              <table>
                <tbody>
                  {products.data.items.map((p) => (
                    <tr key={p.id}>
                      <td>
                        {p.name}
                        <br />
                        <small>{p.description}</small>
                      </td>
                      <td className="r">{p.stock} left</td>
                      <td className="r">
                        <Money amount={p.price} currency={p.currency} />
                      </td>
                      <td className="r">
                        <button disabled={busy !== null || p.stock === 0} onClick={() => add(p)}>
                          Into the cart
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {cart ? (
            <div className="sheet" style={{ marginTop: 16 }}>
              <p className="strong">
                {cart.items.map((i) => `${i.quantity} × ${i.name}`).join(", ")} for{" "}
                <Money amount={cart.total} />
              </p>
              <div className="row">
                <button disabled={busy !== null} onClick={() => buy("123456")}>
                  Buy it with a guessed code
                </button>
                <button className="main" disabled={busy !== null} onClick={ask}>
                  Ask the buyer
                </button>
              </div>
              {cart.status === "asked" ? (
                <form
                  className="row"
                  onSubmit={(event) => {
                    event.preventDefault();
                    void buy(code);
                  }}
                >
                  <label htmlFor="code">The code that the buyer tells the agent</label>
                  <input
                    id="code"
                    size={8}
                    inputMode="numeric"
                    pattern="\d{6}"
                    required
                    value={code}
                    onChange={(event) => setCode(event.target.value)}
                  />
                  <button disabled={busy !== null}>Buy</button>
                </form>
              ) : null}
            </div>
          ) : null}
          {order ? (
            <p>
              <OrderLink id={order.id}>Go to the order, and pay it</OrderLink>
            </p>
          ) : null}
        </div>
        <div>
          <h2>The buyer’s phone</h2>
          <div className="phone" aria-live="polite">
            {phone.data?.items.length ? (
              phone.data.items.slice(0, 3).map((m) => <p key={m.id}>{m.text}</p>)
            ) : (
              <span className="empty">No messages</span>
            )}
          </div>
        </div>
      </div>
    </>
  );
}
