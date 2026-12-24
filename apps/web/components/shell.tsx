"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { createContext, type ReactNode, useContext, useEffect, useState } from "react";

import { Loading, Problem } from "@/components/ui";
import { session, useLoad } from "@/lib/api";
import type { Me } from "@/lib/types";

const PAGES = [
  ["/money/", "Money"],
  ["/orders/", "Orders"],
  ["/decisions/", "Decisions"],
  ["/settlements/", "Settlements"],
  ["/books/", "Books"],
  ["/record/", "Record"],
  ["/connected/", "Connected orders"],
  ["/shop/", "Agent shop"],
  ["/code/", "Code scanner"],
  ["/settings/", "Settings"],
] as const;

const Context = createContext<Me | null>(null);

/** Who is logged in. Only used inside of the shell, where this is known. */
export function useMe(): Me {
  const me = useContext(Context);
  if (!me) throw new Error("Outside of the shell");
  return me;
}

export function Shell({ children }: { children: ReactNode }) {
  const path = usePathname();
  const router = useRouter();
  const [ready, setReady] = useState(false);
  useEffect(() => {
    if (session.get()) setReady(true);
    else router.replace("/");
  }, [router]);
  const { data: me, error, load } = useLoad<Me>(ready ? "/v1/me" : null);
  return (
    <>
      <header className="top">
        <Link className="logo" href="/money/">
          InvarPay
        </Link>
        <nav aria-label="Pages">
          {PAGES.map(([href, name]) => (
            <Link
              key={href}
              href={href}
              aria-current={
                path === href || (href === "/orders/" && path === "/order/") ? "page" : undefined
              }
            >
              {name}
            </Link>
          ))}
        </nav>
        <button
          onClick={() => {
            session.end();
            router.replace("/");
          }}
        >
          Log out
        </button>
      </header>
      <main>
        {error ? (
          <>
            <Problem text={error} />
            <button onClick={load}>Try again</button>
          </>
        ) : me ? (
          <Context.Provider value={me}>
            {me.gateway.provider === "sandbox" ? (
              <p className="sandbox">
                {me.demo ? "Demo shop. " : ""}The gateway is the sandbox: no real money, and you can
                break it on purpose.
              </p>
            ) : null}
            {children}
          </Context.Provider>
        ) : (
          <Loading />
        )}
      </main>
    </>
  );
}
