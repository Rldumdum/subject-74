"use client";

import { Check, Code2, Copy, Download, Eye, FileCode2, FileText, Globe, Loader2, Shapes } from "lucide-react";
import { useEffect, useState } from "react";
import type { Api, Artifact, ArtifactKind, ArtifactRef } from "@/lib/api";
import { cn } from "@/lib/util";
import { PanelHeader } from "./knowledge-panel";
import { Markdown } from "./markdown";

export function ArtifactIcon({ kind, className }: { kind: ArtifactKind; className?: string }) {
  const Icon = kind === "html" ? Globe : kind === "svg" ? Shapes : kind === "code" ? FileCode2 : FileText;
  return <Icon className={cn("size-4", kind === "pdf" ? "text-danger" : "text-accent", className)} />;
}

export function kindLabel(a: Pick<ArtifactRef, "kind" | "language">): string {
  return a.kind === "html"
    ? "Web page"
    : a.kind === "svg"
      ? "Image (SVG)"
      : a.kind === "markdown"
        ? "Document"
        : a.kind === "pdf"
          ? "PDF"
          : a.language
            ? `${a.language[0].toUpperCase()}${a.language.slice(1)} code`
            : "Code";
}

export function formatSize(bytes: number): string {
  return bytes < 1024 ? `${bytes} B` : bytes < 1024 * 1024 ? `${Math.round(bytes / 1024)} KB` : `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

/** Download through a fresh signed link (the file route answers with Content-Disposition: attachment). */
export async function downloadArtifact(api: Api, id: string) {
  const a = await api.artifact(id);
  const link = document.createElement("a");
  link.href = `${a.url}&download=true`;
  link.download = a.filename;
  link.rel = "noopener";
  document.body.appendChild(link);
  link.click();
  link.remove();
}

/** Right-hand panel: an artifact Subject 74 made. HTML and SVG run in a sandboxed iframe with an
 *  opaque origin, so model-written pages can't reach this app's storage (or your API key). */
export function ArtifactViewer({ api, artifactId, onClose, onError }: { api: Api; artifactId: string; onClose: () => void; onError: (m: string) => void }) {
  const [art, setArt] = useState<{ for: string; data: Artifact | null } | null>(null);
  const [view, setView] = useState<"preview" | "source">("preview");
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    let live = true;
    api
      .artifact(artifactId)
      .then((data) => live && setArt({ for: artifactId, data }))
      .catch((e) => {
        if (!live) return;
        setArt({ for: artifactId, data: null });
        onError((e as Error).message);
      });
    return () => {
      live = false;
    };
  }, [api, artifactId, onError]);

  const a = art?.for === artifactId ? art.data : undefined;
  const canPreview = a && (a.kind === "html" || a.kind === "svg" || a.kind === "markdown");
  const showSource = a && a.kind !== "pdf" && (view === "source" || !canPreview);

  const copy = async () => {
    if (!a?.content) return;
    try {
      await navigator.clipboard.writeText(a.content);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {}
  };

  return (
    <>
      <PanelHeader title={a?.title ?? "Artifact"} onClose={onClose}>
        {a && <span className="shrink-0 rounded-md bg-elev px-1.5 py-0.5 text-[11px] text-muted">{kindLabel(a)}</span>}
      </PanelHeader>
      {a && (
        <div className="flex shrink-0 items-center gap-1 border-b border-line px-3 py-1.5">
          {canPreview && (
            <div className="mr-auto flex rounded-lg bg-elev p-0.5 text-[12px]">
              {(["preview", "source"] as const).map((v) => (
                <button
                  key={v}
                  onClick={() => setView(v)}
                  className={cn(
                    "inline-flex items-center gap-1 rounded-md px-2 py-1 capitalize transition",
                    view === v ? "bg-panel text-ink shadow-sm" : "text-muted hover:text-ink",
                  )}
                >
                  {v === "preview" ? <Eye className="size-3.5" /> : <Code2 className="size-3.5" />} {v}
                </button>
              ))}
            </div>
          )}
          {!canPreview && <span className="mr-auto truncate text-[12px] text-faint">{a.filename} · {formatSize(a.size)}</span>}
          {a.content !== undefined && (
            <button onClick={copy} className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-[12px] text-muted hover:bg-elev hover:text-ink">
              {copied ? <Check className="size-3.5" /> : <Copy className="size-3.5" />} {copied ? "Copied" : "Copy"}
            </button>
          )}
          <button
            onClick={() => downloadArtifact(api, a.id).catch((e) => onError((e as Error).message))}
            className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-[12px] text-muted hover:bg-elev hover:text-ink"
          >
            <Download className="size-3.5" /> Download
          </button>
        </div>
      )}
      <PanelBody>
        {a === undefined ? (
          <div className="flex h-full items-center justify-center text-muted">
            <Loader2 className="size-5 animate-spin" />
          </div>
        ) : a === null ? (
          <p className="p-6 text-sm text-muted">This file isn&apos;t available.</p>
        ) : a.kind === "pdf" ? (
          <iframe src={a.url} title={a.title} className="h-full w-full border-0 bg-white" />
        ) : showSource ? (
          <pre className="h-full overflow-auto p-4 font-mono text-[12.5px] leading-relaxed whitespace-pre">{a.content}</pre>
        ) : a.kind === "markdown" ? (
          <div className="h-full overflow-y-auto px-5 py-4">
            <Markdown text={a.content ?? ""} citations={[]} onOpenCitation={() => {}} />
          </div>
        ) : (
          <iframe
            title={a.title}
            // No allow-same-origin: the page gets an opaque origin, isolated from this app.
            sandbox={a.kind === "html" ? "allow-scripts allow-forms allow-modals allow-popups" : ""}
            srcDoc={a.kind === "svg" ? svgPage(a.content ?? "") : a.content}
            className="h-full w-full border-0 bg-white"
          />
        )}
      </PanelBody>
    </>
  );
}

function PanelBody({ children }: { children: React.ReactNode }) {
  return <div className="min-h-0 flex-1">{children}</div>;
}

function svgPage(svg: string): string {
  return `<!doctype html><meta charset="utf-8"><style>html,body{margin:0;height:100%;display:flex;align-items:center;justify-content:center;background:#fff}svg{max-width:100%;max-height:100%}</style>${svg}`;
}
