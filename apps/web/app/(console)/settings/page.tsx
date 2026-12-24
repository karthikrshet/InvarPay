"use client";

import { type FormEvent, useState } from "react";

import { useMe } from "@/components/shell";
import { Done, Empty, Head, Loading, Problem } from "@/components/ui";
import { api, useAction, useLoad, when } from "@/lib/api";

type Key = {
  id: string;
  name: string;
  scopes: string[];
  created_at: string;
  last_used_at: string | null;
  revoked_at: string | null;
};

export default function Settings() {
  const me = useMe();
  const owner = me.can.includes("admin");
  const { data, error, load } = useLoad<{ items: Key[]; scopes: Record<string, string> }>(
    owner ? "/v1/keys" : null,
  );
  const [created, setCreated] = useState<string | null>(null);
  const { busy, error: problem, done, run } = useAction();

  function create(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const element = event.currentTarget;
    const form = new FormData(element);
    void run("key", async () => {
      const answer = await api<{ key: string }>("POST", "/v1/keys", {
        name: form.get("name"),
        scopes: form.getAll("scope"),
      });
      setCreated(answer.key);
      element.reset();
      await load();
    });
  }

  function connect(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = Object.fromEntries(new FormData(event.currentTarget));
    void run("razorpay", async () => {
      await api("PUT", "/v1/gateway/razorpay", form);
      return "Connected. Now enter the webhook address below in the dashboard of Razorpay. Reload this page to see it.";
    });
  }

  return (
    <>
      <Head title="Settings" />
      <dl className="facts">
        <dt>You are</dt>
        <dd>
          {me.actor} ({me.role})
        </dd>
        <dt>Gateway</dt>
        <dd>{me.gateway.provider === "sandbox" ? "The built-in sandbox" : `Razorpay, ${me.gateway.key_id}`}</dd>
        <dt>Webhook address</dt>
        <dd className="num">{me.gateway.webhook_path}</dd>
        <dt>Investigator</dt>
        <dd>{me.ai ?? "The built-in rules. Set AI_PROVIDER on the server to use a model."}</dd>
      </dl>
      <Problem text={problem ?? error} />
      <Done text={done} />
      {!owner ? (
        <Empty>Only the owner can change keys and the gateway.</Empty>
      ) : (
        <>
          <h2>API keys</h2>
          {created ? (
            <p className="done">
              Copy it now, it is shown only once: <b className="num">{created}</b>
            </p>
          ) : null}
          {!data ? (
            <Loading />
          ) : (
            <>
              <div className="scroll">
                <table>
                  <thead>
                    <tr>
                      <th>Name</th>
                      <th>May</th>
                      <th>Last used</th>
                      <th />
                    </tr>
                  </thead>
                  <tbody>
                    {data.items.map((key) => (
                      <tr key={key.id}>
                        <td>{key.name}</td>
                        <td>{key.scopes.join(", ")}</td>
                        <td>{when(key.last_used_at) || "never"}</td>
                        <td className="r">
                          {key.revoked_at ? (
                            "revoked"
                          ) : (
                            <button
                              disabled={busy !== null}
                              onClick={() =>
                                run(key.id, async () => {
                                  await api("DELETE", `/v1/keys/${key.id}`);
                                  await load();
                                  return `“${key.name}” does not work any more.`;
                                })
                              }
                            >
                              Revoke
                            </button>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <h2>New key</h2>
              <form className="stack" style={{ maxWidth: 640 }} onSubmit={create}>
                <label>
                  Name
                  <input name="name" required maxLength={80} placeholder="Claude" />
                </label>
                <div>
                  {Object.entries(data.scopes).map(([scope, text]) => (
                    <label key={scope} style={{ display: "flex", gap: 9, padding: "3px 0" }}>
                      <input
                        type="checkbox"
                        name="scope"
                        value={scope}
                        defaultChecked={scope === "read"}
                        style={{ width: "auto" }}
                      />
                      <span>
                        <b>{scope}</b>: {text}
                      </span>
                    </label>
                  ))}
                </div>
                <div>
                  <button className="main" disabled={busy !== null}>
                    Create the key
                  </button>
                </div>
              </form>
            </>
          )}
          <h2>Connect Razorpay</h2>
          <p className="empty">Test mode only. A live key is refused, so no real money can move.</p>
          <form className="stack" style={{ maxWidth: 520 }} onSubmit={connect}>
            <label>
              Key id
              <input name="key_id" required placeholder="rzp_test_…" autoComplete="off" />
            </label>
            <label>
              Key secret
              <input name="key_secret" type="password" required autoComplete="off" />
            </label>
            <label>
              Webhook secret (choose a long one)
              <input name="webhook_secret" type="password" minLength={12} required autoComplete="off" />
            </label>
            <div>
              <button disabled={busy !== null}>Connect</button>
            </div>
          </form>
        </>
      )}
    </>
  );
}
