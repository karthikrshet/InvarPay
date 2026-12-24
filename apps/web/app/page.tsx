"use client";

import { useRouter } from "next/navigation";
import { type FormEvent, useEffect, useState } from "react";

import { Problem } from "@/components/ui";
import { api, session, useAction } from "@/lib/api";

export default function Login() {
  const router = useRouter();
  const [isNew, setNew] = useState(false);
  const { busy, error, run } = useAction();
  useEffect(() => {
    if (session.get()) router.replace("/money/");
  }, [router]);

  const enter = (path: string, body?: unknown) =>
    run(path, async () => {
      const { token } = await api<{ token: string }>("POST", path, body);
      session.set(token);
      router.replace("/money/");
    });

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const { name, email, password } = Object.fromEntries(new FormData(event.currentTarget));
    void enter(
      isNew ? "/v1/auth/signup" : "/v1/auth/login",
      isNew ? { name, email, password } : { email, password },
    );
  }

  return (
    <div className="login">
      <div>
        <h1>Where is the money?</h1>
        <p>
          InvarPay finds out what happened to a payment, keeps books that agree with the gateway to
          the paisa, and proves what it says.
        </p>
      </div>
      <section>
        <p>
          <button className="main" disabled={busy !== null} onClick={() => enter("/v1/auth/demo")}>
            Open the demo shop
          </button>
        </p>
        <h2>{isNew ? "Set up this server" : "Log in"}</h2>
        <form className="stack" onSubmit={submit}>
          {isNew ? (
            <label>
              Name of the shop
              <input name="name" required maxLength={120} autoComplete="organization" />
            </label>
          ) : null}
          <label>
            Email address
            <input name="email" type="email" required autoComplete="username" />
          </label>
          <label>
            Password
            <input
              name="password"
              type="password"
              required
              minLength={isNew ? 10 : undefined}
              autoComplete={isNew ? "new-password" : "current-password"}
            />
          </label>
          <Problem text={error} />
          <button className="main" disabled={busy !== null}>
            {isNew ? "Set up and log in" : "Log in"}
          </button>
        </form>
        <p>
          <button onClick={() => setNew(!isNew)}>
            {isNew ? "I have an account" : "This server is new"}
          </button>
        </p>
      </section>
    </div>
  );
}
