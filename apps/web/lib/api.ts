"use client";

import { useCallback, useEffect, useState } from "react";

const BASE = (process.env.NEXT_PUBLIC_API_URL ?? "").replace(/\/$/, "");
const PLACE = "invarpay-session";

export class ApiError extends Error {
  constructor(
    message: string,
    public status: number,
  ) {
    super(message);
  }
}

/** The login lives as long as the tab. */
export const session = {
  get: () => (typeof window === "undefined" ? null : sessionStorage.getItem(PLACE)),
  set: (token: string) => sessionStorage.setItem(PLACE, token),
  end: () => sessionStorage.removeItem(PLACE),
};

export async function api<T>(
  method: "GET" | "POST" | "PUT" | "DELETE",
  path: string,
  body?: unknown,
  key?: string,
): Promise<T> {
  const headers: Record<string, string> = {};
  const token = session.get();
  if (token) headers.Authorization = `Bearer ${token}`;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (key) headers["Idempotency-Key"] = key;
  let answer: Response;
  try {
    answer = await fetch(BASE + path, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new ApiError(`The InvarPay server does not answer${BASE ? ` at ${BASE}` : ""}.`, 0);
  }
  const data = await answer.json().catch(() => null);
  if (!answer.ok) {
    if (answer.status === 401 && token) {
      session.end();
      window.location.assign("/");
    }
    throw new ApiError(data?.error ?? `The server answered ${answer.status}.`, answer.status);
  }
  return data as T;
}

/** Load something. If that fails, say so: this console never shows numbers it did not get. */
export function useLoad<T>(path: string | null) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(async () => {
    if (!path) return;
    try {
      setData(await api<T>("GET", path));
      setError(null);
    } catch (problem) {
      setError((problem as Error).message);
    }
  }, [path]);
  useEffect(() => {
    void load();
  }, [load]);
  return { data, error, load };
}

/** Do something once at a time, and keep what went wrong. */
export function useAction() {
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const run = useCallback(async (name: string, work: () => Promise<string | void>) => {
    setBusy(name);
    setError(null);
    setDone(null);
    try {
      setDone((await work()) ?? null);
    } catch (problem) {
      setError((problem as Error).message);
    } finally {
      setBusy(null);
    }
  }, []);
  return { busy, error, done, run };
}

export const newKey = () => crypto.randomUUID();

const SIGNS: Record<string, string> = { INR: "₹", USD: "$", EUR: "€", GBP: "£" };
const DIGITS: Record<string, number> = { JPY: 0, KRW: 0, VND: 0, BHD: 3, KWD: 3, OMR: 3 };

export function money(amount: number, currency = "INR"): string {
  const digits = DIGITS[currency] ?? 2;
  const text = (Math.abs(amount) / 10 ** digits).toLocaleString("en-IN", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
  return `${amount < 0 ? "-" : ""}${SIGNS[currency] ?? `${currency} `}${text}`;
}

/** "1,499.50" becomes 149950. Works on the text, so that no paisa gets lost on the way. */
export function paise(text: string): number | null {
  const match = /^₹?\s*(\d+)(?:\.(\d{1,2}))?$/.exec(text.replaceAll(",", "").trim());
  return match ? Number(match[1]) * 100 + Number((match[2] ?? "").padEnd(2, "0")) : null;
}

export const when = (time: string | null) =>
  time
    ? new Date(time).toLocaleString("en-IN", {
        day: "numeric",
        month: "short",
        hour: "2-digit",
        minute: "2-digit",
        hour12: false,
      })
    : "";
