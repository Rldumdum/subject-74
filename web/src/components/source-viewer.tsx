"use client";

import { ExternalLink, ImageIcon, Loader2, MessageSquareText, ScanText } from "lucide-react";
import { useEffect, useState } from "react";
import type { Api, Asset, Region } from "@/lib/api";
import { cn, shortDate } from "@/lib/util";
import { KindIcon } from "./citation-card";
import { PanelHeader } from "./knowledge-panel";
import { PdfPreview } from "./pdf-preview";

export type ViewerItem = {
  sourceId: string;
  kind: string;
  title: string;
  pages: string[];
  pageIndex?: number | null; // 0-based physical page (labels can be "iv")
  regions?: Region[];
  ocr?: boolean;
  text: string; // the cited passage or snippet
  label?: string; // e.g. "Source 2"
  conversationId?: string | null;
  at?: string | null;
};

type Props = {
  api: Api;
  item: ViewerItem;
  onClose: () => void;
  onOpenConversation: (id: string) => void;
};

/** Right-hand panel: the cited passage, plus the original opened at the cited page with it highlighted. */
export function SourceViewer({ api, item, onClose, onOpenConversation }: Props) {
  const [url, setUrl] = useState<{ for: string; url: string | null } | null>(null);
  const [assets, setAssets] = useState<{ for: string; list: Asset[] } | null>(null);
  const [jump, setJump] = useState<{ for: string; page: number } | null>(null);
  const isConversation = item.kind === "conversation";

  useEffect(() => {
    if (isConversation) return;
    let cancelled = false;
    api
      .fileUrl(item.sourceId)
      .then((u) => !cancelled && setUrl({ for: item.sourceId, url: u }))
      .catch(() => !cancelled && setUrl({ for: item.sourceId, url: null }));
    api
      .assets(item.sourceId)
      .then((list) => !cancelled && setAssets({ for: item.sourceId, list }))
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [api, item.sourceId, isConversation]);

  const fileUrl = url?.for === item.sourceId ? url.url : undefined;
  const images = assets?.for === item.sourceId ? assets.list : [];
  const labelPage = item.pages[0] && /^\d+$/.test(item.pages[0]) ? Number(item.pages[0]) : 1;
  const citedPage = item.pageIndex != null ? item.pageIndex + 1 : labelPage;
  const page = jump?.for === item.sourceId + item.text ? jump.page : citedPage;

  return (
    <div className="flex h-full flex-col">
      <PanelHeader title={item.label ?? "Source"} onClose={onClose} />
      <div className="space-y-3 border-b border-line p-4">
        <div className="flex items-start gap-2">
          <KindIcon kind={item.kind} className="mt-1 text-muted" />
          <div className="min-w-0">
            <div className="font-medium leading-snug">{item.title}</div>
            <div className="text-[12px] text-faint">
              {isConversation
                ? `Past conversation${item.at ? ` · ${shortDate(item.at)}` : ""}`
                : item.pages.length
                  ? `Page ${item.pages.join(", ")}`
                  : item.kind === "image"
                    ? "Image"
                    : item.kind.toUpperCase()}
            </div>
          </div>
        </div>
        {item.text && (
          <blockquote className="max-h-56 overflow-y-auto whitespace-pre-wrap rounded-lg border-l-2 border-accent bg-accent-soft/60 px-3 py-2 text-[13px] leading-relaxed">
            {item.text}
          </blockquote>
        )}
        {item.ocr && (
          <p className="flex items-center gap-1.5 text-[12px] text-warn">
            <ScanText className="size-3.5" /> Read from an image with OCR. Check the highlighted area for misreads.
          </p>
        )}
        <div className="flex gap-2">
          {isConversation && item.conversationId && (
            <button
              onClick={() => onOpenConversation(item.conversationId!)}
              className="inline-flex items-center gap-1.5 rounded-lg border border-line px-2.5 py-1.5 text-[13px] hover:bg-elev"
            >
              <MessageSquareText className="size-3.5" /> Open conversation
            </button>
          )}
          {fileUrl && (
            <a
              href={item.kind === "pdf" ? `${fileUrl}#page=${page}` : fileUrl}
              target="_blank"
              rel="noreferrer"
              className="inline-flex items-center gap-1.5 rounded-lg border border-line px-2.5 py-1.5 text-[13px] hover:bg-elev"
            >
              <ExternalLink className="size-3.5" /> Open original
            </a>
          )}
        </div>
        {images.length > 0 && (
          <div>
            <div className="mb-1.5 flex items-center gap-1.5 text-[11px] font-medium uppercase tracking-wider text-faint">
              <ImageIcon className="size-3" /> {images.length} captured image{images.length === 1 ? "" : "s"}
            </div>
            <div className="flex gap-2 overflow-x-auto pb-1">
              {images.map((a) => (
                <button
                  key={a.id}
                  onClick={() => a.page_index != null && setJump({ for: item.sourceId + item.text, page: a.page_index + 1 })}
                  title={a.ocr_text ? a.ocr_text.slice(0, 200) : "No text found in this image"}
                  className={cn(
                    "group relative h-20 shrink-0 overflow-hidden rounded-md border bg-white",
                    a.page_index != null && a.page_index + 1 === page ? "border-accent" : "border-line hover:border-accent/50",
                  )}
                >
                  {/* eslint-disable-next-line @next/next/no-img-element -- signed, short-lived API URLs */}
                  <img src={a.url} alt={`${a.kind === "page_scan" ? "Scanned page" : "Figure"}`} className="h-full w-auto" loading="lazy" />
                  <span className="absolute inset-x-0 bottom-0 bg-black/55 px-1 text-[10px] text-white">
                    {a.page_index != null ? `p.${a.page_index + 1}` : "img"} · {a.kind === "page_scan" ? "scan" : "figure"}
                  </span>
                </button>
              ))}
            </div>
          </div>
        )}
      </div>
      <div className="relative min-h-0 flex-1 bg-elev">
        {fileUrl && item.kind === "pdf" ? (
          <div className="absolute inset-0">
            <PdfPreview
              key={`${item.sourceId}:${page}:${item.text.length}`}
              url={fileUrl}
              initialPage={page}
              highlight={page === citedPage ? item.text : ""}
              regions={item.regions}
            />
          </div>
        ) : fileUrl && item.kind === "image" ? (
          <ImagePreview url={fileUrl} regions={item.regions ?? []} />
        ) : !isConversation && fileUrl === undefined ? (
          <div className="flex h-full items-center justify-center text-muted">
            <Loader2 className="size-5 animate-spin" />
          </div>
        ) : (
          <div className="flex h-full items-center justify-center px-8 text-center text-[13px] text-faint">
            {isConversation
              ? "This comes from Subject 74's memory of an earlier conversation."
              : fileUrl === null
                ? "The original file isn't available."
                : "Preview is available for PDFs and images. Use “Open original” for this file."}
          </div>
        )}
      </div>
    </div>
  );
}

function ImagePreview({ url, regions }: { url: string; regions: Region[] }) {
  return (
    <div className="absolute inset-0 overflow-auto p-4">
      <div className="relative mx-auto w-fit shadow-lg shadow-black/20">
        {/* eslint-disable-next-line @next/next/no-img-element -- signed, short-lived API URL */}
        <img src={url} alt="Uploaded image" className="block max-w-full" />
        {regions.map((r, i) => (
          <span
            key={i}
            className="pointer-events-none absolute rounded-xs bg-yellow-300/45 mix-blend-multiply"
            style={{
              left: `${r.bbox[0] * 100}%`,
              top: `${r.bbox[1] * 100}%`,
              width: `${(r.bbox[2] - r.bbox[0]) * 100}%`,
              height: `${(r.bbox[3] - r.bbox[1]) * 100}%`,
            }}
          />
        ))}
      </div>
    </div>
  );
}
