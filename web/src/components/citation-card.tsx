import { FileText, ImageIcon, MessageSquareText, StickyNote } from "lucide-react";
import type { Citation } from "@/lib/api";
import { cn, shortDate } from "@/lib/util";

export function KindIcon({ kind, className }: { kind: string; className?: string }) {
  const Icon =
    kind === "conversation" ? MessageSquareText : kind === "image" ? ImageIcon : kind === "pdf" || kind === "docx" ? FileText : StickyNote;
  return <Icon className={cn("size-3.5 shrink-0", className)} />;
}

export function whereLabel(c: { source_kind: string; pages: string[]; at?: string | null }): string {
  if (c.source_kind === "conversation") return c.at ? `Conversation · ${shortDate(c.at)}` : "Past conversation";
  if (!c.pages.length) return c.source_kind === "markdown" ? "Note" : c.source_kind === "image" ? "Image" : c.source_kind.toUpperCase();
  return c.pages.length === 1 ? `Page ${c.pages[0]}` : `Pages ${c.pages[0]}–${c.pages[c.pages.length - 1]}`;
}

export function CitationCard({ citation, compact }: { citation: Citation; compact?: boolean }) {
  return (
    <span className="block rounded-xl border border-line bg-panel p-3 text-left shadow-xl shadow-black/10">
      <span className="flex items-center gap-2 text-[12px] text-muted">
        <span className="flex size-5 items-center justify-center rounded-md bg-accent-soft text-[11px] font-semibold text-accent">
          {citation.n}
        </span>
        <KindIcon kind={citation.source_kind} />
        <span className="truncate font-medium text-ink">{citation.title}</span>
        <span className="ml-auto shrink-0">{whereLabel(citation)}</span>
      </span>
      <span
        className={cn(
          "mt-2 block whitespace-pre-wrap border-l-2 border-accent/60 pl-2.5 text-[13px] leading-relaxed text-muted",
          compact && "line-clamp-5",
        )}
      >
        {citation.cited_text}
      </span>
      {compact && <span className="mt-2 block text-[11px] text-faint">Click to open the source</span>}
    </span>
  );
}
