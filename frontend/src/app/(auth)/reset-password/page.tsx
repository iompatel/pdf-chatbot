"use client";

import React, { Suspense, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { ArrowLeft, CheckCircle2, Loader2 } from "lucide-react";
import { ThemeToggle } from "@/components/ui/theme-toggle";
import { apiFetch } from "@/lib/api";

function ResetInner() {
  const params = useSearchParams();
  const [token, setToken] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState(false);
  const submittingRef = useRef(false);

  useEffect(() => {
    const t = params.get("token");
    if (t) setToken(t);
  }, [params]);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (submittingRef.current) return;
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
      setDone(true);
    } catch (err) {
      setError((err as Error).message || "Could not reset password.");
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
          <h1 className="mt-3 text-[23px] font-bold tracking-tight">Set New Password</h1>
        </div>
        {done ? (
          <div className="mt-6 space-y-4 text-center">
            <CheckCircle2 className="mx-auto h-12 w-12 text-[var(--success)]" />
            <p className="text-[14px] text-[var(--text-secondary)]">Your password has been updated.</p>
            <Link href="/login" className="ios-btn-primary block w-full rounded-full py-2.5 text-[14.5px]">
              Go to Sign In
            </Link>
          </div>
        ) : (
          <form onSubmit={submit} className="mt-6 space-y-3.5">
            <input
              type="text"
              required
              value={token}
              onChange={(e) => setToken(e.target.value)}
              placeholder="Reset token"
              className="ios-input w-full px-3.5 py-2.5 text-[13px] font-mono"
            />
            <input
              type="password"
              required
              minLength={8}
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder="New password"
              className="ios-input w-full px-3.5 py-2.5 text-[15px]"
            />
            <input
              type="password"
              required
              minLength={8}
              value={confirm}
              onChange={(e) => setConfirm(e.target.value)}
              placeholder="Confirm new password"
              className="ios-input w-full px-3.5 py-2.5 text-[15px]"
            />
            {error && <p className="text-[13px] text-[var(--danger)]">{error}</p>}
            <button type="submit" disabled={loading} className="ios-btn-primary flex w-full items-center justify-center gap-2 rounded-full py-2.5 text-[14.5px]">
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
