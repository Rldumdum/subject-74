"use client";

import { ChevronLeft, ChevronRight, Loader2 } from "lucide-react";
import type { PDFDocumentProxy } from "pdfjs-dist";
import { useEffect, useRef, useState } from "react";
import type { Region } from "@/lib/api";

type PdfJs = typeof import("pdfjs-dist/legacy/build/pdf.mjs");
type Box = { left: number; top: number; width: number; height: number };

const norm = (s: string) => s.toLowerCase().replace(/[^\p{L}\p{N}]+/gu, "");

/**
 * Renders one PDF page with pdf.js and highlights the cited passage: exact stored regions for
 * OCR'd text, otherwise lines of the PDF text layer that belong to the passage.
 * Mount with a `key` per (url, page) so navigation state resets when the citation changes.
 */
export function PdfPreview({
  url,
  initialPage,
  highlight,
  regions,
}: {
  url: string;
  initialPage: number;
  highlight: string;
  regions?: Region[];
}) {
  const wrapRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const pdfjsRef = useRef<PdfJs | null>(null);
  const [doc, setDoc] = useState<PDFDocumentProxy | null>(null);
  const [pageNo, setPageNo] = useState(initialPage);
  const [width, setWidth] = useState(0);
  const [boxes, setBoxes] = useState<Box[]>([]);
  const [rendering, setRendering] = useState(true);
  const [error, setError] = useState<string | null>(null);

  // Load the document once per URL.
  useEffect(() => {
    let cancelled = false;
    let destroy: (() => void) | undefined;
    (async () => {
      const pdfjs = await import("pdfjs-dist/legacy/build/pdf.mjs");
      pdfjs.GlobalWorkerOptions.workerSrc = "/pdfjs/pdf.worker.min.mjs";
      pdfjsRef.current = pdfjs;
      const task = pdfjs.getDocument({
        url,
        disableRange: true,
        disableStream: true,
        wasmUrl: "/pdfjs/wasm/", // JBIG2 / JPEG2000 decoders: scanned pages are usually encoded with these
        standardFontDataUrl: "/pdfjs/standard_fonts/",
        cMapUrl: "/pdfjs/cmaps/",
        cMapPacked: true,
      });
      destroy = () => void task.destroy();
      const d = await task.promise;
      if (!cancelled) setDoc(d);
    })().catch((e) => !cancelled && setError(`Couldn't open the PDF (${(e as Error).message})`));
    return () => {
      cancelled = true;
      destroy?.();
    };
  }, [url]);

  // Track the panel width so the page fits it.
  useEffect(() => {
    const el = wrapRef.current;
    if (!el) return;
    const ro = new ResizeObserver(([entry]) => setWidth(Math.floor(entry.contentRect.width)));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  // Render the page and compute highlight boxes.
  useEffect(() => {
    const pdfjs = pdfjsRef.current;
    const canvas = canvasRef.current;
    if (!doc || !pdfjs || !canvas || width < 50) return;
    let cancelled = false;
    let renderTask: { cancel: () => void; promise: Promise<unknown> } | null = null;
    (async () => {
      setRendering(true);
      const page = await doc.getPage(Math.min(Math.max(pageNo, 1), doc.numPages));
      const scale = (width - 32) / page.getViewport({ scale: 1 }).width;
      const css = page.getViewport({ scale });
      const dpr = window.devicePixelRatio || 1;
      const px = page.getViewport({ scale: scale * dpr });
      canvas.width = Math.floor(px.width);
      canvas.height = Math.floor(px.height);
      canvas.style.width = `${Math.floor(css.width)}px`;
      canvas.style.height = `${Math.floor(css.height)}px`;
      renderTask = page.render({ canvas, viewport: px });
      await renderTask.promise;
      if (cancelled) return;

      const found: Box[] = [];
      const target = norm(highlight);
      const onPage = (regions ?? []).filter((r) => r.page_index === pageNo - 1);
      if (onPage.length) {
        // OCR'd text: we stored exactly where it sits on the page.
        for (const { bbox } of onPage) {
          found.push({
            left: bbox[0] * css.width,
            top: bbox[1] * css.height,
            width: (bbox[2] - bbox[0]) * css.width,
            height: (bbox[3] - bbox[1]) * css.height,
          });
        }
      } else if (pageNo === initialPage && target.length > 8) {
        const text = await page.getTextContent();
        for (const item of text.items) {
          if (!("str" in item)) continue;
          const s = norm(item.str);
          if (s.length < 4 || !target.includes(s)) continue;
          const t = pdfjs.Util.transform(css.transform, item.transform);
          const h = Math.hypot(t[2], t[3]);
          found.push({ left: t[4], top: t[5] - h, width: item.width * scale, height: h * 1.15 });
        }
      }
      if (cancelled) return;
      setBoxes(found);
      setRendering(false);
      if (found.length) {
        const scroller = wrapRef.current;
        scroller?.scrollTo({ top: Math.max(0, found[0].top - 80), behavior: "smooth" });
      }
    })().catch((e) => {
      if (!cancelled && (e as Error)?.name !== "RenderingCancelledException") setError((e as Error).message);
    });
    return () => {
      cancelled = true;
      renderTask?.cancel();
    };
  }, [doc, pageNo, width, highlight, initialPage, regions]);

  return (
    <div className="flex h-full flex-col">
      <div className="flex h-10 shrink-0 items-center justify-center gap-3 border-b border-line bg-panel text-[12px] text-muted">
        <button
          onClick={() => setPageNo((p) => Math.max(1, p - 1))}
          disabled={!doc || pageNo <= 1}
          className="rounded p-1 hover:bg-elev disabled:opacity-30"
          aria-label="Previous page"
        >
          <ChevronLeft className="size-4" />
        </button>
        <span className="tabular-nums">
          Page {pageNo} {doc ? `of ${doc.numPages}` : ""}
        </span>
        <button
          onClick={() => setPageNo((p) => (doc ? Math.min(doc.numPages, p + 1) : p))}
          disabled={!doc || pageNo >= doc.numPages}
          className="rounded p-1 hover:bg-elev disabled:opacity-30"
          aria-label="Next page"
        >
          <ChevronRight className="size-4" />
        </button>
        {pageNo !== initialPage && (
          <button onClick={() => setPageNo(initialPage)} className="text-accent hover:underline">
            Back to cited page
          </button>
        )}
      </div>
      <div ref={wrapRef} className="relative min-h-0 flex-1 overflow-auto p-4">
        {error ? (
          <div className="flex h-full items-center justify-center text-center text-[13px] text-danger">{error}</div>
        ) : (
          <div className="relative mx-auto w-fit rounded-sm bg-white shadow-lg shadow-black/20">
            <canvas ref={canvasRef} className="block" />
            {boxes.map((b, i) => (
              <span
                key={i}
                className="pointer-events-none absolute rounded-[2px] bg-yellow-300/45 mix-blend-multiply"
                style={{ left: b.left - 2, top: b.top - 1, width: b.width + 4, height: b.height + 2 }}
              />
            ))}
            {rendering && (
              <div className="absolute inset-0 flex min-h-40 min-w-40 items-center justify-center">
                <Loader2 className="size-5 animate-spin text-muted" />
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
