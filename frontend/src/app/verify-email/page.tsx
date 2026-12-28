"use client";

import React, { Suspense, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { CheckCircle2, Loader2, XCircle } from "lucide-react";
import { useAuth, useToast } from "@/components/providers";
import { ThemeToggle } from "@/components/ui/theme-toggle";
import { apiFetch } from "@/lib/api";
import { normalizeUser } from "@/lib/backend";
import type { User } from "@/lib/types";

interface VerifyResponse {
  message: string;
  email_verified?: boolean;
  auto_signed_in?: boolean;
  user?: User;
}

function VerifyInner() {
  const router = useRouter();
  const params = useSearchParams();
  const { setUser, refreshUser } = useAuth();
  const { toast } = useToast();

  const [state, setState] = useState<"loading" | "ok" | "error">("loading");
  const [message, setMessage] = useState("Verifying your email…");
  const [autoSignedIn, setAutoSignedIn] = useState(false);
  const [resendEmail, setResendEmail] = useState("");
  const [resending, setResending] = useState(false);
  const [resendCooldown, setResendCooldown] = useState(0);
  const startedRef = useRef(false);

  useEffect(() => {
    if (resendCooldown <= 0) return;
    const t = window.setTimeout(() => setResendCooldown((v) => Math.max(0, v - 1)), 1000);
    return () => window.clearTimeout(t);
  }, [resendCooldown]);

  useEffect(() => {
    if (startedRef.current) return;
    startedRef.current = true;
    const token = params.get("token");
    // Strip the one-time token from the URL bar immediately to prevent history/screenshot leaks.
    if (typeof window !== "undefined" && token) {
      window.history.replaceState({}, "", "/verify-email");
    }
    if (!token) {
      setState("error");
      setMessage("This verification link is missing its token.");
      return;
    }
    apiFetch<VerifyResponse>("/api/v1/auth/verify-email", {
      method: "POST",
      body: JSON.stringify({ token }),
    })
      .then(async (res) => {
        setState("ok");
        setMessage(res.message || "Your email address has been verified.");
        if (res.auto_signed_in && res.user) {
          setAutoSignedIn(true);
          const signedIn = normalizeUser(res.user as unknown as Record<string, unknown>);
          setUser(signedIn);
          await refreshUser();
          toast("Email verified! Welcome to PDF Chatbot.", "success");
          window.setTimeout(() => router.replace("/dashboard"), 700);
        }
      })
      .catch((err) => {
        setState("error");
        setMessage((err as Error).message || "This verification link is invalid or has expired.");
      });
  }, [params, refreshUser, router, setUser, toast]);

  const handleResend = async (e: React.FormEvent) => {
    e.preventDefault();
    const clean = resendEmail.trim().toLowerCase();
    if (!clean || resending || resendCooldown > 0) return;
    setResending(true);
    try {
      const res = await apiFetch<{ message: string }>("/api/v1/auth/verify-email/resend", {
        method: "POST",
        body: JSON.stringify({ email: clean }),
      });
      setResendCooldown(60);
      toast(res.message || "If an unverified account exists, a new link was sent.", "success");
    } catch (err) {
      toast((err as Error).message || "Could not resend verification email.", "error");
    } finally {
      setResending(false);
    }
  };

  return (
    <div className="relative flex min-h-screen items-center justify-center auth-ambient px-4">
      <ThemeToggle className="absolute right-5 top-5" />
      <div className="ios-card flex w-full max-w-[420px] flex-col items-center gap-4 rounded-[20px] p-8 text-center">
        <h1 className="text-[22px] font-bold tracking-tight">Email Verification</h1>
        {state === "loading" && <Loader2 className="h-6 w-6 animate-spin text-[var(--accent)]" />}
        {state === "ok" && <CheckCircle2 className="h-10 w-10 text-[var(--success)]" />}
        {state === "error" && <XCircle className="h-10 w-10 text-[var(--danger)]" />}
        <p className="text-[14px] text-[var(--text-secondary)]">{message}</p>

        {state === "error" && (
          <form onSubmit={handleResend} className="mt-1 flex w-full flex-col gap-2.5 text-left">
            <input
              type="email"
              required
              autoComplete="email"
              value={resendEmail}
              onChange={(e) => setResendEmail(e.target.value)}
              placeholder="Enter your email for a new link"
              className="ios-input w-full px-4 py-2.5 text-[14px]"
            />
            <button
              type="submit"
              disabled={resending || resendCooldown > 0}
              className="ios-btn-primary w-full rounded-full px-5 py-2.5 text-[13.5px] disabled:opacity-60"
            >
              {resending
                ? "Sending…"
                : resendCooldown > 0
                  ? `Resend available in ${resendCooldown}s`
                  : "Send new verification link"}
            </button>
          </form>
        )}

        <Link
          href={autoSignedIn ? "/dashboard" : "/login"}
          className={
            state === "error"
              ? "text-[13px] font-medium text-[var(--accent)] hover:underline"
              : "ios-btn-primary rounded-full px-5 py-2 text-[13.5px]"
          }
        >
          {autoSignedIn ? "Open Dashboard" : "Go to Sign In"}
        </Link>
      </div>
    </div>
  );
}

export default function VerifyEmailPage() {
  return (
    <Suspense fallback={null}>
      <VerifyInner />
    </Suspense>
  );
}
