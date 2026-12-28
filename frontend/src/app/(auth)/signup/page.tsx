"use client";

import React, { useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { CheckCircle2, Eye, EyeOff, Loader2, MailCheck } from "lucide-react";
import { useAuth, useToast } from "@/components/providers";
import { AuthShell } from "@/components/auth/AuthShell";
import { MfaChallengeForm } from "@/components/auth/MfaChallengeForm";
import { apiFetch } from "@/lib/api";
import { firebaseLogin, normalizeUser } from "@/lib/backend";
import {
  consumeFirebaseRedirectResult,
  firebaseEmailSignUp,
  firebaseResendVerificationEmail,
  isFirebaseConfigured,
  preloadFirebaseAuth,
  startFirebaseGoogleSignIn,
} from "@/lib/firebase";
import type { User } from "@/lib/types";

const REDIRECT_CTX_KEY = "pdfchat_fb_redirect_ctx";

function GoogleLogo() {
  return (
    <svg className="h-[17px] w-[17px]" viewBox="0 0 24 24" aria-hidden="true">
      <path fill="#4285F4" d="M23.52 12.27c0-.85-.08-1.68-.22-2.48H12v4.69h6.46a5.52 5.52 0 0 1-2.4 3.62v3h3.88c2.27-2.09 3.58-5.17 3.58-8.83Z" />
      <path fill="#34A853" d="M12 24c3.24 0 5.95-1.07 7.94-2.9l-3.88-3c-1.08.72-2.45 1.15-4.06 1.15-3.13 0-5.78-2.11-6.72-4.96H1.27v3.1A12 12 0 0 0 12 24Z" />
      <path fill="#FBBC05" d="M5.28 14.29A7.2 7.2 0 0 1 4.9 12c0-.8.14-1.57.38-2.29V6.61H1.27A12 12 0 0 0 0 12c0 1.94.46 3.77 1.27 5.39l4.01-3.1Z" />
      <path fill="#EA4335" d="M12 4.75c1.76 0 3.34.6 4.59 1.8l3.44-3.44C17.95 1.19 15.24 0 12 0A12 12 0 0 0 1.27 6.61l4.01 3.1C6.22 6.86 8.87 4.75 12 4.75Z" />
    </svg>
  );
}

export default function SignupPage() {
  const router = useRouter();
  const { setUser, refreshUser } = useAuth();
  const { toast } = useToast();

  const [fullName, setFullName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [showPw, setShowPw] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [inviteToken, setInviteToken] = useState("");
  const [firebaseBusy, setFirebaseBusy] = useState(false);
  const [firebaseConfigured, setFirebaseConfigured] = useState(false);
  const [mfaChallengeToken, setMfaChallengeToken] = useState<string | null>(null);
  const [pendingEmail, setPendingEmail] = useState<string | null>(null);
  const [pendingPassword, setPendingPassword] = useState("");
  const [pendingViaFirebase, setPendingViaFirebase] = useState(false);
  const [resending, setResending] = useState(false);
  const [resendCooldown, setResendCooldown] = useState(0);
  const redirectCheckedRef = useRef(false);
  const finishFirebaseAuthRef = useRef<(signedIn: User) => Promise<void>>(async () => {});

  useEffect(() => {
    return () => setPendingPassword("");
  }, []);

  useEffect(() => {
    if (resendCooldown <= 0) return;
    const t = window.setTimeout(() => setResendCooldown((v) => Math.max(0, v - 1)), 1000);
    return () => window.clearTimeout(t);
  }, [resendCooldown]);

  useEffect(() => {
    const token = new URLSearchParams(window.location.search).get("invite") || "";
    setInviteToken(token);
    const configured = isFirebaseConfigured();
    setFirebaseConfigured(configured);
    if (!configured) return;
    preloadFirebaseAuth().catch(() => {});
    if (redirectCheckedRef.current) return;
    redirectCheckedRef.current = true;
    consumeFirebaseRedirectResult()
      .then(async (idToken) => {
        if (!idToken) return;
        setFirebaseBusy(true);
        setError(null);
        let savedInvite = token;
        try {
          const raw = window.sessionStorage.getItem(REDIRECT_CTX_KEY);
          window.sessionStorage.removeItem(REDIRECT_CTX_KEY);
          if (!savedInvite && raw) {
            const parsed = JSON.parse(raw) as { invite?: string | null };
            if (typeof parsed.invite === "string" && parsed.invite) savedInvite = parsed.invite;
          }
        } catch {
          // ignore storage failures
        }
        try {
          const result = await firebaseLogin(idToken, savedInvite || null);
          if (result.mfa_required) {
            setMfaChallengeToken(result.mfa_token);
            return;
          }
          await finishFirebaseAuthRef.current(result.user);
        } catch (err) {
          setError((err as Error).message || "Google sign-in failed.");
        } finally {
          setFirebaseBusy(false);
        }
      })
      .catch((err) => {
        try {
          window.sessionStorage.removeItem(REDIRECT_CTX_KEY);
        } catch {
          // ignore
        }
        if (err instanceof Error && err.message) setError(err.message);
      });
  }, []);

  const finishFirebaseAuth = async (signedIn: User) => {
    const token =
      inviteToken ||
      (typeof window !== "undefined" ? new URLSearchParams(window.location.search).get("invite") : null) ||
      "";
    setUser(signedIn);
    const refreshed = await refreshUser();
    toast("Signed in with Google", "success");
    if (refreshed?.force_password_reset) {
      router.replace("/settings");
      return;
    }
    router.replace(token ? "/workspaces" : "/dashboard");
  };
  finishFirebaseAuthRef.current = finishFirebaseAuth;

  const handleFirebaseGoogle = () => {
    if (firebaseBusy) return;
    setFirebaseBusy(true);
    setError(null);
    const token =
      inviteToken ||
      (typeof window !== "undefined" ? new URLSearchParams(window.location.search).get("invite") : null) ||
      "";
    // Must stay synchronous before signInWithPopup so browsers keep the click user gesture.
    startFirebaseGoogleSignIn(() => {
      try {
        window.sessionStorage.setItem(
          REDIRECT_CTX_KEY,
          JSON.stringify({ remember: true, invite: token || null }),
        );
      } catch {
        // ignore storage failures
      }
    })
      .then(async (outcome) => {
        if (outcome.redirected) return;
        const result = await firebaseLogin(outcome.idToken, token || null);
        if (result.mfa_required) {
          setMfaChallengeToken(result.mfa_token);
          return;
        }
        await finishFirebaseAuth(result.user);
      })
      .catch((err) => {
        setError((err as Error).message || "Google sign-in failed.");
      })
      .finally(() => {
        setFirebaseBusy(false);
      });
  };

  const strength = useMemo(() => {
    let score = 0;
    if (password.length >= 8) score++;
    if (/[A-Z]/.test(password) && /[a-z]/.test(password)) score++;
    if (/\d/.test(password)) score++;
    if (/[^A-Za-z0-9]/.test(password)) score++;
    return score;
  }, [password]);

  const strengthLabel = ["Too short", "Weak", "Fair", "Good", "Strong"][strength];
  const strengthColor = ["var(--text-tertiary)", "var(--danger)", "var(--warning)", "var(--accent)", "var(--success)"][strength];

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      const token =
        inviteToken ||
        (typeof window !== "undefined" ? new URLSearchParams(window.location.search).get("invite") : null) ||
        "";
      if (isFirebaseConfigured()) {
        const cleanEmail = email.trim().toLowerCase();
        const continueUrl =
          typeof window !== "undefined"
            ? `${window.location.origin}/login${token ? `?invite=${encodeURIComponent(token)}` : ""}`
            : undefined;
        await firebaseEmailSignUp(cleanEmail, password, fullName, continueUrl);
        setPendingEmail(cleanEmail);
        setPendingPassword(password);
        setPendingViaFirebase(true);
        setResendCooldown(60);
        toast("Verification link sent via Firebase! Check your email.", "success");
        return;
      }
      const res = await apiFetch<{
        user?: User;
        verification_required?: boolean;
        email?: string;
        message?: string;
      }>("/api/v1/auth/register", {
        method: "POST",
        body: JSON.stringify({
          full_name: fullName,
          email,
          password,
          remember: true,
          ...(token ? { invite_token: token } : {}),
        }),
      });
      if (res.verification_required) {
        setPendingEmail(res.email || email.trim().toLowerCase());
        setPendingPassword("");
        setPendingViaFirebase(false);
        setResendCooldown(60);
        toast("Verification link sent! Check your email.", "success");
        return;
      }
      const signedIn = normalizeUser((res.user || {}) as unknown as Record<string, unknown>);
      setUser(signedIn);
      await refreshUser();
      toast("Account created!", "success");
      router.replace(token ? "/workspaces" : "/dashboard");
    } catch (err) {
      setError((err as Error).message || "Registration failed.");
    } finally {
      setSubmitting(false);
    }
  };

  const handleResend = async () => {
    if (!pendingEmail || resending || resendCooldown > 0) return;
    setResending(true);
    setError(null);
    try {
      if (pendingViaFirebase && pendingPassword) {
        const continueUrl =
          typeof window !== "undefined"
            ? `${window.location.origin}/login${inviteToken ? `?invite=${encodeURIComponent(inviteToken)}` : ""}`
            : undefined;
        const alreadyVerified = await firebaseResendVerificationEmail(
          pendingEmail,
          pendingPassword,
          continueUrl,
        );
        setResendCooldown(60);
        if (alreadyVerified) {
          setPendingPassword("");
          toast("Your email is already verified! You can sign in now.", "success");
        } else {
          toast("New verification link sent via Firebase! Check your inbox.", "success");
        }
        return;
      }
      const res = await apiFetch<{ message: string }>("/api/v1/auth/verify-email/resend", {
        method: "POST",
        body: JSON.stringify({ email: pendingEmail }),
      });
      setResendCooldown(60);
      toast(res.message || "Verification email sent.", "success");
    } catch (err) {
      setError((err as Error).message || "Could not resend verification email.");
    } finally {
      setResending(false);
    }
  };

  return (
    <AuthShell subtitle={pendingEmail ? "Verify your email" : "Create your account"}>
      {pendingEmail ? (
        <div className="space-y-4 rounded-[20px] border border-[var(--separator)] bg-[var(--bg-surface)]/80 p-6 text-center backdrop-blur-xl">
          <div className="mx-auto flex h-12 w-12 items-center justify-center rounded-full bg-[var(--accent-soft)] text-[var(--accent)]">
            <MailCheck className="h-6 w-6" />
          </div>
          <p className="text-[14px] leading-relaxed text-[var(--text-secondary)]">
            {pendingViaFirebase ? (
              <>
                We sent a verification link to{" "}
                <strong className="text-[var(--text-primary)]">{pendingEmail}</strong>. Open the
                link to verify your email address, then sign in below.
              </>
            ) : (
              <>
                We sent a single-use verification link to{" "}
                <strong className="text-[var(--text-primary)]">{pendingEmail}</strong>. Open the
                link to verify your email and sign straight into PDF Chatbot.
              </>
            )}
          </p>
          <p className="text-[12px] text-[var(--text-tertiary)]">
            {pendingViaFirebase
              ? "Check Spam/Promotions if you don't see it right away."
              : "The link expires in 24 hours. Check Spam/Promotions if you don't see it right away."}
          </p>
          {error && (
            <div className="rounded-2xl bg-[var(--danger-soft)] px-4 py-3 text-[12.5px] font-medium text-[var(--danger)]">
              {error}
            </div>
          )}
          <div className="flex flex-col gap-2.5 pt-1">
            <button
              type="button"
              disabled={resending || resendCooldown > 0}
              onClick={handleResend}
              className="ios-btn-primary flex w-full items-center justify-center gap-2 rounded-full px-4 py-2.5 text-[14px] disabled:opacity-60"
            >
              {resending ? <Loader2 className="h-4 w-4 animate-spin" /> : <CheckCircle2 className="h-4 w-4" />}
              {resendCooldown > 0 ? `Resend available in ${resendCooldown}s` : "Resend verification link"}
            </button>
            <Link
              href={inviteToken ? `/login?invite=${encodeURIComponent(inviteToken)}` : "/login"}
              onClick={() => setPendingPassword("")}
              className="text-[13px] font-medium text-[var(--accent)] hover:underline"
            >
              {pendingViaFirebase ? "Continue to Sign In" : "Back to Sign In"}
            </Link>
          </div>
        </div>
      ) : mfaChallengeToken ? (
        <MfaChallengeForm
          mfaToken={mfaChallengeToken}
          onSuccess={finishFirebaseAuth}
          onCancel={() => {
            setMfaChallengeToken(null);
            setError(null);
          }}
          cancelLabel="Back to sign up"
        />
      ) : (
      <>
      {firebaseConfigured && (
        <>
          <button
            type="button"
            disabled={submitting || firebaseBusy}
            onClick={handleFirebaseGoogle}
            className="flex w-full items-center justify-center gap-2.5 rounded-2xl border border-[var(--accent)]/35 bg-[var(--accent-soft)] px-4 py-3 text-[14px] font-medium text-[var(--accent)] transition hover:bg-[var(--accent-soft)]/80 active:scale-[0.985] disabled:opacity-60"
          >
            <GoogleLogo />
            <span>{firebaseBusy ? "Signing in…" : "Continue with Google"}</span>
          </button>
          <div className="my-5 flex items-center gap-3 text-[11px] font-medium uppercase tracking-[0.1em] text-[var(--text-tertiary)]">
            <span className="h-px flex-1 bg-[var(--separator)]" />
            or sign up with email
            <span className="h-px flex-1 bg-[var(--separator)]" />
          </div>
        </>
      )}
      <form onSubmit={handleSubmit} className="space-y-4">
        <div>
          <label className="mb-1.5 block text-[12px] font-medium text-[var(--text-secondary)]">
            Full name
          </label>
          <input
            type="text"
            required
            minLength={2}
            autoComplete="name"
            value={fullName}
            onChange={(e) => setFullName(e.target.value)}
            placeholder="Alex Rivera"
            className="ios-input w-full px-4 py-3 text-[15px]"
          />
        </div>

        <div>
          <label className="mb-1.5 block text-[12px] font-medium text-[var(--text-secondary)]">
            Email
          </label>
          <input
            type="email"
            required
            autoComplete="email"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            placeholder="name@example.com"
            className="ios-input w-full px-4 py-3 text-[15px]"
          />
        </div>

        <div>
          <label className="mb-1.5 block text-[12px] font-medium text-[var(--text-secondary)]">
            Password
          </label>
          <div className="relative">
            <input
              type={showPw ? "text" : "password"}
              required
              minLength={8}
              autoComplete="new-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder="At least 8 characters"
              className="ios-input w-full px-4 py-3 pr-12 text-[15px]"
            />
            <button
              type="button"
              onClick={() => setShowPw((v) => !v)}
              className="absolute right-3 top-1/2 -translate-y-1/2 rounded-lg p-1.5 text-[var(--text-tertiary)]"
              aria-label="Toggle password"
            >
              {showPw ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
            </button>
          </div>
          {password.length > 0 && (
            <div className="mt-2.5">
              <div className="flex gap-1">
                {[1, 2, 3, 4].map((step) => (
                  <div
                    key={step}
                    className="h-1 flex-1 rounded-full transition-colors"
                    style={{
                      backgroundColor: strength >= step ? strengthColor : "var(--separator)",
                    }}
                  />
                ))}
              </div>
              <p className="mt-1.5 text-[11.5px] font-medium" style={{ color: strengthColor }}>
                {strengthLabel}
              </p>
            </div>
          )}
        </div>

        {error && (
          <div className="rounded-2xl bg-[var(--danger-soft)] px-4 py-3 text-[13px] font-medium text-[var(--danger)]">
            {error}
          </div>
        )}

        <button
          type="submit"
          disabled={submitting}
          className="ios-btn-primary mt-2 flex w-full items-center justify-center gap-2 px-4 py-3 text-[15px]"
        >
          {submitting && <Loader2 className="h-4 w-4 animate-spin" />}
          Create account
        </button>
      </form>

      <p className="mt-7 text-center text-[13px] text-[var(--text-secondary)]">
        Already have an account?{" "}
        <Link
          href={inviteToken ? `/login?invite=${encodeURIComponent(inviteToken)}` : "/login"}
          className="font-medium text-[var(--accent)] hover:underline"
        >
          Sign in
        </Link>
      </p>
      </>
      )}
    </AuthShell>
  );
}
