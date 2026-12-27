"use client";

import React from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import type { Citation } from "@/lib/types";

/** Converts inline [1] citation markers outside code blocks, inline code, and links to clickable citation pills. */
function injectCitationLinks(markdown: string, citations: Citation[]): string {
  if (!citations || citations.length === 0) return markdown;
  const validNums = new Set(
    citations
      .map((c) => c.citation_num)
      .filter((n) => Number.isInteger(n) && n > 0),
  );
  if (validNums.size === 0) return markdown;

  const lines = markdown.split("\n");
  let fenceChar: string | null = null;
  let fenceLen = 0;

  const rewriteLine = (line: string): string => {
    if (/^ {0,3}\[[^\]]+\]:/.test(line)) return line;
    let out = "";
    let i = 0;
    while (i < line.length) {
      const ch = line[i];
      if (ch === "`") {
        let end = i;
        while (end < line.length && line[end] === "`") end++;
        const ticks = line.slice(i, end);
        const closeIdx = line.indexOf(ticks, end);
        if (closeIdx === -1) {
          out += line.slice(i);
          break;
        }
        out += line.slice(i, closeIdx + ticks.length);
        i = closeIdx + ticks.length;
        continue;
      }
      if (ch === "[" && (i === 0 || line[i - 1] !== "\\")) {
        const closeBracket = line.indexOf("]", i + 1);
        if (closeBracket > i + 1) {
          const inner = line.slice(i + 1, closeBracket);
          const next = line[closeBracket + 1];
          if (/^\d+$/.test(inner) && next !== "(" && next !== "[" && next !== ":") {
            const n = Number(inner);
            if (validNums.has(n)) {
              out += `[${n}](#cite-${n})`;
              i = closeBracket + 1;
              continue;
            }
          }
          if (next === "(") {
            const closeParen = line.indexOf(")", closeBracket + 2);
            if (closeParen !== -1) {
              out += line.slice(i, closeParen + 1);
              i = closeParen + 1;
              continue;
            }
          }
        }
      }
      out += ch;
      i++;
    }
    return out;
  };

  return lines
    .map((line) => {
      const fenceMatch = /^ {0,3}(`{3,}|~{3,})/.exec(line);
      if (fenceMatch) {
        const marker = fenceMatch[1];
        if (!fenceChar) {
          fenceChar = marker[0];
          fenceLen = marker.length;
          return line;
        }
        if (marker[0] === fenceChar && marker.length >= fenceLen && line.slice(fenceMatch[0].length).trim() === "") {
          fenceChar = null;
          fenceLen = 0;
        }
        return line;
      }
      if (fenceChar) return line;
      return rewriteLine(line);
    })
    .join("\n");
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
              const match = /^#cite-(\d+)$/.exec(href);
              if (!match) return <span>{children}</span>;
              const num = Number(match[1]);
              if (!Number.isInteger(num) || num <= 0) return <span>{children}</span>;
              const cit = citations.find((c) => c.citation_num === num);
              if (!cit) return <span>[{num}]</span>;
              return (
                <button
                  type="button"
                  onClick={() => onCitationClick?.(cit)}
                  title={`${cit.document_name} — Page ${cit.page_number}`}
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
