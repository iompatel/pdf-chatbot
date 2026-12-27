"use client";

import React, { useState } from "react";
import { Loader2 } from "lucide-react";
import { completeMfaChallenge } from "@/lib/backend";
import type { User } from "@/lib/types";

export function MfaChallengeForm({
  mfaToken,
  onSuccess,
  onCancel,
  cancelLabel = "Cancel",
  submitLabel = "Verify & Sign In",
}: {
  mfaToken: string;
  onSuccess: (user: User) => void | Promise<void>;
  onCancel?: () => void;
  cancelLabel?: string;
  submitLabel?: string;
}) {
  const [code, setCode] = useState("");
  const [useRecovery, setUseRecovery] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const trimmed = code.trim();
    if (!trimmed || submitting) return;
    setError(null);
    setSubmitting(true);
    try {
      const user = await completeMfaChallenge({
        mfa_token: mfaToken,
        ...(useRecovery ? { recovery_code: trimmed } : { mfa_code: trimmed }),
      });
      await onSuccess(user);
    } catch (err) {
      setError((err as Error).message || "Invalid verification code. Please try again.");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <form onSubmit={handleSubmit} className="w-full space-y-4 text-left">
      <div className="space-y-1">
        <h2 className="text-[16px] font-semibold tracking-tight text-[var(--text-primary)]">
          Two-factor authentication
        </h2>
        <p className="text-[13px] text-[var(--text-secondary)]">
          {useRecovery
            ? "Enter one of your saved recovery codes to finish signing in."
            : "Enter the 6-digit code from your authenticator app."}
        </p>
      </div>

      <div>
        <label className="mb-1.5 block text-[12px] font-medium text-[var(--text-secondary)]">
          {useRecovery ? "Recovery code" : "Authenticator code"}
        </label>
        <input
          autoFocus
          type="text"
          required
          autoComplete="one-time-code"
          inputMode={useRecovery ? "text" : "numeric"}
          value={code}
          onChange={(e) => setCode(e.target.value)}
          placeholder={useRecovery ? "e.g. a1b2c3d4-e5f6a7b8" : "6-digit code"}
          className="ios-input w-full px-4 py-3 text-[15px]"
        />
      </div>

      <div className="flex items-center justify-between gap-2">
        <button
          type="button"
          onClick={() => {
            setUseRecovery((v) => !v);
            setCode("");
            setError(null);
          }}
          className="text-[12.5px] font-medium text-[var(--accent)] hover:underline"
        >
          {useRecovery ? "Use authenticator code instead" : "Use a recovery code instead"}
        </button>
        {onCancel && (
          <button
            type="button"
            onClick={onCancel}
            className="text-[12.5px] font-medium text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
          >
            {cancelLabel}
          </button>
        )}
      </div>

      {error && (
        <div className="rounded-2xl bg-[var(--danger-soft)] px-4 py-3 text-[13px] font-medium text-[var(--danger)]">
          {error}
        </div>
      )}

      <button
        type="submit"
        disabled={submitting || !code.trim()}
        className="ios-btn-primary flex w-full items-center justify-center gap-2 px-4 py-3 text-[15px]"
      >
        {submitting && <Loader2 className="h-4 w-4 animate-spin" />}
        {submitLabel}
      </button>
    </form>
  );
}
