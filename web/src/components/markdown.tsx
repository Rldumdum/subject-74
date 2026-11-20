"use client";

import { memo, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import type { Citation } from "@/lib/api";
import { CitationCard } from "./citation-card";

type Props = {
  text: string;
  citations: Citation[];
  onOpenCitation: (c: Citation) => void;
};

/** Markdown answer where "[3]" markers become hoverable citation pills. */
export const Markdown = memo(function Markdown({ text, citations, onOpenCitation }: Props) {
  // Turn [n] into links react-markdown will hand to our `a` renderer. A relative "#cite-n"
  // href survives react-markdown's URL sanitising.
  const source = text.replace(/\[(\d{1,3})\](?!\()/g, "[$1](#cite-$1)");
  return (
    <div className="md">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={{
          a: ({ href, children }) => {
            const m = href?.match(/^#cite-(\d+)$/);
            if (m) {
              const c = citations.find((x) => x.n === Number(m[1]));
              return <CitePill n={Number(m[1])} citation={c} onOpen={onOpenCitation} />;
            }
            return (
              <a href={href} target="_blank" rel="noreferrer noopener">
                {children}
              </a>
            );
          },
        }}
      >
        {source}
      </ReactMarkdown>
    </div>
  );
});

function CitePill({ n, citation, onOpen }: { n: number; citation?: Citation; onOpen: (c: Citation) => void }) {
  const [hover, setHover] = useState(false);
  return (
    <span className="relative inline-block" onMouseEnter={() => setHover(true)} onMouseLeave={() => setHover(false)}>
      <button
        type="button"
        disabled={!citation}
        onClick={() => citation && onOpen(citation)}
        className="mx-0.5 inline-flex h-[18px] min-w-[18px] -translate-y-px items-center justify-center rounded-md bg-accent-soft px-1 align-middle text-[11px] font-semibold text-accent transition hover:bg-accent hover:text-accent-ink disabled:opacity-50"
        aria-label={citation ? `Source ${n}: ${citation.title}` : `Source ${n}`}
      >
        {n}
      </button>
      {hover && citation && (
        <span className="absolute bottom-full left-1/2 z-30 mb-2 w-80 -translate-x-1/2 fade-in">
          <CitationCard citation={citation} compact />
        </span>
      )}
    </span>
  );
}
