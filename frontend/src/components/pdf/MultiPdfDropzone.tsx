"use client";

import React, { useRef, useState } from "react";
import FileUpload, { type FileError, type UploadHelpers } from "@/components/kokonutui/file-upload";
import { uploadDocuments } from "@/lib/backend";
import { useToast } from "@/components/providers";
import type { Collection, UploadResult } from "@/lib/types";

const ACCEPTED = [".pdf", ".docx", ".pptx", ".xlsx", ".txt", ".md", ".csv"];

export function MultiPdfDropzone({
  collections = [],
  defaultCollectionId,
  onUploaded,
  compact = false,
  maxFileSizeMb = 50,
}: {
  collections?: Collection[];
  defaultCollectionId?: string;
  onUploaded?: (results: UploadResult[]) => void;
  compact?: boolean;
  maxFileSizeMb?: number;
}) {
  const { toast } = useToast();
  const [selectedColl, setSelectedColl] = useState(defaultCollectionId || "");
  const resultsRef = useRef<UploadResult[]>([]);
  const maxFileSize = Math.max(1, maxFileSizeMb) * 1024 * 1024;

  const handleUpload = async (file: File, helpers: UploadHelpers) => {
    helpers.onProgress(12);
    const res = await uploadDocuments([file], selectedColl || null, helpers.signal);
    if (helpers.signal.aborted) return;
    const result = res.results[0];
    if (!result) throw new Error("Upload returned no result.");
    if (result.status === "error" || result.status === "failed") {
      if (result.document_id) {
        resultsRef.current.push(result);
      }
      throw new Error(
        result.error_code === "PASSWORD_REQUIRED"
          ? "Password-protected — unlock it from the Library."
          : result.error || "Upload failed.",
      );
    }
    resultsRef.current.push(result);
    helpers.onProgress(100);
  };

  const handleError = (error: FileError) => {
    toast(error.message, "error");
  };

  const handleComplete = (_files: File[]) => {
    const results = resultsRef.current;
    resultsRef.current = [];
    if (!results.length) return;
    const okCount = results.filter((r) => r.status === "ready" || r.status === "processing").length;
    const dupCount = results.filter((r) => r.status === "duplicate").length;
    const lockedCount = results.filter((r) => r.error_code === "PASSWORD_REQUIRED").length;
    const parts: string[] = [];
    if (okCount > 0) parts.push(`Indexed ${okCount} document${okCount > 1 ? "s" : ""}`);
    if (dupCount > 0) parts.push(`${dupCount} duplicate${dupCount > 1 ? "s" : ""} skipped`);
    if (lockedCount > 0) parts.push(`${lockedCount} locked — unlock in Library`);
    if (parts.length > 0) {
      toast(parts.join(" · "), okCount > 0 ? "success" : "info");
    }
    onUploaded?.(results);
  };

  return (
    <div className="upload-wide space-y-2.5">
      {collections.length > 0 && (
        <div className="flex items-center justify-end gap-2">
          <span className="text-[11.5px] text-[var(--text-tertiary)]">Add to</span>
          <select
            value={selectedColl}
            onChange={(e) => setSelectedColl(e.target.value)}
            className="rounded-full border border-[var(--separator)] bg-[var(--bg-surface)]/75 px-3 py-1.5 text-[12px] font-medium outline-none transition focus:border-[var(--accent)]"
            aria-label="Target collection"
          >
            <option value="">No folder</option>
            {collections.map((c) => (
              <option key={c.id} value={c.id}>
                {c.name}
              </option>
            ))}
          </select>
        </div>
      )}
      <FileUpload
        acceptedFileTypes={ACCEPTED}
        maxFileSize={maxFileSize}
        maxFiles={compact ? 6 : 10}
        multiple
        onUpload={handleUpload}
        onUploadError={handleError}
        onComplete={handleComplete}
        onFileRemove={(file) => {
          resultsRef.current = resultsRef.current.filter((r) => r.file_name !== file.name);
        }}
        className={compact ? "rounded-[24px]" : "rounded-[26px]"}
      />
    </div>
  );
}
