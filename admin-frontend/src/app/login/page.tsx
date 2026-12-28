"use client";

import React, { useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { Check, Copy, Eye, EyeOff, KeyRound, Loader2, ShieldCheck } from "lucide-react";
import { useAuth, useToast } from "@/components/AdminProviders";
import { ApiError } from "@/lib/admin-api";
import { adminLogin, adminMfaEnable, adminMfaSetup } from "@/lib/admin-backend";
import type { User } from "@/lib/types";

type Step = "credentials" | "mfa_verify" | "mfa_enroll" | "recovery_codes";

export default function AdminLoginPage() {
  const router = useRouter();
  const { user, loading, completeLogin } = useAuth();
  const { toast } = useToast();

  const [step, setStep] = useState<Step>("credentials");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [showPw, setShowPw] = useState(false);
  const [mfaCode, setMfaCode] = useState("");
  const [useRecovery, setUseRecovery] = useState(false);
  const [setupToken, setSetupToken] = useState("");
  const [enrollSecret, setEnrollSecret] = useState("");
  const [enrollUri, setEnrollUri] = useState("");
  const [recoveryCodes, setRecoveryCodes] = useState<string[]>([]);
  const [enrolledUser, setEnrolledUser] = useState<User | null>(null);
  const [copied, setCopied] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const copyTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    return () => {
      if (copyTimerRef.current) clearTimeout(copyTimerRef.current);
    };
  }, []);

  useEffect(() => {
    if (!loading && user && step !== "recovery_codes") {
      router.replace("/");
    }
  }, [loading, user, step, router]);

  useEffect(() => {
    // Non-blocking warm-up so Render starts waking up while the user types credentials.
    fetch("/api/v1/admin/auth/ping", { cache: "no-store", credentials: "omit" }).catch(() => {});
  }, []);

  const copyText = async (label: string, value: string) => {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(label);
      toast(`${label} copied`, "success");
      if (copyTimerRef.current) clearTimeout(copyTimerRef.current);
      copyTimerRef.current = setTimeout(() => setCopied(null), 1800);
    } catch {
      toast(`Could not copy ${label}`, "error");
    }
  };

  const finishSignIn = (signedIn: User, mfa = true) => {
    completeLogin(signedIn, mfa);
    toast("Signed in to Admin Console", "success");
    router.replace("/");
  };

  const handleLogin = async (e: React.FormEvent) => {
    e.preventDefault();
    if (submitting) return;
    setError(null);
    setSubmitting(true);
    try {
      const payload: {
        email: string;
        password: string;
        mfa_code?: string;
        recovery_code?: string;
      } = { email: email.trim(), password };
      if (step === "mfa_verify") {
        if (useRecovery) payload.recovery_code = mfaCode.trim();
        else payload.mfa_code = mfaCode.trim();
      }
      const result = await adminLogin(payload);
      finishSignIn(result.user, result.mfa_enabled);
    } catch (err) {
      if (err instanceof ApiError) {
        if (err.status === 401 && err.message === "mfa_required") {
          setStep("mfa_verify");
          setMfaCode("");
          setError(null);
          return;
        }
        if (err.status === 403 && err.message === "mfa_setup_required" && typeof err.data?.setup_token === "string") {
          const token = err.data.setup_token;
          setSetupToken(token);
          try {
            const setup = await adminMfaSetup(token);
            setEnrollSecret(setup.secret);
            setEnrollUri(setup.otpauth_url);
            setRecoveryCodes(setup.recovery_codes);
            setMfaCode("");
            setStep("mfa_enroll");
            setError(null);
            return;
          } catch (setupErr) {
            setError((setupErr as Error).message || "Could not start 2FA setup.");
            return;
          }
        }
      }
      setError((err as Error).message || "Invalid credentials.");
    } finally {
      setSubmitting(false);
    }
  };

  const handleEnableMfa = async (e: React.FormEvent) => {
    e.preventDefault();
    if (submitting) return;
    setError(null);
    setSubmitting(true);
    try {
      const res = await adminMfaEnable(setupToken, mfaCode.trim());
      setEnrolledUser(res.user);
      setStep("recovery_codes");
    } catch (err) {
      setError((err as Error).message || "Invalid authenticator code.");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="flex min-h-screen items-center justify-center bg-[var(--bg-canvas)] px-4 py-12 text-[var(--text-primary)]">
      <div className="w-full max-w-md rounded-3xl border border-[var(--separator)] bg-[var(--bg-surface)]/90 p-7 shadow-xl backdrop-blur-xl">
        <div className="mb-6 flex flex-col items-center text-center">
          <div className="mb-3 flex h-12 w-12 items-center justify-center rounded-2xl bg-[var(--accent)] text-white shadow-sm">
            {step === "mfa_enroll" || step === "recovery_codes" ? (
              <KeyRound className="h-6 w-6" />
            ) : (
              <ShieldCheck className="h-6 w-6" />
            )}
          </div>
          <h1 className="text-[22px] font-semibold tracking-[-0.03em]">
            {step === "mfa_enroll"
              ? "Set up mandatory 2FA"
              : step === "recovery_codes"
                ? "Save your recovery codes"
                : step === "mfa_verify"
                  ? "Two-factor verification"
                  : "Staff Admin Console"}
          </h1>
          <p className="mt-1 text-[13px] text-[var(--text-secondary)]">
            {step === "mfa_enroll"
              ? "Add this setup key to Google Authenticator, Authy, or 1Password."
              : step === "recovery_codes"
                ? "Shown once. Store these safely before continuing."
                : step === "mfa_verify"
                  ? "Enter the 6-digit code from your authenticator app."
                  : "Isolated sign-in for moderators, admins, and super admins."}
          </p>
        </div>

        {(step === "credentials" || step === "mfa_verify") && (
          <form onSubmit={handleLogin} className="space-y-4">
            {step === "credentials" ? (
              <>
                <div>
                  <label className="mb-1.5 block text-[12px] font-medium text-[var(--text-secondary)]">
                    Staff email
                  </label>
                  <input
                    type="email"
                    required
                    autoComplete="username"
                    value={email}
                    onChange={(e) => setEmail(e.target.value)}
                    className="ios-input w-full px-4 py-3 text-[15px]"
                    placeholder="admin@domain.com"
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
                      autoComplete="current-password"
                      value={password}
                      onChange={(e) => setPassword(e.target.value)}
                      className="ios-input w-full px-4 py-3 pr-11 text-[15px]"
                    />
                    <button
                      type="button"
                      onClick={() => setShowPw((v) => !v)}
                      aria-label="Toggle password"
                      className="absolute right-3 top-1/2 -translate-y-1/2 p-1 text-[var(--text-tertiary)]"
                    >
                      {showPw ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
                    </button>
                  </div>
                </div>
              </>
            ) : (
              <div>
                <div className="mb-1.5 flex items-center justify-between">
                  <label className="text-[12px] font-medium text-[var(--text-secondary)]">
                    {useRecovery ? "Recovery code" : "Authenticator code"}
                  </label>
                  <button
                    type="button"
                    onClick={() => {
                      setUseRecovery((v) => !v);
                      setMfaCode("");
                    }}
                    className="text-[12px] font-medium text-[var(--accent)] hover:underline"
                  >
                    {useRecovery ? "Use 6-digit code" : "Use recovery code"}
                  </button>
                </div>
                <input
                  type="text"
                  required
                  autoFocus
                  autoComplete="one-time-code"
                  inputMode={useRecovery ? "text" : "numeric"}
                  value={mfaCode}
                  onChange={(e) => setMfaCode(e.target.value)}
                  className="ios-input w-full px-4 py-3 text-center font-mono text-[17px] tracking-[0.18em]"
                  placeholder={useRecovery ? "XXXX-XXXX" : "000000"}
                />
              </div>
            )}

            {error && (
              <div className="rounded-2xl bg-[var(--danger-soft)] px-4 py-3 text-[13px] font-medium text-[var(--danger)]">
                {error}
              </div>
            )}

            <button
              type="submit"
              disabled={submitting}
              className="ios-btn-primary flex w-full items-center justify-center gap-2 rounded-full px-4 py-3 text-[15px] font-medium"
            >
              {submitting && <Loader2 className="h-4 w-4 animate-spin" />}
              {step === "mfa_verify" ? "Verify & Sign in" : "Continue"}
            </button>

            {step === "mfa_verify" && (
              <button
                type="button"
                onClick={() => {
                  setStep("credentials");
                  setMfaCode("");
                  setError(null);
                }}
                className="w-full text-center text-[12.5px] font-medium text-[var(--text-secondary)] hover:underline"
              >
                Back to sign in
              </button>
            )}
          </form>
        )}

        {step === "mfa_enroll" && (
          <form onSubmit={handleEnableMfa} className="space-y-4">
            <div className="space-y-2 rounded-2xl border border-[var(--separator)] bg-[var(--bg-secondary)] p-3.5">
              <div className="flex items-center justify-between gap-2">
                <span className="text-[11px] font-semibold uppercase tracking-[0.08em] text-[var(--text-tertiary)]">
                  Setup key
                </span>
                <button
                  type="button"
                  onClick={() => void copyText("Setup key", enrollSecret)}
                  className="flex items-center gap-1 text-[12px] font-medium text-[var(--accent)]"
                >
                  {copied === "Setup key" ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
                  Copy
                </button>
              </div>
              <p className="break-all font-mono text-[13px] font-semibold">{enrollSecret}</p>
              <button
                type="button"
                onClick={() => void copyText("otpauth URI", enrollUri)}
                className="mt-1 inline-flex items-center gap-1 text-[11.5px] text-[var(--text-secondary)] hover:text-[var(--accent)]"
              >
                <Copy className="h-3 w-3" />
                Copy otpauth:// URI
              </button>
            </div>

            <div>
              <label className="mb-1.5 block text-[12px] font-medium text-[var(--text-secondary)]">
                Enter 6-digit code to activate
              </label>
              <input
                type="text"
                required
                inputMode="numeric"
                autoComplete="one-time-code"
                value={mfaCode}
                onChange={(e) => setMfaCode(e.target.value)}
                className="ios-input w-full px-4 py-3 text-center font-mono text-[17px] tracking-[0.2em]"
                placeholder="000000"
              />
            </div>

            {error && (
              <div className="rounded-2xl bg-[var(--danger-soft)] px-4 py-3 text-[13px] font-medium text-[var(--danger)]">
                {error}
              </div>
            )}

            <button
              type="submit"
              disabled={submitting}
              className="ios-btn-primary flex w-full items-center justify-center gap-2 rounded-full px-4 py-3 text-[15px] font-medium"
            >
              {submitting && <Loader2 className="h-4 w-4 animate-spin" />}
              Enable 2FA & Continue
            </button>
          </form>
        )}

        {step === "recovery_codes" && (
          <div className="space-y-4">
            <div className="grid grid-cols-2 gap-2 rounded-2xl border border-[var(--separator)] bg-[var(--bg-secondary)] p-4 font-mono text-[13px]">
              {recoveryCodes.map((code) => (
                <div key={code} className="rounded-lg bg-[var(--bg-surface)] px-2.5 py-1.5 text-center">
                  {code}
                </div>
              ))}
            </div>
            <button
              type="button"
              onClick={() => void copyText("Recovery codes", recoveryCodes.join("\n"))}
              className="ios-btn-secondary flex w-full items-center justify-center gap-2 rounded-full px-4 py-2.5 text-[13.5px] font-medium"
            >
              {copied === "Recovery codes" ? <Check className="h-4 w-4" /> : <Copy className="h-4 w-4" />}
              Copy all recovery codes
            </button>
            <button
              type="button"
              onClick={() => {
                if (enrolledUser) finishSignIn(enrolledUser, true);
                else router.replace("/");
              }}
              className="ios-btn-primary w-full rounded-full px-4 py-3 text-[15px] font-medium"
            >
              I saved them — enter console
            </button>
          </div>
        )}
      </div>
    </div>
  );
}
