"use client";

import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { GitCompareArrows, Loader2 } from "lucide-react";
import { useToast } from "@/components/providers";
import { EmptyState } from "@/components/ui/primitives";
import { compareDocuments, downloadCompareExport, listDocuments } from "@/lib/backend";
import type { PdfDocument } from "@/lib/types";
import { cn } from "@/lib/utils";

export default function ComparePage() {
  const { toast } = useToast();
  const [docs, setDocs] = useState<PdfDocument[]>([]);
  const [docsLoading, setDocsLoading] = useState(true);
  const [docsError, setDocsError] = useState<string | null>(null);
  const [selected, setSelected] = useState<string[]>([]);
  const [matrix, setMatrix] = useState<Record<string, unknown> | null>(null);
  const [loading, setLoading] = useState(false);
  const [exporting, setExporting] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const docsReqIdRef = useRef(0);
  const runRef = useRef(false);
  const exportRef = useRef(false);

  const loadDocs = useCallback(async () => {
    const reqId = ++docsReqIdRef.current;
    setDocsLoading(true);
    setDocsError(null);
    try {
      const res = await listDocuments({ status: "ready" });
      if (reqId !== docsReqIdRef.current) return;
      setDocs(res.documents);
    } catch (err) {
      if (reqId !== docsReqIdRef.current) return;
      const msg = (err as Error).message || "Failed to load ready PDFs.";
      setDocsError(msg);
      toast(msg, "error");
    } finally {
      if (reqId === docsReqIdRef.current) setDocsLoading(false);
    }
  }, [toast]);

  useEffect(() => {
    void loadDocs();
  }, [loadDocs]);

  const selectedSet = useMemo(() => new Set(selected), [selected]);

  const toggle = (id: string) => {
    if (selectedSet.has(id)) {
      setSelected((prev) => prev.filter((x) => x !== id));
      return;
    }
    if (selected.length >= 5) {
      toast("You can compare up to 5 PDFs at a time.", "info");
      return;
    }
    setSelected((prev) => [...prev, id]);
  };

  const run = async () => {
    if (runRef.current) return;
    if (selected.length < 2) {
      setError("Choose between 2 and 5 ready PDFs.");
      return;
    }
    runRef.current = true;
    setLoading(true);
    setError(null);
    try {
      const res = await compareDocuments(selected);
      setMatrix(res);
    } catch (err) {
      setError((err as Error).message || "Comparison failed.");
      setMatrix(null);
    } finally {
      runRef.current = false;
      setLoading(false);
    }
  };

  const exportMatrix = async (format: "md" | "csv" | "pdf") => {
    if (exportRef.current) return;
    exportRef.current = true;
    setExporting(format);
    try {
      await downloadCompareExport(selected, undefined, format);
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      exportRef.current = false;
      setExporting(null);
    }
  };

  const rows = (matrix?.rows as Array<Record<string, unknown>>) || [];
  const matrixDocs = (matrix?.documents as Array<Record<string, unknown>>) || [];

  return (
    <div className="mx-auto w-full max-w-6xl px-4 py-6 sm:px-7 lg:px-8 space-y-5">
      <div>
        <h1 className="apple-title text-[34px] sm:text-[44px]">Document Comparison</h1>
        <p className="mt-0.5 text-[14px] text-[var(--text-secondary)]">
          Compare 2–5 PDFs side by side with page citations. Requires the <code>document_compare</code> feature flag and a plan with Compare enabled.
        </p>
      </div>
      {docsLoading ? (
        <div className="ios-card h-28 animate-pulse" />
      ) : docsError ? (
        <div className="ios-card p-6 text-center space-y-3">
          <p className="text-[14px] font-semibold text-[var(--danger)]">{docsError}</p>
          <button
            type="button"
            onClick={() => void loadDocs()}
            className="ios-btn-secondary rounded-full px-4 py-1.5 text-[12.5px] font-semibold"
          >
            Retry
          </button>
        </div>
      ) : docs.length === 0 ? (
        <EmptyState icon={<GitCompareArrows className="h-6 w-6" />} title="No ready PDFs" description="Upload and index at least two PDFs to compare them." />
      ) : (
        <div className="ios-card p-4 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap gap-2">
              {docs.map((doc) => {
                const active = selectedSet.has(doc.id);
                return (
                  <button
                    key={doc.id}
                    onClick={() => toggle(doc.id)}
                    className={cn(
                      "rounded-full border px-3.5 py-1.5 text-[12.5px] font-semibold transition",
                      active ? "bg-[var(--accent)] text-white border-transparent" : "bg-[var(--bg-secondary)] text-[var(--text-secondary)] border-[var(--separator)]",
                    )}
                  >
                    {doc.title}
                  </button>
                );
              })}
            </div>
            <span className="text-[12px] font-medium text-[var(--text-tertiary)] tabular-nums">
              {selected.length} / 5 selected
            </span>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <button onClick={() => void run()} disabled={loading} className="ios-btn-primary inline-flex items-center gap-1.5 rounded-full px-5 py-2 text-[13px] disabled:opacity-50">
              {loading && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
              Compare {selected.length} PDFs
            </button>
            {matrix ? (
              <>
                {(["md", "csv", "pdf"] as const).map((fmt) => (
                  <button key={fmt} disabled={exporting !== null} onClick={() => void exportMatrix(fmt)} className="ios-btn-secondary rounded-full px-4 py-2 text-[12.5px] font-semibold disabled:opacity-50">
                    {exporting === fmt ? "Exporting…" : `Export ${fmt.toUpperCase()}`}
                  </button>
                ))}
              </>
            ) : null}
          </div>
          {error ? (
            <p className="text-[13px] font-medium text-[var(--danger)]">
              {error} {error.toLowerCase().includes("disabled") ? "Ask an administrator to enable it." : null}
            </p>
          ) : null}
        </div>
      )}
      {matrix && rows.length > 0 ? (
        <div className="ios-card overflow-x-auto">
          <table className="w-full min-w-[720px] text-left text-[13px]">
            <thead>
              <tr className="border-b border-[var(--separator)] text-[11px] uppercase tracking-wider text-[var(--text-tertiary)]">
                <th className="px-4 py-3">Criterion</th>
                {matrixDocs.map((doc) => (
                  <th key={String(doc.id)} className="px-4 py-3">{String(doc.title || "")}</th>
                ))}
              </tr>
            </thead>
            <tbody className="divide-y divide-[var(--separator)]">
              {rows.map((row, idx) => (
                <tr key={idx} className="align-top">
                  <td className="px-4 py-3 font-semibold">{String(row.criterion || "")}</td>
                  {((row.cells as Array<Record<string, unknown>>) || []).map((cell, cIdx) => (
                    <td key={cIdx} className="px-4 py-3 text-[var(--text-secondary)]">
                      {String(cell.text || "")}
                      {cell.citation ? (
                        <span className="mt-1 block text-[11px] font-semibold text-[var(--accent)]">
                          p.{String((cell.citation as Record<string, unknown>).page_number ?? "?")}
                        </span>
                      ) : null}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
    </div>
  );
}
