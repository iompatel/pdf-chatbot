"use client";

import React, { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { motion } from "motion/react";
import { ArrowLeft, CheckCircle2, Loader2 } from "lucide-react";
import { ThemeToggle } from "@/components/ui/theme-toggle";
import { apiFetch } from "@/lib/api";
import { firebaseSendPasswordReset, isFirebaseConfigured } from "@/lib/firebase";

export default function ForgotPasswordPage() {
  const [email, setEmail] = useState("");
  const [token, setToken] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [step, setStep] = useState<"request" | "sent" | "reset" | "done">("request");
  const [loading, setLoading] = useState(false);
  const [resendCooldown, setResendCooldown] = useState(0);
  const [viaFirebase, setViaFirebase] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const submittingRef = useRef(false);

  useEffect(() => {
    setViaFirebase(isFirebaseConfigured());
  }, []);

  useEffect(() => {
    if (resendCooldown <= 0) return;
    const t = window.setTimeout(() => setResendCooldown((v) => Math.max(0, v - 1)), 1000);
    return () => window.clearTimeout(t);
  }, [resendCooldown]);

  const requestLink = async () => {
    if (submittingRef.current) return;
    submittingRef.current = true;
    setLoading(true);
    setError(null);
    try {
      if (isFirebaseConfigured()) {
        const continueUrl =
          typeof window !== "undefined" ? `${window.location.origin}/login` : undefined;
        await firebaseSendPasswordReset(email.trim(), continueUrl);
        setMessage("If an account exists for that email, we've sent a password reset link.");
        setResendCooldown(60);
        setStep("sent");
        return;
      }
      const res = await apiFetch<{ message: string; reset_token?: string }>(
        "/api/v1/auth/forgot-password",
        { method: "POST", body: JSON.stringify({ email: email.trim() }) },
      );
      setMessage(res.message);
      setResendCooldown(60);
      if (res.reset_token) {
        setToken(res.reset_token);
        setStep("reset");
      } else {
        setStep("sent");
      }
    } catch (err) {
      setError((err as Error).message);
    } finally {
      submittingRef.current = false;
      setLoading(false);
    }
  };

  const handleRequest = async (e: React.FormEvent) => {
    e.preventDefault();
    await requestLink();
  };

  const handleReset = async (e: React.FormEvent) => {
    e.preventDefault();
    if (submittingRef.current) return;
    submittingRef.current = true;
    setLoading(true);
    setError(null);
    try {
      await apiFetch("/api/v1/auth/reset-password", {
        method: "POST",
        body: JSON.stringify({ token, password: newPassword }),
      });
      setStep("done");
    } catch (err) {
      setError((err as Error).message);
    } finally {
      submittingRef.current = false;
      setLoading(false);
    }
  };

  return (
    <div className="relative flex min-h-screen items-center justify-center auth-ambient px-4 py-10">
      <ThemeToggle className="absolute right-5 top-5" />
      <motion.div
        initial={{ opacity: 0, y: 18 }}
        animate={{ opacity: 1, y: 0 }}
        className="w-full max-w-[420px] ios-card rounded-[20px] p-7 sm:p-8"
      >
        <Link href="/login" className="inline-flex items-center gap-1.5 text-[13px] font-medium text-[var(--accent)] hover:underline">
          <ArrowLeft className="h-3.5 w-3.5" />
          Back to Sign In
        </Link>

        <div className="mt-4 flex flex-col items-center text-center">
          <h1 className="mt-3 text-[23px] font-bold tracking-tight">Reset Password</h1>
        </div>

        {step === "request" && (
          <form onSubmit={handleRequest} className="mt-6 space-y-4">
            <p className="text-center text-[13.5px] text-[var(--text-secondary)]">
              {viaFirebase
                ? "Enter your email to receive a password reset link from Firebase."
                : "Enter your email to receive a single-use password change link (expires in 30 minutes)."}
            </p>
            <input
              type="email"
              required
              autoComplete="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="name@example.com"
              className="ios-input w-full px-3.5 py-2.5 text-[15px]"
            />
            {error && <p className="text-[13px] text-[var(--danger)]">{error}</p>}
            <button type="submit" disabled={loading} className="ios-btn-primary flex w-full items-center justify-center gap-2 rounded-full py-3 text-[15px] disabled:opacity-60">
              {loading && <Loader2 className="h-4 w-4 animate-spin" />}
              Send Reset Link
            </button>
          </form>
        )}

        {step === "sent" && (
          <div className="mt-6 text-center space-y-4">
            <CheckCircle2 className="mx-auto h-12 w-12 text-[var(--success)]" />
            <p className="text-[14px] text-[var(--text-secondary)]">
              {message || "If an account exists for that email, we've sent a password reset link."}
            </p>
            <p className="text-[12px] text-[var(--text-tertiary)]">
              {viaFirebase
                ? "Check Spam/Promotions if you don't see it right away."
                : "The single-use link expires in 30 minutes. Check Spam/Promotions if you don't see it right away."}
            </p>
            {error && <p className="text-[12.5px] text-[var(--danger)]">{error}</p>}
            <button
              type="button"
              disabled={loading || resendCooldown > 0}
              onClick={requestLink}
              className="ios-btn-secondary w-full rounded-full py-2.5 text-[13.5px] disabled:opacity-60"
            >
              {loading
                ? "Sending…"
                : resendCooldown > 0
                  ? `Resend available in ${resendCooldown}s`
                  : "Resend link"}
            </button>
            <Link href="/login" className="ios-btn-primary block w-full rounded-full py-3 text-[15px]">
              Back to Sign In
            </Link>
          </div>
        )}

        {step === "reset" && (
          <form onSubmit={handleReset} className="mt-6 space-y-3.5">
            {message && (
              <div className="rounded-xl bg-[var(--accent-soft)] px-3.5 py-2.5 text-[12.5px] text-[var(--accent)]">
                {message}
              </div>
            )}
            <input
              type="text"
              required
              value={token}
              onChange={(e) => setToken(e.target.value)}
              placeholder="Reset token"
              className="ios-input w-full px-3.5 py-2.5 text-[13.5px] font-mono"
            />
            <input
              type="password"
              required
              minLength={8}
              value={newPassword}
              onChange={(e) => setNewPassword(e.target.value)}
              placeholder="New password (8+ characters)"
              className="ios-input w-full px-3.5 py-2.5 text-[15px]"
            />
            {error && <p className="text-[13px] text-[var(--danger)]">{error}</p>}
            <button type="submit" disabled={loading} className="ios-btn-primary flex w-full items-center justify-center gap-2 py-3 text-[15px]">
              {loading && <Loader2 className="h-4 w-4 animate-spin" />}
              Update Password
            </button>
          </form>
        )}

        {step === "done" && (
          <div className="mt-6 text-center space-y-4">
            <CheckCircle2 className="mx-auto h-12 w-12 text-[var(--success)]" />
            <p className="text-[14px] text-[var(--text-secondary)]">
              Your password has been updated. Sign in with your new password.
            </p>
            <Link href="/login" className="ios-btn-primary block w-full py-3 text-[15px]">
              Go to Sign In
            </Link>
          </div>
        )}
      </motion.div>
    </div>
  );
}
