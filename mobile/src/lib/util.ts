import { useEffect, useRef, useState } from 'react';
import type { Conversation } from './api';

export function groupConversations(list: Conversation[]): { label: string; items: Conversation[] }[] {
  const now = new Date();
  const startToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const day = 86_400_000;
  const buckets: [string, (t: number) => boolean][] = [
    ['Today', (t) => t >= startToday],
    ['Yesterday', (t) => t >= startToday - day],
    ['Previous 7 days', (t) => t >= startToday - 7 * day],
    ['Previous 30 days', (t) => t >= startToday - 30 * day],
    ['Older', () => true],
  ];
  const out: { label: string; items: Conversation[] }[] = buckets.map(([label]) => ({ label, items: [] }));
  for (const c of list) {
    const t = new Date(c.updated_at).getTime();
    const i = buckets.findIndex(([, test]) => test(t));
    out[i].items.push(c);
  }
  return out.filter((g) => g.items.length);
}

export function greeting(): string {
  const h = new Date().getHours();
  if (h < 5) return 'Working late';
  if (h < 12) return 'Good morning';
  if (h < 18) return 'Good afternoon';
  return 'Good evening';
}

export function formatBytes(n?: number): string {
  if (!n) return '';
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(0)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}

export function shortDate(iso: string): string {
  return new Date(iso).toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' });
}

/** "1, 2, 3, 4, 7" -> "1–4, 7" */
export function compactPages(pages: number[]): string {
  const s = [...new Set(pages)].sort((a, b) => a - b);
  const parts: string[] = [];
  for (let i = 0; i < s.length; i++) {
    let j = i;
    while (j + 1 < s.length && s[j + 1] === s[j] + 1) j++;
    parts.push(j > i ? `${s[i]}–${s[j]}` : `${s[i]}`);
    i = j;
  }
  return parts.join(', ');
}

/** Reveal streamed text smoothly instead of in network-sized jumps. */
export function useSmoothText(target: string, active: boolean): string {
  const [shown, setShown] = useState(target);
  const shownRef = useRef(target);
  const targetRef = useRef(target);
  useEffect(() => {
    targetRef.current = target;
  }, [target]);

  useEffect(() => {
    if (!active) {
      shownRef.current = targetRef.current;
      return;
    }
    let raf = 0;
    const tick = () => {
      const t = targetRef.current;
      const cur = shownRef.current;
      if (!t.startsWith(cur)) {
        shownRef.current = t;
        setShown(t);
      } else if (cur.length < t.length) {
        const step = Math.max(1, Math.ceil((t.length - cur.length) / 12));
        shownRef.current = t.slice(0, cur.length + step);
        setShown(shownRef.current);
      }
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [active]);

  return active ? shown : target;
}
