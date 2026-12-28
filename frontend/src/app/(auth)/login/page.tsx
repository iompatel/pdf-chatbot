"use client";

import React, { Suspense, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Check, Copy, Loader2 } from "lucide-react";
import { useAuth, useToast } from "@/components/providers";
import { ModalSheet } from "@/components/ui/primitives";
import { AuthShell } from "@/components/auth/AuthShell";
import { MfaChallengeForm } from "@/components/auth/MfaChallengeForm";
import Loader from "@/components/kokonutui/loader";
import { ApiError, apiFetch } from "@/lib/api";
import { acceptWorkspaceInvite, firebaseLogin, getGoogleAuthInfo, normalizeUser, startGoogleOAuth } from "@/lib/backend";
import {
  consumeFirebaseRedirectResult,
  firebaseEmailSignIn,
  firebaseResendVerificationEmail,
  isFirebaseConfigured,
  isFirebaseCredentialFallbackError,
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

function LoginFormInner() {
  const router = useRouter();
  const params = useSearchParams();
  const { user, loading, refreshUser, setUser } = useAuth();
  const { toast } = useToast();

  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [showPw, setShowPw] = useState(false);
  const [remember, setRemember] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [googleInfo, setGoogleInfo] = useState<{
    configured: boolean;
    redirect_uri: string;
    js_origin: string;
  } | null>(null);
  const fallbackRedirectUri =
    typeof window !== "undefined" ? `${window.location.origin}/auth/callback/google` : "";
  const [googleSheet, setGoogleSheet] = useState(false);
  const [copiedUri, setCopiedUri] = useState(false);
  const [mfaRequired, setMfaRequired] = useState(false);
  const [mfaCode, setMfaCode] = useState("");
  const [useRecovery, setUseRecovery] = useState(false);
  const [mfaChallengeToken, setMfaChallengeToken] = useState<string | null>(null);
  const [needsVerification, setNeedsVerification] = useState(false);
  const [verifyViaFirebase, setVerifyViaFirebase] = useState(false);
  const [resendingVerify, setResendingVerify] = useState(false);
  const [resendCooldown, setResendCooldown] = useState(0);
  const [firebaseBusy, setFirebaseBusy] = useState(false);
  const [firebaseConfigured, setFirebaseConfigured] = useState(false);
  const inviteAcceptedRef = useRef<string | null>(null);
  const redirectCheckedRef = useRef(false);

  useEffect(() => {
    if (resendCooldown <= 0) return;
    const t = window.setTimeout(() => setResendCooldown((v) => Math.max(0, v - 1)), 1000);
    return () => window.clearTimeout(t);
  }, [resendCooldown]);

  const finishSignedInRef = useRef<(signedIn: User, welcomeLabel: string, inviteAlreadyHandled?: boolean) => Promise<void>>(async () => {});

  useEffect(() => {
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
        let savedRemember = true;
        let savedInvite: string | null = params.get("invite");
        try {
          const raw = window.sessionStorage.getItem(REDIRECT_CTX_KEY);
          window.sessionStorage.removeItem(REDIRECT_CTX_KEY);
          if (raw) {
            const parsed = JSON.parse(raw) as { remember?: boolean; invite?: string | null };
            if (typeof parsed.remember === "boolean") savedRemember = parsed.remember;
            if (!savedInvite && typeof parsed.invite === "string" && parsed.invite) savedInvite = parsed.invite;
          }
        } catch {
          // ignore storage failures
        }
        try {
          const result = await firebaseLogin(idToken, savedInvite, savedRemember);
          if (result.mfa_required) {
            setMfaChallengeToken(result.mfa_token);
            return;
          }
          await finishSignedInRef.current(result.user, "Signed in with Google", Boolean(savedInvite));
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
  }, [params]);

  useEffect(() => {
    if (loading || !user) return;
    const inviteToken = params.get("invite");
    if (!inviteToken) {
      router.replace(user.force_password_reset ? "/settings" : "/dashboard");
      return;
    }
    if (inviteAcceptedRef.current === inviteToken) return;
    inviteAcceptedRef.current = inviteToken;
    acceptWorkspaceInvite(inviteToken)
      .then(() => {
        toast("Workspace invite accepted", "success");
        router.replace(user.force_password_reset ? "/settings" : "/workspaces");
      })
      .catch((err) => {
        const msg = (err as Error).message || "";
        const already = msg.toLowerCase().includes("already");
        if (!already) {
          toast(msg || "Could not accept workspace invite.", "error");
        }
        router.replace(
          user.force_password_reset ? "/settings" : already ? "/workspaces" : "/dashboard",
        );
      });
  }, [user, loading, params, router, toast]);

  useEffect(() => {
    getGoogleAuthInfo().then(setGoogleInfo).catch(() => {});
  }, []);

  useEffect(() => {
    const gStatus = params.get("google");
    if (gStatus === "not_configured") setGoogleSheet(true);
    else if (gStatus === "cancelled") toast("Google sign-in was cancelled", "info");
    else if (gStatus === "failed" || gStatus === "invalid_state") toast("Google sign-in failed. Please try again.", "error");
    else if (gStatus === "unverified_email") toast("Google email must be verified.", "error");
  }, [params, toast]);

  const finishSignedIn = async (signedIn: User, welcomeLabel: string, inviteAlreadyHandled = false) => {
    setUser(signedIn);
    const refreshed = await refreshUser();
    const inviteToken = params.get("invite");
    let acceptedInvite = inviteAlreadyHandled && Boolean(inviteToken);
    if (inviteToken && !inviteAlreadyHandled && inviteAcceptedRef.current !== inviteToken) {
      inviteAcceptedRef.current = inviteToken;
      try {
        await acceptWorkspaceInvite(inviteToken);
        acceptedInvite = true;
      } catch (inviteErr) {
        const msg = (inviteErr as Error).message || "";
        if (msg.toLowerCase().includes("already")) {
          acceptedInvite = true;
        } else {
          toast(msg || "Could not accept workspace invite.", "error");
        }
      }
    }
    toast(welcomeLabel, "success");
    if (refreshed?.force_password_reset) {
      router.replace("/settings");
      return;
    }
    if (refreshed && refreshed.email_verified === false) {
      toast("Check your email and verify your address before continuing.", "info");
      router.replace("/settings");
      return;
    }
    router.replace(acceptedInvite ? "/workspaces" : "/dashboard");
  };
  finishSignedInRef.current = finishSignedIn;

  const submitCredentials = async (em: string, pw: string) => {
    setError(null);
    setNeedsVerification(false);
    setVerifyViaFirebase(false);
    setSubmitting(true);
    try {
      if (isFirebaseConfigured() && !mfaRequired) {
        let fbOutcome: { verified: true; idToken: string } | { verified: false } | null = null;
        try {
          fbOutcome = await firebaseEmailSignIn(em, pw);
        } catch (fbErr) {
          if (!isFirebaseCredentialFallbackError(fbErr)) {
            throw fbErr;
          }
          // Fall through to backend password auth for legacy/non-Firebase accounts.
        }
        if (fbOutcome) {
          if (!fbOutcome.verified) {
            setNeedsVerification(true);
            setVerifyViaFirebase(true);
            setError("Please verify your email address before signing in. Open the link we sent to your inbox, or resend it below.");
            return;
          }
          const inviteToken = params.get("invite");
          const result = await firebaseLogin(fbOutcome.idToken, inviteToken, remember);
          if (result.mfa_required) {
            setMfaChallengeToken(result.mfa_token);
            return;
          }
          const firstName = (result.user.full_name || "there").split(" ")[0];
          await finishSignedIn(result.user, `Welcome back, ${firstName}!`, Boolean(inviteToken));
          return;
        }
      }
      const res = await apiFetch<{ user: User }>("/api/v1/auth/login", {
        method: "POST",
        body: JSON.stringify({
          email: em,
          password: pw,
          remember,
          ...(mfaRequired && mfaCode.trim()
            ? useRecovery
              ? { recovery_code: mfaCode.trim() }
              : { mfa_code: mfaCode.trim() }
            : {}),
        }),
      });
      const signedIn = normalizeUser(res.user as unknown as Record<string, unknown>);
      setMfaRequired(false);
      setMfaCode("");
      setUseRecovery(false);
      const firstName = (signedIn.full_name || "there").split(" ")[0];
      await finishSignedIn(signedIn, `Welcome back, ${firstName}!`);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401 && err.message.trim().toLowerCase() === "mfa_required") {
        setMfaRequired(true);
        setError(null);
        return;
      }
      if (err instanceof ApiError && err.status === 403 && err.message.toLowerCase().includes("verify your email")) {
        setNeedsVerification(true);
      }
      setError((err as Error).message || "Sign in failed.");
    } finally {
      setSubmitting(false);
    }
  };

  const handleResendVerification = async () => {
    const cleanEmail = email.trim().toLowerCase();
    if (!cleanEmail || resendingVerify || resendCooldown > 0) return;
    setResendingVerify(true);
    try {
      if (verifyViaFirebase && password) {
        const inviteToken = params.get("invite");
        const continueUrl =
          typeof window !== "undefined"
            ? `${window.location.origin}/login${inviteToken ? `?invite=${encodeURIComponent(inviteToken)}` : ""}`
            : undefined;
        const alreadyVerified = await firebaseResendVerificationEmail(cleanEmail, password, continueUrl);
        setResendCooldown(60);
        if (alreadyVerified) {
          toast("Your email is verified! Click Sign In again.", "success");
        } else {
          toast("Verification link sent via Firebase! Check your inbox.", "success");
        }
        return;
      }
      const res = await apiFetch<{ message: string }>("/api/v1/auth/verify-email/resend", {
        method: "POST",
        body: JSON.stringify({ email: cleanEmail }),
      });
      setResendCooldown(60);
      toast(res.message || "Verification email sent.", "success");
    } catch (err) {
      toast((err as Error).message || "Could not resend verification email.", "error");
    } finally {
      setResendingVerify(false);
    }
  };

  const handleFirebaseGoogle = () => {
    if (firebaseBusy) return;
    setFirebaseBusy(true);
    setError(null);
    const inviteToken = params.get("invite");
    // Must stay synchronous before signInWithPopup so browsers keep the click user gesture.
    startFirebaseGoogleSignIn(() => {
      try {
        window.sessionStorage.setItem(
          REDIRECT_CTX_KEY,
          JSON.stringify({ remember, invite: inviteToken || null }),
        );
      } catch {
        // ignore storage failures
      }
    })
      .then(async (outcome) => {
        if (outcome.redirected) return;
        const result = await firebaseLogin(outcome.idToken, inviteToken, remember);
        if (result.mfa_required) {
          setMfaChallengeToken(result.mfa_token);
          return;
        }
        await finishSignedIn(result.user, "Signed in with Google", Boolean(inviteToken));
      })
      .catch((err) => {
        setError((err as Error).message || "Google sign-in failed.");
      })
      .finally(() => {
        setFirebaseBusy(false);
      });
  };

  const handleGoogleClick = () => {
    if (firebaseBusy || submitting) return;
    if (firebaseConfigured || isFirebaseConfigured()) {
      if (!firebaseConfigured) setFirebaseConfigured(true);
      handleFirebaseGoogle();
      return;
    }
    if (!googleInfo?.configured) {
      setGoogleSheet(true);
      return;
    }
    startGoogleOAuth()
      .then((url) => {
        if (url) {
          try {
            const parsed = new URL(url);
            if (parsed.protocol !== "https:" || parsed.hostname !== "accounts.google.com") {
              throw new Error("Unexpected OAuth URL");
            }
            window.location.assign(parsed.toString());
          } catch {
            toast("Google sign-in returned an unexpected URL.", "error");
          }
        } else {
          setGoogleSheet(true);
        }
      })
      .catch((err) => {
        toast((err as Error).message || "Couldn't start Google sign-in.", "error");
      });
  };

  const handleCopy = async (text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedUri(true);
      toast("Copied Redirect URI", "success");
      setTimeout(() => setCopiedUri(false), 1800);
    } catch {
      toast("Could not copy Redirect URI", "error");
    }
  };

  return (
    <>
      <AuthShell subtitle="Sign in">
        {mfaChallengeToken ? (
          <MfaChallengeForm
            mfaToken={mfaChallengeToken}
            onSuccess={(signedIn) => finishSignedIn(signedIn, "Signed in with Google", Boolean(params.get("invite")))}
            onCancel={() => {
              setMfaChallengeToken(null);
              setError(null);
            }}
            cancelLabel="Back to sign in"
          />
        ) : (
        <>
        <div className="space-y-2.5">
          <button
            type="button"
            disabled={submitting || firebaseBusy}
            onClick={handleGoogleClick}
            className="flex w-full items-center justify-center gap-2.5 rounded-2xl border border-[var(--separator)] bg-[var(--bg-surface)]/80 px-4 py-3 text-[14px] font-medium text-[var(--text-primary)] backdrop-blur-xl transition hover:bg-[var(--bg-surface)] active:scale-[0.985] disabled:opacity-60"
          >
            {firebaseBusy ? <Loader2 className="h-4 w-4 animate-spin" /> : <GoogleLogo />}
            <span>{firebaseBusy ? "Signing in…" : "Continue with Google"}</span>
          </button>
        </div>

        <div className="my-6 flex items-center gap-3 text-[11px] font-medium uppercase tracking-[0.1em] text-[var(--text-tertiary)]">
          <span className="h-px flex-1 bg-[var(--separator)]" />
          or continue with email
          <span className="h-px flex-1 bg-[var(--separator)]" />
        </div>

        <form onSubmit={(e) => { e.preventDefault(); submitCredentials(email, password); }} className="space-y-4">
          <div>
            <label className="mb-1.5 block text-[12px] font-medium text-[var(--text-secondary)]">
              Email
            </label>
            <input
              type="email"
              required
              autoComplete="email"
              value={email}
              onChange={(e) => {
                setEmail(e.target.value);
                if (mfaRequired) {
                  setMfaRequired(false);
                  setMfaCode("");
                  setUseRecovery(false);
                }
              }}
              placeholder="name@studio.com"
              className="ios-input w-full px-4 py-3 text-[15px]"
            />
          </div>

          <div>
            <div className="mb-1.5 flex items-center justify-between">
              <label className="block text-[12px] font-medium text-[var(--text-secondary)]">
                Password
              </label>
              <Link href="/forgot-password" className="text-[12px] font-medium text-[var(--accent)] transition hover:opacity-70">
                Forgot password?
              </Link>
            </div>
            <div className="relative">
              <input
                type={showPw ? "text" : "password"}
                required
                autoComplete="current-password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder="Enter your password"
                className="ios-input w-full px-4 py-3 pr-16 text-[15px]"
              />
              <button
                type="button"
                onClick={() => setShowPw((v) => !v)}
                className="absolute right-3 top-1/2 -translate-y-1/2 text-[12px] font-medium text-[var(--accent)] transition hover:opacity-70"
              >
                {showPw ? "Hide" : "Show"}
              </button>
            </div>
          </div>

          <label className="flex cursor-pointer items-center gap-2 text-[13px] text-[var(--text-secondary)]">
            <input
              type="checkbox"
              checked={remember}
              onChange={(e) => setRemember(e.target.checked)}
              className="h-4 w-4 rounded accent-[var(--accent)]"
            />
            Remember me on this device
          </label>

          {mfaRequired && (
            <div className="space-y-2 rounded-2xl border border-[var(--separator)] bg-[var(--bg-secondary)]/60 p-4">
              <p className="text-[12.5px] font-semibold text-[var(--text-primary)]">
                Two-factor authentication required
              </p>
              <input
                type="text"
                inputMode={useRecovery ? "text" : "numeric"}
                value={mfaCode}
                onChange={(e) => setMfaCode(e.target.value)}
                placeholder={useRecovery ? "Recovery code" : "6-digit authenticator code"}
                className="ios-input w-full px-3.5 py-2.5 text-[14px]"
              />
              <button
                type="button"
                onClick={() => setUseRecovery((v) => !v)}
                className="text-[12px] font-medium text-[var(--accent)] hover:underline"
              >
                {useRecovery ? "Use authenticator code instead" : "Use a recovery code instead"}
              </button>
            </div>
          )}

          {error && (
            <div className={needsVerification
              ? "space-y-2.5 rounded-2xl border border-[var(--warning)]/35 bg-[var(--warning-soft)] px-4 py-3 text-[13px] text-[var(--text-primary)]"
              : "rounded-2xl bg-[var(--danger-soft)] px-4 py-3 text-[13px] font-medium text-[var(--danger)]"
            }>
              <p className="font-medium">{error}</p>
              {needsVerification && email.trim() && (
                <button
                  type="button"
                  disabled={resendingVerify || resendCooldown > 0}
                  onClick={handleResendVerification}
                  className="text-[12.5px] font-semibold text-[var(--accent)] hover:underline disabled:opacity-60"
                >
                  {resendingVerify
                    ? "Sending…"
                    : resendCooldown > 0
                      ? `Resend available in ${resendCooldown}s`
                      : "Resend verification link"}
                </button>
              )}
            </div>
          )}

          <button
            type="submit"
            disabled={submitting}
            className="ios-btn-primary mt-1 flex w-full items-center justify-center gap-2 px-4 py-3 text-[15px]"
          >
            {submitting && <Loader2 className="h-4 w-4 animate-spin" />}
            Sign In
          </button>
        </form>

        <div className="mt-7 flex flex-col items-center gap-3.5">
          <p className="text-[13px] text-[var(--text-secondary)]">
            New here?{" "}
            <Link
              href={params.get("invite") ? `/signup?invite=${encodeURIComponent(params.get("invite") || "")}` : "/signup"}
              className="font-medium text-[var(--accent)] hover:underline"
            >
              Create account
            </Link>
          </p>
        </div>
        </>
        )}
      </AuthShell>

      <ModalSheet
        open={googleSheet}
        onClose={() => setGoogleSheet(false)}
        title="Enable Continue with Google"
        subtitle="OAuth 2.0 + PKCE backend is ready — paste your Google Cloud keys."
      >
        <div className="space-y-4 text-[13.5px] leading-relaxed">
          <ol className="list-decimal space-y-2 pl-5 text-[var(--text-secondary)]">
            <li>Open Google Cloud Console → <strong className="text-[var(--text-primary)]">Google Auth Platform</strong> → Create an <strong className="text-[var(--text-primary)]">OAuth Client ID (Web app)</strong>.</li>
            <li>Add your Gmail under <strong className="text-[var(--text-primary)]">Test users</strong>.</li>
            <li>Add this exact Redirect URI:</li>
          </ol>
          <div className="flex items-center gap-2 rounded-2xl bg-[var(--bg-secondary)] p-3 border border-[var(--separator)]">
            <code className="flex-1 truncate text-[12px]">
              {googleInfo?.redirect_uri || fallbackRedirectUri}
            </code>
            <button
              onClick={() => handleCopy(googleInfo?.redirect_uri || fallbackRedirectUri)}
              className="flex shrink-0 items-center gap-1 rounded-xl bg-[var(--bg-surface)] px-2.5 py-1.5 text-[12px] font-semibold border border-[var(--separator)]"
            >
              {copiedUri ? <Check className="h-3.5 w-3.5 text-[var(--success)]" /> : <Copy className="h-3.5 w-3.5" />}
              Copy
            </button>
          </div>
          <div className="rounded-2xl bg-[var(--bg-secondary)] p-3.5 text-[12px] font-mono border border-[var(--separator)]">
            <p className="text-[var(--text-tertiary)]"># backend/.env</p>
            <p>OAUTH_GOOGLE_CLIENT_ID=your-id.apps.googleusercontent.com</p>
            <p>OAUTH_GOOGLE_CLIENT_SECRET=your-secret</p>
          </div>
          <button onClick={() => setGoogleSheet(false)} className="ios-btn-primary w-full rounded-full py-2.5 text-[14px]">
            Got it
          </button>
        </div>
      </ModalSheet>
    </>
  );
}

export default function LoginPage() {
  return (
    <Suspense
      fallback={
        <div className="auth-ambient flex min-h-screen items-center justify-center">
          <Loader size="sm" title="Preparing sign in" subtitle="" />
        </div>
      }
    >
      <LoginFormInner />
    </Suspense>
  );
}
