import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import type { Conversation } from "./api";

export function cn(...parts: (string | false | null | undefined)[]) {
  return parts.filter(Boolean).join(" ");
}

// ---- API key in localStorage, read without a hydration mismatch -------------------------

const KEY = "subject74.apiKey";
const listeners = new Set<() => void>();

function readKey(): string | null {
  try {
    return localStorage.getItem(KEY);
  } catch {
    return null;
  }
}

export function setApiKey(value: string | null) {
  try {
    if (value) localStorage.setItem(KEY, value);
    else localStorage.removeItem(KEY);
  } catch {}
  listeners.forEach((l) => l());
}

export function useApiKey(): string | null | undefined {
  return useSyncExternalStore(
    (cb) => {
      listeners.add(cb);
      return () => listeners.delete(cb);
    },
    readKey,
    () => undefined, // server render: unknown yet
  );
}

// ---- Smoothly reveal streamed text instead of jumping chunk by chunk --------------------

export function useSmoothText(target: string, active: boolean): string {
  const [shown, setShown] = useState(active ? "" : target);
  const shownRef = useRef(shown);

  useEffect(() => {
    if (!active) {
      shownRef.current = target;
      const id = requestAnimationFrame(() => setShown(target));
      return () => cancelAnimationFrame(id);
    }
    let raf = 0;
    const tick = () => {
      const cur = shownRef.current;
      if (cur.length < target.length) {
        const backlog = target.length - cur.length;
        const step = Math.max(1, Math.ceil(backlog / 12)); // catch up faster when far behind
        shownRef.current = target.slice(0, cur.length + step);
        setShown(shownRef.current);
        raf = requestAnimationFrame(tick);
      }
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [target, active]);

  return active ? shown : target;
}

// ---- Dates --------------------------------------------------------------------------------

export function groupConversations(items: Conversation[]): [string, Conversation[]][] {
  const now = new Date();
  const startOfDay = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const day = 86_400_000;
  const groups: Record<string, Conversation[]> = {};
  const order = ["Today", "Yesterday", "Previous 7 days", "Previous 30 days", "Older"];
  for (const c of items) {
    const t = new Date(c.updated_at).getTime();
    const label =
      t >= startOfDay
        ? "Today"
        : t >= startOfDay - day
          ? "Yesterday"
          : t >= startOfDay - 7 * day
            ? "Previous 7 days"
            : t >= startOfDay - 30 * day
              ? "Previous 30 days"
              : "Older";
    (groups[label] ??= []).push(c);
  }
  return order.filter((l) => groups[l]).map((l) => [l, groups[l]]);
}

export function greeting(): string {
  const h = new Date().getHours();
  return h < 5 ? "Working late" : h < 12 ? "Good morning" : h < 18 ? "Good afternoon" : "Good evening";
}

export function formatBytes(n?: number): string {
  if (!n) return "";
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(0)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}

export function shortDate(iso?: string | null): string {
  if (!iso) return "";
  return new Date(iso).toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
}
