"use client";

import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Document, Page, pdfjs } from "react-pdf";
import "react-pdf/dist/Page/AnnotationLayer.css";
import "react-pdf/dist/Page/TextLayer.css";
import {
  ChevronLeft,
  ChevronRight,
  Download,
  FileText,
  Quote,
  X,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import type { PdfDocument } from "@/lib/types";

pdfjs.GlobalWorkerOptions.workerSrc = "/pdf.worker.min.mjs";
const PDF_OPTIONS = { isEvalSupported: false };

function PdfPage({
  pageNumber,
  width,
  containerRef,
}: {
  pageNumber: number;
  width: number;
  containerRef: React.RefObject<HTMLDivElement | null>;
}) {
  const holderRef = useRef<HTMLDivElement>(null);
  const pageBoxRef = useRef<HTMLDivElement>(null);
  const [mounted, setMounted] = useState(pageNumber <= 2);
  const [measuredHeight, setMeasuredHeight] = useState<number | null>(null);

  useEffect(() => {
    const el = holderRef.current;
    const root = containerRef.current;
    if (!el) return;
    if (!root || typeof IntersectionObserver === "undefined") {
      setMounted(true);
      return;
    }
    const observer = new IntersectionObserver(
      (entries) => {
        const entry = entries[0];
        if (!entry) return;
        setMounted(entry.isIntersecting);
      },
      { root, rootMargin: "900px 0px" },
    );
    observer.observe(el);
    return () => observer.disconnect();
  }, [containerRef]);

  useEffect(() => {
    if (!mounted) return;
    const box = pageBoxRef.current;
    if (!box || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver((entries) => {
      const h = entries[0]?.contentRect.height;
      if (h && h > 100) setMeasuredHeight(Math.round(h));
    });
    ro.observe(box);
    return () => ro.disconnect();
  }, [mounted]);

  return (
    <div
      ref={holderRef}
      data-pdf-page={pageNumber}
      className="flex w-full shrink-0 justify-center"
    >
      {mounted ? (
        <div
          ref={pageBoxRef}
          className="overflow-hidden rounded-[14px] border border-[var(--separator)] bg-white shadow-[0_8px_28px_rgba(0,0,0,0.12)]"
        >
          <Page
            pageNumber={pageNumber}
            width={width}
            renderTextLayer={true}
            renderAnnotationLayer={true}
          />
        </div>
      ) : (
        <div
          className="flex animate-pulse items-center justify-center rounded-[14px] border border-[var(--separator)] bg-[var(--bg-surface)] text-[12px] text-[var(--text-tertiary)]"
          style={{ width, height: measuredHeight ?? Math.round(width * 1.294) }}
        >
          Page {pageNumber}
        </div>
      )}
    </div>
  );
}

export function PdfViewer({
  documents,
  activeDocId,
  activePage,
  highlightSnippet,
  onChangeDoc,
  onChangePage,
  onClearHighlight,
}: {
  documents: PdfDocument[];
  activeDocId: string | null;
  activePage: number;
  highlightSnippet?: string | null;
  onChangeDoc: (docId: string) => void;
  onChangePage: (page: number) => void;
  onClearHighlight?: () => void;
}) {
  const [numPages, setNumPages] = useState<number>(1);
  const [scale, setScale] = useState<number>(1.0);
  const [containerWidth, setContainerWidth] = useState<number>(480);
  const [reduceMotion, setReduceMotion] = useState(false);
  const containerRef = useRef<HTMLDivElement>(null);
  const scrollDrivenRef = useRef<number | null>(null);
  const hasDocs = documents.length > 0;

  useEffect(() => {
    const mq = window.matchMedia("(prefers-reduced-motion: reduce)");
    setReduceMotion(mq.matches);
    const listener = (e: MediaQueryListEvent) => setReduceMotion(e.matches);
    mq.addEventListener("change", listener);
    return () => mq.removeEventListener("change", listener);
  }, []);

  useEffect(() => {
    setNumPages(1);
  }, [activeDocId]);

  useEffect(() => {
    const el = containerRef.current;
    if (!el || !hasDocs || !activeDocId) return;
    const ro = new ResizeObserver((entries) => {
      const w = entries[0]?.contentRect.width;
      if (w && w > 180) setContainerWidth(Math.floor(w - 32));
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, [activeDocId, hasDocs]);

  const fileObj = useMemo(() => {
    if (!activeDocId) return null;
    return {
      url: `/api/v1/documents/${encodeURIComponent(activeDocId)}/file`,
      withCredentials: true,
    };
  }, [activeDocId]);

  const activeDoc = documents.find((d) => d.id === activeDocId) || documents[0];
  const renderWidth = Math.min(820, Math.max(240, Math.floor(containerWidth * scale)));
  const pageNumbers = useMemo(
    () => Array.from({ length: Math.max(1, numPages) }, (_, index) => index + 1),
    [numPages],
  );
  const currentPage = Math.min(Math.max(1, activePage), numPages);

  const scrollToPage = useCallback((page: number, behavior: ScrollBehavior = "smooth") => {
    const container = containerRef.current;
    const target = container?.querySelector<HTMLElement>(`[data-pdf-page="${page}"]`);
    if (!container || !target) return;
    const top =
      target.getBoundingClientRect().top -
      container.getBoundingClientRect().top +
      container.scrollTop -
      16;
    container.scrollTo({ top: Math.max(0, top), behavior });
  }, []);

  // Scroll the active page into view when it changes from outside the scroll container
  // (citation jump, prev/next buttons, or document switch).
  useEffect(() => {
    if (scrollDrivenRef.current === currentPage) {
      scrollDrivenRef.current = null;
      return;
    }
    scrollToPage(currentPage, reduceMotion ? "auto" : "smooth");
  }, [currentPage, numPages, scrollToPage, reduceMotion]);

  // Keep the page indicator in sync while the user scrolls through the continuous pages.
  useEffect(() => {
    const container = containerRef.current;
    if (!container || !hasDocs || !activeDocId) return;
    let frame = 0;

    const onScroll = () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => {
        const pages = Array.from(container.querySelectorAll<HTMLElement>("[data-pdf-page]"));
        if (!pages.length) return;
        const containerTop = container.getBoundingClientRect().top;
        let nearest = 1;
        let bestDistance = Number.POSITIVE_INFINITY;
        for (const el of pages) {
          const rect = el.getBoundingClientRect();
          if (rect.bottom <= containerTop + 24) continue;
          const distance = Math.abs(rect.top - containerTop - 16);
          if (distance < bestDistance) {
            bestDistance = distance;
            nearest = Number(el.dataset.pdfPage || "1");
          }
        }
        if (nearest !== activePage) {
          scrollDrivenRef.current = nearest;
          onChangePage(nearest);
        }
      });
    };

    container.addEventListener("scroll", onScroll, { passive: true });
    return () => {
      container.removeEventListener("scroll", onScroll);
      cancelAnimationFrame(frame);
    };
  }, [activeDocId, hasDocs, activePage, onChangePage]);

  if (!documents.length || !activeDocId) {
    return (
      <div className="flex h-full flex-col items-center justify-center p-8 text-center bg-[var(--bg-secondary)]/50">
        <div className="mb-3 flex h-12 w-12 items-center justify-center rounded-2xl bg-[var(--accent-soft)] text-[var(--accent)]">
          <FileText className="h-6 w-6" />
        </div>
        <p className="text-[15px] font-semibold">No PDF selected</p>
        <p className="mt-1 max-w-xs text-[13px] text-[var(--text-secondary)]">
          Attach a PDF from the scope bar to preview pages and jump straight to citations.
        </p>
      </div>
    );
  }

  return (
    <div className="flex h-full flex-col bg-[var(--bg-secondary)]/55">
      {/* Toolbar */}
      <div className="flex items-center justify-between gap-2 border-b border-[var(--separator)] ios-glass px-3 py-2 shrink-0">
        <select
          value={activeDocId}
          onChange={(e) => {
            onChangeDoc(e.target.value);
            onChangePage(1);
            containerRef.current?.scrollTo({ top: 0 });
          }}
          className="min-w-0 max-w-[200px] flex-1 truncate rounded-xl bg-[var(--bg-secondary)] px-2.5 py-1.5 text-[12.5px] font-semibold border border-[var(--separator)] outline-none focus:border-[var(--accent)]"
          aria-label="Switch PDF document"
        >
          {documents.map((d) => (
            <option key={d.id} value={d.id}>
              {d.title}
            </option>
          ))}
        </select>

        <div className="flex items-center gap-1">
          <button
            onClick={() => onChangePage(Math.max(1, currentPage - 1))}
            disabled={currentPage <= 1}
            className="flex h-7.5 w-7.5 items-center justify-center rounded-lg hover:bg-[var(--bg-secondary)] disabled:opacity-35"
            aria-label="Previous page"
          >
            <ChevronLeft className="h-4 w-4" />
          </button>
          <span className="tabular-nums min-w-[46px] text-center text-[12px] font-semibold text-[var(--text-secondary)]">
            {currentPage} / {numPages}
          </span>
          <button
            onClick={() => onChangePage(Math.min(numPages, currentPage + 1))}
            disabled={currentPage >= numPages}
            className="flex h-7.5 w-7.5 items-center justify-center rounded-lg hover:bg-[var(--bg-secondary)] disabled:opacity-35"
            aria-label="Next page"
          >
            <ChevronRight className="h-4 w-4" />
          </button>
        </div>

        <div className="hidden sm:flex items-center gap-0.5">
          <button
            onClick={() => setScale((s) => Math.max(0.7, Number((s - 0.15).toFixed(2))))}
            className="flex h-7.5 w-7.5 items-center justify-center rounded-lg hover:bg-[var(--bg-secondary)]"
            aria-label="Zoom out"
          >
            <ZoomOut className="h-3.5 w-3.5" />
          </button>
          <span className="tabular-nums text-[11px] font-medium text-[var(--text-tertiary)] w-9 text-center">
            {Math.round(scale * 100)}%
          </span>
          <button
            onClick={() => setScale((s) => Math.min(1.8, Number((s + 0.15).toFixed(2))))}
            className="flex h-7.5 w-7.5 items-center justify-center rounded-lg hover:bg-[var(--bg-secondary)]"
            aria-label="Zoom in"
          >
            <ZoomIn className="h-3.5 w-3.5" />
          </button>
          <a
            href={`/api/v1/documents/${encodeURIComponent(activeDocId)}/file?download=true`}
            className="ml-1 flex h-7.5 w-7.5 items-center justify-center rounded-lg text-[var(--text-secondary)] hover:bg-[var(--bg-secondary)]"
            title="Download PDF"
            aria-label="Download PDF"
          >
            <Download className="h-3.5 w-3.5" />
          </a>
        </div>
      </div>

      {/* Cited Snippet Highlight Banner */}
      {highlightSnippet && (
        <div className="mx-3 mt-2.5 flex items-start gap-2 rounded-2xl bg-[var(--accent-soft)] border border-[var(--accent)]/25 px-3.5 py-2.5 text-[12px] shrink-0">
          <Quote className="mt-0.5 h-3.5 w-3.5 shrink-0 text-[var(--accent)]" />
          <div className="min-w-0 flex-1">
            <p className="font-semibold text-[var(--accent)]">
              Cited passage · {activeDoc?.title} (p.{currentPage})
            </p>
            <p className="mt-0.5 line-clamp-3 leading-relaxed text-[var(--text-primary)]">
              &ldquo;{highlightSnippet}&rdquo;
            </p>
          </div>
          {onClearHighlight && (
            <button
              type="button"
              onClick={onClearHighlight}
              aria-label="Clear cited passage highlight"
              className="rounded-full p-0.5 text-[var(--text-tertiary)] hover:bg-[var(--bg-surface)]"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          )}
        </div>
      )}

      {/* Continuous multi-page PDF canvas */}
      <div ref={containerRef} className="flex-1 overflow-auto p-4">
        {fileObj && (
          <Document
            key={activeDocId}
            file={fileObj}
            options={PDF_OPTIONS}
            onLoadSuccess={({ numPages: total }) => {
              setNumPages(total);
              if (activePage > total) onChangePage(total);
            }}
            loading={
              <div className="mx-auto flex h-96 w-full max-w-md items-center justify-center rounded-2xl bg-[var(--bg-surface)] border border-[var(--separator)] text-[13px] text-[var(--text-tertiary)] animate-pulse">
                Rendering PDF pages...
              </div>
            }
            error={
              <div className="mx-auto flex h-64 w-full max-w-md flex-col items-center justify-center rounded-2xl bg-[var(--bg-surface)] border border-[var(--separator)] p-6 text-center">
                <p className="text-[14px] font-semibold">Preview unavailable</p>
                <a
                  href={`/api/v1/documents/${encodeURIComponent(activeDocId)}/file`}
                  target="_blank"
                  rel="noreferrer"
                  className="mt-3 text-[13px] font-semibold text-[var(--accent)] hover:underline"
                >
                  Open PDF in new tab
                </a>
              </div>
            }
          >
            <div className="mx-auto flex w-full flex-col items-center gap-4 pb-8">
              {pageNumbers.map((pageNumber) => (
                <PdfPage
                  key={pageNumber}
                  pageNumber={pageNumber}
                  width={renderWidth}
                  containerRef={containerRef}
                />
              ))}
            </div>
          </Document>
        )}
      </div>
    </div>
  );
}
