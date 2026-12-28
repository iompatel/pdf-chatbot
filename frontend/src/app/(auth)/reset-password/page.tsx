"use client";

import React, { Suspense, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { ArrowLeft, CheckCircle2, Eye, EyeOff, Loader2, ShieldCheck } from "lucide-react";
import { useAuth } from "@/components/providers";
import { ThemeToggle } from "@/components/ui/theme-toggle";
import { apiFetch } from "@/lib/api";

function ResetInner() {
  const params = useSearchParams();
  const { setUser } = useAuth();
  const [token, setToken] = useState("");
  const [fromLink, setFromLink] = useState(false);
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [showConfirm, setShowConfirm] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState(false);
  const submittingRef = useRef(false);
  const parsedLinkRef = useRef(false);

  useEffect(() => {
    if (parsedLinkRef.current) return;
    parsedLinkRef.current = true;
    const t = params.get("token");
    if (t) {
      setToken(t);
      setFromLink(true);
      // Strip the one-time token from the URL bar immediately to prevent history/referer/screenshot leaks.
      if (typeof window !== "undefined") {
        window.history.replaceState({}, "", "/reset-password");
      }
    }
  }, [params]);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (submittingRef.current) return;
    if (!token.trim()) {
      setError("Missing password change token. Request a new link below.");
      return;
    }
    if (password.length < 8 || !/[A-Za-z]/.test(password) || !/\d/.test(password)) {
      setError("Use at least 8 characters, including a letter and a number.");
      return;
    }
    if (password !== confirm) {
      setError("The passwords do not match.");
      return;
    }
    submittingRef.current = true;
    setLoading(true);
    setError(null);
    try {
      await apiFetch("/api/v1/auth/reset-password", {
        method: "POST",
        body: JSON.stringify({ token: token.trim(), password }),
      });
      setUser(null);
      setToken("");
      setPassword("");
      setConfirm("");
      setDone(true);
    } catch (err) {
      setError((err as Error).message || "Could not update password.");
    } finally {
      submittingRef.current = false;
      setLoading(false);
    }
  };

  return (
    <div className="relative flex min-h-screen items-center justify-center auth-ambient px-4 py-10">
      <ThemeToggle className="absolute right-5 top-5" />
      <div className="w-full max-w-[420px] ios-card rounded-[20px] p-7 sm:p-8">
        <Link href="/login" className="inline-flex items-center gap-1.5 text-[13px] font-medium text-[var(--accent)] hover:underline">
          <ArrowLeft className="h-3.5 w-3.5" />
          Back to Sign In
        </Link>
        <div className="mt-4 flex flex-col items-center text-center">
          <div className="flex h-11 w-11 items-center justify-center rounded-full bg-[var(--accent-soft)] text-[var(--accent)]">
            <ShieldCheck className="h-5 w-5" />
          </div>
          <h1 className="mt-3 text-[23px] font-bold tracking-tight">Set New Password</h1>
          <p className="mt-1 text-[13px] text-[var(--text-secondary)]">
            {fromLink
              ? "Your link is ready. Choose a strong new password."
              : "Paste your reset token or request a fresh link."}
          </p>
        </div>
        {done ? (
          <div className="mt-6 space-y-4 text-center">
            <CheckCircle2 className="mx-auto h-12 w-12 text-[var(--success)]" />
            <p className="text-[14px] text-[var(--text-secondary)]">
              Your password has been updated. All previous sessions and API keys were signed out for your security.
            </p>
            <Link href="/login" className="ios-btn-primary block w-full rounded-full py-2.5 text-[14.5px]">
              Sign In with New Password
            </Link>
          </div>
        ) : (
          <form onSubmit={submit} className="mt-6 space-y-3.5">
            {!fromLink && (
              <input
                type="text"
                required
                value={token}
                onChange={(e) => setToken(e.target.value)}
                placeholder="Reset token"
                className="ios-input w-full px-3.5 py-2.5 text-[13px] font-mono"
              />
            )}
            <div className="relative">
              <input
                type={showPassword ? "text" : "password"}
                required
                minLength={8}
                autoComplete="new-password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder="New password (8+ chars, letter & number)"
                className="ios-input w-full px-3.5 py-2.5 pr-10 text-[15px]"
              />
              <button
                type="button"
                onClick={() => setShowPassword((v) => !v)}
                aria-label={showPassword ? "Hide new password" : "Show new password"}
                className="absolute right-3 top-1/2 -translate-y-1/2 text-[var(--text-tertiary)] hover:text-[var(--text-primary)]"
              >
                {showPassword ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
              </button>
            </div>
            <div className="relative">
              <input
                type={showConfirm ? "text" : "password"}
                required
                minLength={8}
                autoComplete="new-password"
                value={confirm}
                onChange={(e) => setConfirm(e.target.value)}
                placeholder="Confirm new password"
                className="ios-input w-full px-3.5 py-2.5 pr-10 text-[15px]"
              />
              <button
                type="button"
                onClick={() => setShowConfirm((v) => !v)}
                aria-label={showConfirm ? "Hide confirm password" : "Show confirm password"}
                className="absolute right-3 top-1/2 -translate-y-1/2 text-[var(--text-tertiary)] hover:text-[var(--text-primary)]"
              >
                {showConfirm ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
              </button>
            </div>
            <p className="text-[12px] text-[var(--text-tertiary)]">
              Updating your password signs out all existing sessions and revokes API keys.
            </p>
            {error && (
              <div className="space-y-1.5 rounded-2xl bg-[var(--danger-soft)] px-3.5 py-2.5 text-[12.5px] font-medium text-[var(--danger)]">
                <p>{error}</p>
                <Link href="/forgot-password" className="inline-block text-[var(--accent)] hover:underline">
                  Request a new password change link
                </Link>
              </div>
            )}
            <button type="submit" disabled={loading} className="ios-btn-primary flex w-full items-center justify-center gap-2 rounded-full py-2.5 text-[14.5px] disabled:opacity-60">
              {loading && <Loader2 className="h-4 w-4 animate-spin" />}
              Update Password
            </button>
          </form>
        )}
      </div>
    </div>
  );
}

export default function ResetPasswordPage() {
  return (
    <Suspense fallback={null}>
      <ResetInner />
    </Suspense>
  );
}
