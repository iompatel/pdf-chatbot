"use client";

import React from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import type { Citation } from "@/lib/types";

/** Converts inline [1] citation markers to safe markdown links that render as clickable iOS citation pills. */
function injectCitationLinks(markdown: string, citations: Citation[]): string {
  if (!citations || citations.length === 0) return markdown;
  const validNums = new Set(citations.map((c) => c.citation_num));
  return markdown.replace(/\[(\d+)\](?!\()/g, (match, numStr) => {
    const n = Number(numStr);
    if (!validNums.has(n)) return match;
    return `[${n}](#cite-${n})`;
  });
}

export function MessageMarkdown({
  content,
  citations = [],
  onCitationClick,
}: {
  content: string;
  citations?: Citation[];
  onCitationClick?: (citation: Citation) => void;
}) {
  const transformed = injectCitationLinks(content, citations);

  return (
    <div className="prose-ios">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={{
          a: ({ href, children }) => {
            if (href && href.startsWith("#cite-")) {
              const num = Number(href.slice(6));
              const cit = citations.find((c) => c.citation_num === num);
              return (
                <button
                  type="button"
                  onClick={() => cit && onCitationClick?.(cit)}
                  title={cit ? `${cit.document_name} — Page ${cit.page_number}` : `Source ${num}`}
                  className="mx-0.5 inline-flex h-[18px] min-w-[18px] -translate-y-[1px] items-center justify-center rounded-full bg-[var(--accent-soft)] px-1.5 text-[10.5px] font-bold text-[var(--accent)] hover:bg-[var(--accent)] hover:text-white transition-colors tabular-nums cursor-pointer"
                >
                  {num}
                </button>
              );
            }
            return (
              <a
                href={href}
                target="_blank"
                rel="noreferrer"
                className="text-[var(--accent)] hover:underline"
              >
                {children}
              </a>
            );
          },
          img: ({ alt }) =>
            alt ? (
              <span className="text-[var(--text-tertiary)]">[Image: {alt}]</span>
            ) : null,
        }}
      >
        {transformed}
      </ReactMarkdown>
    </div>
  );
}
