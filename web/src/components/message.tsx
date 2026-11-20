"use client";

import { Check, ChevronDown, Copy, RotateCcw, TriangleAlert } from "lucide-react";
import { memo, useState } from "react";
import type { Citation, Message as Msg, SourcePreview } from "@/lib/api";
import { cn, useSmoothText } from "@/lib/util";
import { KindIcon, whereLabel } from "./citation-card";
import { Markdown } from "./markdown";
import { Orb } from "./orb";

type Props = {
  message: Msg;
  onOpenCitation: (c: Citation) => void;
  onOpenSource: (s: SourcePreview) => void;
  onRetry?: () => void;
};

export const MessageView = memo(function MessageView({ message, onOpenCitation, onOpenSource, onRetry }: Props) {
  if (message.role === "user") {
    return (
      <div className="flex justify-end fade-in">
        <div className="max-w-[85%] whitespace-pre-wrap rounded-2xl rounded-br-md bg-elev px-4 py-2.5 text-[15px] leading-relaxed">
          {message.content}
        </div>
      </div>
    );
  }
  return <AssistantMessage message={message} onOpenCitation={onOpenCitation} onOpenSource={onOpenSource} onRetry={onRetry} />;
});

function AssistantMessage({ message, onOpenCitation, onOpenSource, onRetry }: Props) {
  const streaming = !!message.pending;
  const text = useSmoothText(message.content, streaming);
  const waiting = streaming && !message.content;

  return (
    <div className="flex gap-3 fade-in">
      <Orb size={26} busy={streaming} className="mt-0.5" />
      <div className="min-w-0 flex-1 space-y-3">
        {(waiting || (streaming && message.sources?.length)) && (
          <Activity stage={message.stage} sources={message.sources} onOpenSource={onOpenSource} collapsed={!waiting} />
        )}

        {text && (
          <div className={cn(streaming && "streaming")}>
            <Markdown text={text} citations={message.citations} onOpenCitation={onOpenCitation} />
          </div>
        )}

        {message.error && (
          <div className="flex items-start gap-2 rounded-xl border border-danger/30 bg-danger/5 px-3 py-2.5 text-sm text-danger">
            <TriangleAlert className="mt-0.5 size-4 shrink-0" />
            <span className="flex-1">{message.error}</span>
            {onRetry && (
              <button onClick={onRetry} className="inline-flex items-center gap-1 font-medium hover:underline">
                <RotateCcw className="size-3.5" /> Retry
              </button>
            )}
          </div>
        )}

        {!streaming && message.citations.length > 0 && <Sources citations={message.citations} onOpen={onOpenCitation} />}
        {!streaming && message.content && <Footer message={message} />}
      </div>
    </div>
  );
}

function Activity({
  stage,
  sources,
  onOpenSource,
  collapsed,
}: {
  stage?: Msg["stage"];
  sources?: SourcePreview[];
  onOpenSource: (s: SourcePreview) => void;
  collapsed: boolean;
}) {
  const [open, setOpen] = useState(false);
  const n = sources?.length ?? 0;
  const label =
    stage === "searching" || sources === undefined
      ? "Searching your knowledge"
      : n === 0
        ? "Nothing relevant found, answering from general knowledge"
        : `Reading ${n} source${n === 1 ? "" : "s"}`;
  return (
    <div className="text-sm">
      <button
        onClick={() => setOpen((o) => !o)}
        disabled={!n}
        className="inline-flex items-center gap-1.5 text-muted disabled:cursor-default"
      >
        <span className={cn(!collapsed && "shimmer")}>{label}…</span>
        {n > 0 && <ChevronDown className={cn("size-3.5 transition", open && "rotate-180")} />}
      </button>
      {n > 0 && (open || !collapsed) && (
        <div className="mt-2 flex flex-wrap gap-1.5">
          {sources!.map((s) => (
            <button
              key={s.chunk_id}
              onClick={() => onOpenSource(s)}
              className="inline-flex max-w-64 items-center gap-1.5 rounded-lg border border-line bg-panel px-2 py-1 text-[12px] text-muted transition hover:border-accent/50 hover:text-ink"
              title={s.snippet}
            >
              <KindIcon kind={s.source_kind} />
              <span className="truncate">{s.title}</span>
              {s.pages.length > 0 && <span className="shrink-0 text-faint">p.{s.pages[0]}</span>}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

/** One chip per document+page; its citation numbers are listed compactly ("1–4, 7"). */
function Sources({ citations, onOpen }: { citations: Citation[]; onOpen: (c: Citation) => void }) {
  const groups: { key: string; first: Citation; numbers: number[] }[] = [];
  for (const c of citations) {
    const key = `${c.source_id}|${whereLabel(c)}`;
    const g = groups.find((x) => x.key === key);
    if (g) g.numbers.push(c.n);
    else groups.push({ key, first: c, numbers: [c.n] });
  }
  return (
    <div className="flex flex-wrap gap-1.5">
      {groups.map(({ key, first: c, numbers }) => (
        <button
          key={key}
          onClick={() => onOpen(c)}
          className="group inline-flex max-w-80 items-center gap-1.5 rounded-lg border border-line bg-panel py-1 pl-1 pr-2 text-[12px] text-muted transition hover:border-accent/50 hover:text-ink"
        >
          <span className="flex h-4.5 min-w-4.5 items-center justify-center rounded-md bg-accent-soft px-1 text-[11px] font-semibold text-accent">
            {compactRanges(numbers)}
          </span>
          <KindIcon kind={c.source_kind} />
          <span className="truncate">{c.title}</span>
          <span className="shrink-0 text-faint">· {whereLabel(c)}</span>
          {c.ocr && <span className="shrink-0 rounded bg-warn/15 px-1 text-[10px] font-medium text-warn">OCR</span>}
        </button>
      ))}
    </div>
  );
}

function compactRanges(ns: number[]): string {
  const sorted = [...new Set(ns)].sort((a, b) => a - b);
  const parts: string[] = [];
  for (let i = 0; i < sorted.length; i++) {
    let j = i;
    while (j + 1 < sorted.length && sorted[j + 1] === sorted[j] + 1) j++;
    parts.push(j > i + 1 ? `${sorted[i]}–${sorted[j]}` : j === i + 1 ? `${sorted[i]}, ${sorted[j]}` : `${sorted[i]}`);
    i = j;
  }
  return parts.join(", ");
}

function Footer({ message }: { message: Msg }) {
  const [copied, setCopied] = useState(false);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(message.content.replace(/\s?\[\d+\]/g, ""));
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {}
  };
  const u = message.usage;
  return (
    <div className="flex items-center gap-3 text-[12px] text-faint">
      <button onClick={copy} className="inline-flex items-center gap-1 hover:text-ink" aria-label="Copy answer">
        {copied ? <Check className="size-3.5" /> : <Copy className="size-3.5" />}
        {copied ? "Copied" : "Copy"}
      </button>
      {u && (
        <span title={`${u.input_tokens.toLocaleString()} in · ${u.output_tokens.toLocaleString()} out · ${u.cache_read_tokens.toLocaleString()} cached`}>
          {u.model}
        </span>
      )}
    </div>
  );
}
