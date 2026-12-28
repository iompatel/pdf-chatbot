"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import { Check, Copy, KeyRound, Loader2, RefreshCw, ShieldCheck } from "lucide-react";
import { useAuth, useToast } from "@/components/AdminProviders";
import {
  changeAdminPassword,
  getAdminMfaStatus,
  regenerateAdminRecoveryCodes,
} from "@/lib/admin-backend";

export default function AdminAccountPage() {
  const { user } = useAuth();
  const { toast } = useToast();

  const [mfaStatus, setMfaStatus] = useState<{
    enabled: boolean;
    required: boolean;
    remaining_recovery_codes: number;
  } | null>(null);
  const [statusLoading, setStatusLoading] = useState(true);
  const [statusError, setStatusError] = useState<string | null>(null);

  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [pwMfaCode, setPwMfaCode] = useState("");
  const [pwBusy, setPwBusy] = useState(false);

  const [rcPassword, setRcPassword] = useState("");
  const [rcMfaCode, setRcMfaCode] = useState("");
  const [rcBusy, setRcBusy] = useState(false);
  const [newCodes, setNewCodes] = useState<string[] | null>(null);
  const [copied, setCopied] = useState(false);
  const statusReqIdRef = useRef(0);
  const copyTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const loadStatus = useCallback(async (fresh = false) => {
    const reqId = ++statusReqIdRef.current;
    setStatusLoading(true);
    setStatusError(null);
    try {
      const res = await getAdminMfaStatus({ fresh });
      if (reqId === statusReqIdRef.current) setMfaStatus(res);
    } catch (err) {
      if (reqId === statusReqIdRef.current) {
        setStatusError((err as Error).message || "Could not load 2FA status.");
      }
    } finally {
      if (reqId === statusReqIdRef.current) setStatusLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadStatus(false);
    return () => {
      statusReqIdRef.current += 1;
      if (copyTimerRef.current) clearTimeout(copyTimerRef.current);
    };
  }, [loadStatus]);

  const handlePasswordChange = async (e: React.FormEvent) => {
    e.preventDefault();
    if (pwBusy) return;
    setPwBusy(true);
    try {
      await changeAdminPassword({
        current_password: currentPassword,
        new_password: newPassword,
        mfa_code: pwMfaCode.trim() || undefined,
      });
      setCurrentPassword("");
      setNewPassword("");
      setPwMfaCode("");
      toast("Password updated and other admin sessions signed out.", "success");
    } catch (err) {
      toast((err as Error).message || "Could not update password.", "error");
    } finally {
      setPwBusy(false);
    }
  };

  const handleRegenerateCodes = async (e: React.FormEvent) => {
    e.preventDefault();
    if (rcBusy) return;
    setRcBusy(true);
    try {
      const res = await regenerateAdminRecoveryCodes(rcPassword, rcMfaCode.trim());
      setNewCodes(res.recovery_codes);
      setRcPassword("");
      setRcMfaCode("");
      void loadStatus(true);
      toast("Recovery codes regenerated.", "success");
    } catch (err) {
      toast((err as Error).message || "Could not regenerate codes.", "error");
    } finally {
      setRcBusy(false);
    }
  };

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-[26px] font-semibold tracking-[-0.03em]">Account & 2FA</h1>
        <p className="mt-1 text-[13.5px] text-[var(--text-secondary)]">
          Signed in as <strong>{user?.email}</strong> · role <strong className="uppercase">{user?.role}</strong>
        </p>
      </div>

      <div className="rounded-2xl border border-[var(--separator)] bg-[var(--bg-surface)] p-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-3">
            <ShieldCheck className="h-5 w-5 text-[var(--success)]" />
            <div>
              <p className="text-[14.5px] font-semibold">
                Two-factor authentication:{" "}
                {statusLoading
                  ? "Loading…"
                  : statusError
                    ? "Unavailable"
                    : mfaStatus?.enabled
                      ? "Enabled"
                      : "Disabled"}
              </p>
              <p className="text-[12.5px] text-[var(--text-secondary)]">
                {statusError
                  ? statusError
                  : `Remaining recovery codes: ${mfaStatus?.remaining_recovery_codes ?? "—"} · Session TTL: 8h max`}
              </p>
            </div>
          </div>
          {statusError ? (
            <button
              type="button"
              disabled={statusLoading}
              onClick={() => void loadStatus(true)}
              className="ios-btn-secondary inline-flex items-center gap-1.5 rounded-full px-3.5 py-1.5 text-[12px] font-semibold disabled:opacity-50"
            >
              <RefreshCw className="h-3.5 w-3.5" />
              Retry
            </button>
          ) : null}
        </div>
      </div>

      <div className="grid gap-6 lg:grid-cols-2">
        <form onSubmit={handlePasswordChange} className="space-y-4 rounded-2xl border border-[var(--separator)] bg-[var(--bg-surface)] p-5">
          <div className="flex items-center gap-2">
            <KeyRound className="h-4 w-4 text-[var(--accent)]" />
            <h2 className="text-[15.5px] font-semibold">Change password</h2>
          </div>
          <input
            type="password"
            required
            placeholder="Current password"
            value={currentPassword}
            onChange={(e) => setCurrentPassword(e.target.value)}
            className="ios-input w-full px-3.5 py-2.5 text-[14px]"
          />
          <input
            type="password"
            required
            minLength={8}
            placeholder="New password (min 8 chars)"
            value={newPassword}
            onChange={(e) => setNewPassword(e.target.value)}
            className="ios-input w-full px-3.5 py-2.5 text-[14px]"
          />
          <input
            type="text"
            required={Boolean(mfaStatus?.enabled)}
            inputMode="numeric"
            placeholder="6-digit authenticator code"
            value={pwMfaCode}
            onChange={(e) => setPwMfaCode(e.target.value)}
            className="ios-input w-full px-3.5 py-2.5 text-[14px]"
          />
          <button
            type="submit"
            disabled={pwBusy}
            className="ios-btn-primary inline-flex items-center gap-2 rounded-full px-5 py-2 text-[13.5px]"
          >
            {pwBusy && <Loader2 className="h-4 w-4 animate-spin" />}
            Update password
          </button>
        </form>

        <div className="space-y-4 rounded-2xl border border-[var(--separator)] bg-[var(--bg-surface)] p-5">
          <h2 className="text-[15.5px] font-semibold">Regenerate recovery codes</h2>
          <form onSubmit={handleRegenerateCodes} className="space-y-3">
            <input
              type="password"
              required
              placeholder="Current password"
              value={rcPassword}
              onChange={(e) => setRcPassword(e.target.value)}
              className="ios-input w-full px-3.5 py-2.5 text-[14px]"
            />
            <input
              type="text"
              required
              inputMode="numeric"
              placeholder="6-digit authenticator code"
              value={rcMfaCode}
              onChange={(e) => setRcMfaCode(e.target.value)}
              className="ios-input w-full px-3.5 py-2.5 text-[14px]"
            />
            <button
              type="submit"
              disabled={rcBusy}
              className="ios-btn-secondary inline-flex items-center gap-2 rounded-full px-5 py-2 text-[13.5px] font-medium"
            >
              {rcBusy && <Loader2 className="h-4 w-4 animate-spin" />}
              Generate new codes
            </button>
          </form>

          {newCodes && (
            <div className="space-y-2 rounded-2xl border border-[var(--separator)] bg-[var(--bg-secondary)] p-3">
              <div className="grid grid-cols-2 gap-1.5 font-mono text-[12px]">
                {newCodes.map((c) => (
                  <div key={c} className="rounded bg-[var(--bg-surface)] px-2 py-1 text-center">
                    {c}
                  </div>
                ))}
              </div>
              <button
                type="button"
                onClick={async () => {
                  try {
                    await navigator.clipboard.writeText(newCodes.join("\n"));
                    setCopied(true);
                    if (copyTimerRef.current) clearTimeout(copyTimerRef.current);
                    copyTimerRef.current = setTimeout(() => setCopied(false), 1800);
                  } catch {
                    // ignore
                  }
                }}
                className="inline-flex items-center gap-1 text-[12px] font-medium text-[var(--accent)]"
              >
                {copied ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
                {copied ? "Copied" : "Copy codes"}
              </button>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
