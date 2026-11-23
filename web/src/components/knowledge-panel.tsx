"use client";

import { AlertTriangle, Loader2, NotebookPen, RotateCw, Trash2, Upload, X } from "lucide-react";
import { type ReactNode, useState } from "react";
import type { Source, Stats } from "@/lib/api";
import { cn, formatBytes, shortDate } from "@/lib/util";
import { KindIcon } from "./citation-card";

export type UploadState = { name: string; fraction: number };

type Props = {
  sources: Source[];
  stats: Stats | null;
  uploading: UploadState[];
  onUpload: (files: File[]) => void;
  onAddNote: (title: string, text: string) => Promise<void>;
  onDelete: (id: string) => void;
  onReindex: (id: string) => void;
  onOpen: (s: Source) => void;
  onClose: () => void;
  /** "What Subject 74 knows about you", shown above the documents. */
  aboutYou?: ReactNode;
};

export function KnowledgePanel(p: Props) {
  const [over, setOver] = useState(false);
  const [note, setNote] = useState<{ title: string; text: string } | null>(null);
  const [saving, setSaving] = useState(false);
  const docs = p.sources.filter((s) => s.kind !== "conversation");

  return (
    <div className="flex h-full flex-col">
      <PanelHeader title="Knowledge" onClose={p.onClose} />
      <div className="flex-1 space-y-4 overflow-y-auto p-4">
        {p.stats && (
          <div className="grid grid-cols-3 gap-2">
            <Stat label="Documents" value={p.stats.documents} />
            <Stat label="Chunks" value={p.stats.chunks} />
            <Stat label="Memories" value={p.stats.memories} />
          </div>
        )}

        {p.aboutYou}

        <label
          onDragOver={(e) => {
            e.preventDefault();
            setOver(true);
          }}
          onDragLeave={() => setOver(false)}
          onDrop={(e) => {
            e.preventDefault();
            setOver(false);
            p.onUpload([...e.dataTransfer.files]);
          }}
          className={cn(
            "flex cursor-pointer flex-col items-center gap-1.5 rounded-xl border border-dashed px-4 py-6 text-center transition",
            over ? "border-accent bg-accent-soft" : "border-line hover:border-accent/50 hover:bg-elev",
          )}
        >
          <Upload className="size-5 text-accent" />
          <span className="text-sm font-medium">Drop files or click to upload</span>
          <span className="text-[12px] text-faint">PDF, Word, Markdown, text or images · scans are read with OCR</span>
          <input
            type="file"
            multiple
            hidden
            accept=".pdf,.docx,.md,.markdown,.txt,.png,.jpg,.jpeg,.webp"
            onChange={(e) => {
              p.onUpload([...(e.target.files ?? [])]);
              e.target.value = "";
            }}
          />
        </label>

        {note ? (
          <form
            className="space-y-2 rounded-xl border border-line bg-panel p-3"
            onSubmit={async (e) => {
              e.preventDefault();
              if (!note.title.trim() || !note.text.trim()) return;
              setSaving(true);
              try {
                await p.onAddNote(note.title.trim(), note.text);
                setNote(null);
              } finally {
                setSaving(false);
              }
            }}
          >
            <input
              autoFocus
              value={note.title}
              onChange={(e) => setNote({ ...note, title: e.target.value })}
              placeholder="Title"
              className="w-full rounded-lg border border-line bg-bg px-2.5 py-1.5 text-sm outline-none focus:border-accent/50"
            />
            <textarea
              value={note.text}
              onChange={(e) => setNote({ ...note, text: e.target.value })}
              placeholder="Anything Subject 74 should know. Markdown works."
              rows={6}
              className="w-full resize-y rounded-lg border border-line bg-bg px-2.5 py-1.5 text-sm outline-none focus:border-accent/50"
            />
            <div className="flex justify-end gap-2">
              <button type="button" onClick={() => setNote(null)} className="rounded-lg px-3 py-1.5 text-sm text-muted hover:bg-elev">
                Cancel
              </button>
              <button disabled={saving} className="rounded-lg bg-accent px-3 py-1.5 text-sm font-medium text-accent-ink disabled:opacity-60">
                {saving ? "Saving…" : "Save note"}
              </button>
            </div>
          </form>
        ) : (
          <button
            onClick={() => setNote({ title: "", text: "" })}
            className="flex w-full items-center justify-center gap-2 rounded-xl border border-line py-2 text-sm text-muted transition hover:bg-elev hover:text-ink"
          >
            <NotebookPen className="size-4" /> Write a note
          </button>
        )}

        <div>
          <div className="mb-1.5 text-[11px] font-medium uppercase tracking-wider text-faint">Library</div>
          {p.uploading.map(({ name, fraction }) => (
            <div key={name} className="px-2 py-2 text-[13px] text-muted">
              <div className="flex items-center gap-2">
                <Loader2 className="size-3.5 animate-spin" />
                <span className="min-w-0 flex-1 truncate">Uploading {name}</span>
                <span className="tabular-nums text-[11px]">{Math.round(fraction * 100)}%</span>
              </div>
              <Bar fraction={fraction} />
            </div>
          ))}
          {docs.length === 0 && p.uploading.length === 0 && (
            <p className="px-2 py-4 text-center text-[13px] text-faint">Nothing here yet. Upload a document to get started.</p>
          )}
          <ul className="space-y-0.5">
            {docs.map((s) => (
              <SourceRow
                key={s.id}
                source={s}
                onDelete={() => p.onDelete(s.id)}
                onOpen={() => p.onOpen(s)}
                onReindex={() => p.onReindex(s.id)}
              />
            ))}
          </ul>
        </div>
      </div>
    </div>
  );
}

function SourceRow({
  source: s,
  onDelete,
  onOpen,
  onReindex,
}: {
  source: Source;
  onDelete: () => void;
  onOpen: () => void;
  onReindex: () => void;
}) {
  const [confirm, setConfirm] = useState(false);
  const busy = s.status === "queued" || s.status === "processing";
  const progress = s.meta.progress;
  const unread = s.meta.needs_ocr_pages?.length ?? 0;
  const ocrPages = s.meta.ocr_pages?.length ?? 0;
  // Documents ingested before OCR existed have no "images" key; offer a reindex for those with scans.
  const legacy = s.meta.images === undefined && s.kind === "pdf" && unread > 0;
  const detail = [
    s.meta.pages ? plural(s.meta.pages, "page") : null,
    s.meta.chunks ? plural(s.meta.chunks, "chunk") : null,
    ocrPages ? `${ocrPages} read with OCR` : null,
    s.meta.images ? `${s.meta.images} image${s.meta.images === 1 ? "" : "s"}` : null,
    formatBytes(s.meta.bytes),
    shortDate(s.created_at),
  ]
    .filter(Boolean)
    .join(" · ");
  return (
    <li className="group rounded-lg px-2 py-2 transition hover:bg-elev">
      <div className="flex items-center gap-2">
        <KindIcon kind={s.kind} className="text-muted" />
        <button onClick={onOpen} disabled={busy} className="min-w-0 flex-1 truncate text-left text-[13px] font-medium hover:underline disabled:no-underline">
          {s.title}
        </button>
        {busy && (
          <span className="inline-flex items-center gap-1 text-[11px] tabular-nums text-warn">
            <Loader2 className="size-3 animate-spin" />
            {s.status === "queued"
              ? "Queued"
              : progress
                ? `${STAGE[progress.stage] ?? "Indexing"} ${progress.done.toLocaleString()} / ${progress.total.toLocaleString()}`
                : "Indexing"}
          </span>
        )}
        {s.status === "failed" && <span className="text-[11px] text-danger">Failed</span>}
        {confirm ? (
          <span className="flex items-center gap-1">
            <button onClick={onDelete} className="rounded px-1.5 text-[11px] font-medium text-danger hover:bg-danger/10">
              Delete
            </button>
            <button onClick={() => setConfirm(false)} className="p-0.5 text-faint hover:text-ink" aria-label="Cancel">
              <X className="size-3.5" />
            </button>
          </span>
        ) : (
          <span className="hidden items-center group-hover:flex">
            <button onClick={onReindex} disabled={busy} className="rounded p-1 text-faint hover:text-ink disabled:opacity-40" aria-label="Reindex" title="Reindex (re-read text, OCR and images)">
              <RotateCw className="size-3.5" />
            </button>
            <button onClick={() => setConfirm(true)} className="rounded p-1 text-faint hover:text-danger" aria-label="Delete">
              <Trash2 className="size-3.5" />
            </button>
          </span>
        )}
      </div>
      {busy && progress && (
        <div className="pl-5.5">
          <Bar fraction={progress.done / Math.max(1, progress.total)} />
        </div>
      )}
      <div className="mt-0.5 pl-5.5 text-[11px] text-faint">{detail}</div>
      {s.status === "failed" && s.error && <div className="mt-1 pl-5.5 text-[11px] text-danger">{s.error}</div>}
      {s.status === "ready" && legacy && (
        <button onClick={onReindex} className="mt-1 flex items-center gap-1 pl-5.5 text-left text-[11px] text-warn hover:underline">
          <AlertTriangle className="size-3 shrink-0" /> {unread} scanned page{unread === 1 ? "" : "s"} not searchable. Reindex to
          read them with OCR
        </button>
      )}
      {s.status === "ready" && !legacy && unread > 0 && (
        <div className="mt-1 flex items-center gap-1 pl-5.5 text-[11px] text-warn">
          <AlertTriangle className="size-3" /> {unread} image-only page{unread === 1 ? "" : "s"} could not be read
        </div>
      )}
    </li>
  );
}

const plural = (n: number, word: string) => `${n.toLocaleString()} ${word}${n === 1 ? "" : "s"}`;

const STAGE: Record<string, string> = { reading: "Reading text", pages: "Pages", embedding: "Embedding" };

function Bar({ fraction }: { fraction: number }) {
  return (
    <div className="mt-1.5 h-1 overflow-hidden rounded-full bg-elev">
      <div className="h-full rounded-full bg-accent transition-[width] duration-500" style={{ width: `${Math.min(100, fraction * 100)}%` }} />
    </div>
  );
}

function Stat({ label, value }: { label: string; value: number }) {
  return (
    <div className="rounded-xl border border-line bg-panel px-3 py-2">
      <div className="text-lg font-semibold tabular-nums">{value.toLocaleString()}</div>
      <div className="text-[11px] text-faint">{label}</div>
    </div>
  );
}

export function PanelHeader({ title, onClose, children }: { title: string; onClose: () => void; children?: React.ReactNode }) {
  return (
    <div className="flex h-14 shrink-0 items-center gap-2 border-b border-line px-4">
      <span className="truncate text-sm font-semibold">{title}</span>
      {children}
      <button onClick={onClose} className="ml-auto rounded-md p-1 text-muted hover:bg-elev hover:text-ink" aria-label="Close panel">
        <X className="size-4" />
      </button>
    </div>
  );
}
