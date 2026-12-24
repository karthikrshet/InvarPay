"use client";

import Link from "next/link";
import type { ReactNode } from "react";

import { money } from "@/lib/api";

export function Problem({ text }: { text: string | null }) {
  return text ? (
    <p className="problem" role="alert">
      {text}
    </p>
  ) : null;
}

export function Done({ text }: { text: string | null }) {
  return text ? (
    <p className="done" role="status">
      {text}
    </p>
  ) : null;
}

const GOOD = new Set(["paid", "captured", "processed", "fits", "done", "closed"]);
const BAD = new Set(["failed", "review", "unknown", "stopped", "open incident"]);

/** A status in words. The colour only repeats what the word says. */
export function Status({ value }: { value: string }) {
  const kind = GOOD.has(value) ? "good" : BAD.has(value) ? "bad" : "";
  return <span className={`status ${kind}`}>{value}</span>;
}

export function Money({ amount, currency }: { amount: number; currency?: string }) {
  return <span className="num">{money(amount, currency)}</span>;
}

export function OrderLink({ id, children }: { id: string; children?: ReactNode }) {
  return <Link href={`/order/?id=${id}`}>{children ?? id}</Link>;
}

export function Empty({ children }: { children: ReactNode }) {
  return <p className="empty">{children}</p>;
}

export function Loading() {
  return <p className="empty">Loading…</p>;
}

export function Head({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="head">
      <h1>{title}</h1>
      {children ? <p>{children}</p> : null}
    </div>
  );
}

export function Pager({
  page,
  size,
  total,
  go,
}: {
  page: number;
  size: number;
  total: number;
  go: (page: number) => void;
}) {
  const last = Math.max(1, Math.ceil(total / size));
  if (last === 1) return null;
  return (
    <div className="pager">
      <button disabled={page <= 1} onClick={() => go(page - 1)}>
        Newer
      </button>
      <span>
        Page {page} of {last}
      </span>
      <button disabled={page >= last} onClick={() => go(page + 1)}>
        Older
      </button>
    </div>
  );
}
