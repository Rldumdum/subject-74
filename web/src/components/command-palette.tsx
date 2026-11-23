"use client";

import { Loader2, Search } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import type { Api, SearchHit } from "@/lib/api";
import { cn } from "@/lib/util";
import { KindIcon } from "./citation-card";

type Props = { api: Api; onClose: () => void; onPick: (hit: SearchHit) => void; onAsk: (q: string) => void };

/** Ctrl/Cmd+K: search the knowledge base directly (no LLM call), or ask Subject 74. */
export function CommandPalette({ api, onClose, onPick, onAsk }: Props) {
  const [q, setQ] = useState("");
  const [result, setResult] = useState<{ q: string; hits: SearchHit[] } | null>(null);
  const [active, setActive] = useState(0);
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => inputRef.current?.focus(), []);

  useEffect(() => {
    const query = q.trim();
    if (query.length < 2) return;
    let cancelled = false;
    const t = setTimeout(() => {
      api
        .search(query, 10)
        .then((hits) => !cancelled && (setResult({ q: query, hits }), setActive(0)))
        .catch(() => !cancelled && setResult({ q: query, hits: [] }));
    }, 220);
    return () => {
      cancelled = true;
      clearTimeout(t);
    };
  }, [api, q]);

  const query = q.trim();
  const hits = query.length >= 2 && result ? result.hits : [];
  const loading = query.length >= 2 && result?.q !== query;
  const rows = query ? hits.length + 1 : 0; // last row = "Ask Subject 74"

  const choose = (i: number) => {
    if (i < hits.length) onPick(hits[i]);
    else if (query) onAsk(query);
  };

  return (
    <div className="fixed inset-0 z-50 flex items-start justify-center bg-black/40 px-4 pt-[12vh] backdrop-blur-[2px]" onMouseDown={onClose}>
      <div
        className="w-full max-w-xl overflow-hidden rounded-2xl border border-line bg-panel shadow-2xl fade-in"
        onMouseDown={(e) => e.stopPropagation()}
      >
        <div className="flex items-center gap-2.5 border-b border-line px-4">
          {loading ? <Loader2 className="size-4 animate-spin text-muted" /> : <Search className="size-4 text-muted" />}
          <input
            ref={inputRef}
            value={q}
            onChange={(e) => setQ(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Escape") onClose();
              if (e.key === "ArrowDown") {
                e.preventDefault();
                setActive((a) => Math.min(a + 1, rows - 1));
              }
              if (e.key === "ArrowUp") {
                e.preventDefault();
                setActive((a) => Math.max(a - 1, 0));
              }
              if (e.key === "Enter") choose(active);
            }}
            placeholder="Search documents, notes and past conversations…"
            className="h-12 flex-1 bg-transparent text-[15px] outline-none placeholder:text-faint"
          />
          <kbd className="rounded border border-line px-1.5 text-[10px] text-faint">Esc</kbd>
        </div>
        <div className="max-h-[55vh] overflow-y-auto p-1.5">
          {!query && <p className="px-3 py-6 text-center text-[13px] text-faint">Type to search everything Subject 74 knows.</p>}
          {hits.map((h, i) => (
            <button
              key={h.chunk_id}
              onMouseEnter={() => setActive(i)}
              onClick={() => choose(i)}
              className={cn("block w-full rounded-xl px-3 py-2.5 text-left", i === active && "bg-elev")}
            >
              <div className="flex items-center gap-2 text-[13px]">
                <KindIcon kind={h.kind} className="text-muted" />
                <span className="truncate font-medium">{h.title}</span>
                {h.pages.length > 0 && <span className="shrink-0 text-[12px] text-faint">p. {h.pages.join(", ")}</span>}
              </div>
              <div className="mt-1 line-clamp-2 pl-5.5 text-[12px] leading-relaxed text-muted">{h.snippet}</div>
            </button>
          ))}
          {query.length >= 2 && !loading && hits.length === 0 && (
            <p className="px-3 py-3 text-[13px] text-faint">No matching passages.</p>
          )}
          {query && (
            <button
              onMouseEnter={() => setActive(hits.length)}
              onClick={() => choose(hits.length)}
              className={cn("flex w-full items-center gap-2 rounded-xl px-3 py-2.5 text-left text-[13px]", active === hits.length && "bg-elev")}
            >
              <span className="orb inline-block size-3.5" />
              Ask Subject 74: <span className="truncate font-medium">“{query}”</span>
            </button>
          )}
        </div>
      </div>
    </div>
  );
}
