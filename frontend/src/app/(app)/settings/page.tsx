"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import dynamic from "next/dynamic";
import { useRouter } from "next/navigation";
import { useAuth, useTheme, useToast } from "@/components/providers";
import { ModalSheet, PromptDialog, SegmentedControl, ToggleSwitch } from "@/components/ui/primitives";
import UndoButton from "@/components/kokonutui/undo-button";
import { apiFetch } from "@/lib/api";
import { firebaseSendPasswordReset, isFirebaseConfigured } from "@/lib/firebase";

const AvatarPicker = dynamic(() => import("@/components/kokonutui/avatar-picker"), {
  ssr: false,
  loading: () => (
    <div className="mx-auto flex h-[380px] w-full max-w-[360px] items-center justify-center rounded-2xl border border-[var(--separator)] text-[13px] text-[var(--text-secondary)]">
      Loading avatar picker…
    </div>
  ),
});

function parseAvatarSeed(seed: string | null | undefined, fallbackName: string): { displayName: string; variant: number } {
  if (!seed) return { displayName: fallbackName || "User", variant: 0 };
  const idx = seed.lastIndexOf(":");
  if (idx <= 0) return { displayName: fallbackName || "User", variant: 0 };
  const parsedName = seed.slice(0, idx).trim();
  const parsedVariant = Number.parseInt(seed.slice(idx + 1), 10);
  return {
    displayName: parsedName || fallbackName || "User",
    variant: Number.isFinite(parsedVariant) ? parsedVariant : 0,
  };
}
import {
  changePassword,
  deleteAccount,
  downloadAccountExport,
  listSessions,
  listShares,
  mfaDisable,
  mfaEnable,
  mfaStatus,
  requestEmailVerification,
  requestPasswordChangeLink,
  revokeSession as revokeSessionApi,
  revokeShare,
  updatePreferences,
  updateProfile,
} from "@/lib/backend";
import type { SessionInfo, ShareLinkInfo } from "@/lib/types";
import { formatRelativeTime, getInitials } from "@/lib/utils";

function safeHttpUrl(raw: string | null | undefined): string | null {
  if (!raw) return null;
  try {
    const parsed = new URL(raw.trim());
    return parsed.protocol === "https:" || parsed.protocol === "http:" ? parsed.toString() : null;
  } catch {
    return null;
  }
}

export default function SettingsPage() {
  const { user, system, setUser, refreshUser, logout } = useAuth();
  const { theme, setTheme } = useTheme();
  const { toast } = useToast();
  const router = useRouter();

  const userId = user?.id;
  const userFullName = user?.full_name || "";
  const userStrictGrounding = user?.preferences?.strict_grounding ?? true;
  const userInlineCitations = user?.preferences?.inline_citations ?? true;
  const userTopK = user?.preferences?.top_k ?? 6;
  const userAvatarUrl = safeHttpUrl(user?.avatar_url);

  const [strictGrounding, setStrictGrounding] = useState(userStrictGrounding);
  const [inlineCitations, setInlineCitations] = useState(userInlineCitations);
  const [topK, setTopK] = useState(userTopK);
  const [sessions, setSessions] = useState<SessionInfo[]>([]);
  const [sessionsError, setSessionsError] = useState<string | null>(null);
  const [shares, setShares] = useState<ShareLinkInfo[]>([]);
  const [sharesError, setSharesError] = useState<string | null>(null);
  const [currentPw, setCurrentPw] = useState("");
  const [newPw, setNewPw] = useState("");
  const [confirmPw, setConfirmPw] = useState("");
  const [pwError, setPwError] = useState<string | null>(null);
  const [pwBusy, setPwBusy] = useState(false);
  const [pwLinkBusy, setPwLinkBusy] = useState(false);
  const [pwLinkCooldown, setPwLinkCooldown] = useState(0);
  const [pwLinkNote, setPwLinkNote] = useState<string | null>(null);
  const [pwLinkUrl, setPwLinkUrl] = useState<string | null>(null);
  const [displayName, setDisplayName] = useState(userFullName);
  const [nameBusy, setNameBusy] = useState(false);
  const [avatarOpen, setAvatarOpen] = useState(false);
  const [avatarTab, setAvatarTab] = useState<"generated" | "url">("generated");
  const [avatarUrlInput, setAvatarUrlInput] = useState(user?.avatar_url || "");
  const [avatarBusy, setAvatarBusy] = useState(false);
  const [avatarLoadFailed, setAvatarLoadFailed] = useState(false);
  const [verifyUrl, setVerifyUrl] = useState("");
  const [verifyingEmail, setVerifyingEmail] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [revokingShareId, setRevokingShareId] = useState<string | null>(null);
  const [mfaLoaded, setMfaLoaded] = useState(false);
  const [mfaLoadError, setMfaLoadError] = useState<string | null>(null);
  const [mfaEnabled, setMfaEnabled] = useState(false);
  const [mfaRequired, setMfaRequired] = useState(false);
  const [mfaRemainingCodes, setMfaRemainingCodes] = useState<number | null>(null);
  const [mfaPending, setMfaPending] = useState<{ secret: string; otpauth_url: string; recovery_codes: string[] } | null>(null);
  const [mfaNewRecoveryCodes, setMfaNewRecoveryCodes] = useState<string[] | null>(null);
  const [mfaCode, setMfaCode] = useState("");
  const [mfaBusy, setMfaBusy] = useState(false);
  const [mfaSetupOpen, setMfaSetupOpen] = useState(false);
  const [mfaSetupPassword, setMfaSetupPassword] = useState("");
  const [mfaSetupError, setMfaSetupError] = useState<string | null>(null);
  const [deleteOpen, setDeleteOpen] = useState(false);
  const [mfaDisableOpen, setMfaDisableOpen] = useState(false);
  const [mfaDisablePassword, setMfaDisablePassword] = useState("");
  const [mfaDisableMethod, setMfaDisableMethod] = useState<"code" | "recovery">("code");
  const [mfaDisableInput, setMfaDisableInput] = useState("");
  const [mfaDisableError, setMfaDisableError] = useState<string | null>(null);
  const [mfaRegenOpen, setMfaRegenOpen] = useState(false);
  const [mfaRegenPassword, setMfaRegenPassword] = useState("");
  const [mfaRegenMethod, setMfaRegenMethod] = useState<"code" | "recovery">("code");
  const [mfaRegenInput, setMfaRegenInput] = useState("");
  const [mfaRegenError, setMfaRegenError] = useState<string | null>(null);
  const pwBusyRef = useRef(false);
  const nameBusyRef = useRef(false);
  const avatarBusyRef = useRef(false);
  const verifyBusyRef = useRef(false);
  const exportBusyRef = useRef(false);
  const revokeShareRef = useRef(false);
  const revokeSessionRef = useRef(false);
  const mfaBusyRef = useRef(false);
  const deleteBusyRef = useRef(false);
  const logoutBusyRef = useRef(false);
  const prefSeqRef = useRef<Record<string, number>>({});

  useEffect(() => {
    setStrictGrounding(userStrictGrounding);
    setInlineCitations(userInlineCitations);
    setTopK(userTopK);
  }, [userStrictGrounding, userInlineCitations, userTopK]);

  useEffect(() => {
    setDisplayName(userFullName);
  }, [userFullName]);

  useEffect(() => {
    setAvatarLoadFailed(false);
  }, [userAvatarUrl]);

  const loadSessions = useCallback(async () => {
    setSessionsError(null);
    try {
      const items = await listSessions();
      setSessions(items);
    } catch (err) {
      const msg = (err as Error).message || "Failed to load active devices";
      setSessionsError(msg);
      toast(msg, "error");
    }
  }, [toast]);

  const loadShares = useCallback(async () => {
    setSharesError(null);
    try {
      const items = await listShares();
      setShares(items);
    } catch (err) {
      const msg = (err as Error).message || "Failed to load shared links";
      setSharesError(msg);
      toast(msg, "error");
    }
  }, [toast]);

  const loadMfaStatus = useCallback(async () => {
    setMfaLoadError(null);
    try {
      const data = await mfaStatus();
      setMfaEnabled(Boolean(data.enabled));
      setMfaRequired(Boolean(data.required));
      setMfaRemainingCodes(
        typeof data.remaining_recovery_codes === "number" ? data.remaining_recovery_codes : null,
      );
      setMfaLoaded(true);
    } catch (err) {
      const msg = (err as Error).message || "Failed to load 2FA status";
      setMfaLoadError(msg);
      toast(msg, "error");
    }
  }, [toast]);

  useEffect(() => {
    if (!userId) return;
    let cancelled = false;
    void Promise.allSettled([listSessions(), listShares(), mfaStatus()]).then(
      ([sessionsRes, sharesRes, mfaRes]) => {
        if (cancelled) return;
        if (sessionsRes.status === "fulfilled") {
          setSessions(sessionsRes.value);
          setSessionsError(null);
        } else {
          const msg = (sessionsRes.reason as Error)?.message || "Failed to load active devices";
          setSessionsError(msg);
          toast(msg, "error");
        }
        if (sharesRes.status === "fulfilled") {
          setShares(sharesRes.value);
          setSharesError(null);
        } else {
          const msg = (sharesRes.reason as Error)?.message || "Failed to load shared links";
          setSharesError(msg);
          toast(msg, "error");
        }
        if (mfaRes.status === "fulfilled") {
          const data = mfaRes.value;
          setMfaEnabled(Boolean(data.enabled));
          setMfaRequired(Boolean(data.required));
          setMfaRemainingCodes(
            typeof data.remaining_recovery_codes === "number" ? data.remaining_recovery_codes : null,
          );
          setMfaLoaded(true);
          setMfaLoadError(null);
        } else {
          const msg = (mfaRes.reason as Error)?.message || "Failed to load 2FA status";
          setMfaLoadError(msg);
          toast(msg, "error");
        }
      },
    );
    return () => {
      cancelled = true;
    };
  }, [userId, toast]);

  const copyText = async (value: string, label: string) => {
    try {
      await navigator.clipboard.writeText(value);
      toast(`${label} copied`, "success");
    } catch {
      toast("Clipboard access unavailable", "error");
    }
  };

  const savePrefs = async (
    patch: Record<string, unknown>,
    rollback?: () => void,
  ) => {
    const key = Object.keys(patch).sort().join(",");
    const seq = (prefSeqRef.current[key] || 0) + 1;
    prefSeqRef.current[key] = seq;
    try {
      const updated = await updatePreferences(patch);
      if (prefSeqRef.current[key] === seq) setUser(updated);
      toast("Preferences saved", "success");
    } catch (err) {
      if (prefSeqRef.current[key] === seq) rollback?.();
      toast((err as Error).message, "error");
    }
  };

  const revokeSession = async (id: string) => {
    if (revokeSessionRef.current) return;
    revokeSessionRef.current = true;
    try {
      await revokeSessionApi(id);
      setSessions((p) => p.filter((s) => s.id !== id));
      toast("Session revoked", "info");
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      revokeSessionRef.current = false;
    }
  };

  const handleRevokeShare = async (id: string) => {
    if (revokeShareRef.current) return;
    if (!window.confirm("Revoke this share link?")) return;
    revokeShareRef.current = true;
    setRevokingShareId(id);
    try {
      await revokeShare(id);
      setShares((prev) =>
        prev.map((item) =>
          item.id === id ? { ...item, active: false, revoked_at: new Date().toISOString() } : item,
        ),
      );
      toast("Share link revoked", "info");
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      revokeShareRef.current = false;
      setRevokingShareId(null);
    }
  };

  const performDeleteAccount = async (confirmation: string) => {
    if (deleteBusyRef.current) return;
    const value = user?.has_password ? confirmation : confirmation.trim();
    if (!value) {
      toast(
        user?.has_password
          ? "Enter your password to confirm account deletion."
          : "Type your account email to confirm account deletion.",
        "error",
      );
      return;
    }
    deleteBusyRef.current = true;
    try {
      await deleteAccount(value);
      setDeleteOpen(false);
      await logout().catch(() => {});
      setUser(null);
      router.replace("/login");
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      deleteBusyRef.current = false;
    }
  };

  const handleDeleteAccount = () => {
    if (!window.confirm("Delete your account, all PDFs, vectors, and chat history permanently?")) return;
    setDeleteOpen(true);
  };

  const handleChangePassword = async (e: React.FormEvent) => {
    e.preventDefault();
    if (pwBusyRef.current) return;
    if (user?.has_password && !currentPw) {
      setPwError("Enter your current password.");
      return;
    }
    if (newPw.length < 8 || !/[A-Za-z]/.test(newPw) || !/\d/.test(newPw)) {
      setPwError("Use at least 8 characters, including a letter and a number.");
      return;
    }
    if (newPw !== confirmPw) {
      setPwError("The new passwords do not match.");
      return;
    }
    pwBusyRef.current = true;
    setPwBusy(true);
    setPwError(null);
    try {
      await changePassword(currentPw, newPw);
      setCurrentPw("");
      setNewPw("");
      setConfirmPw("");
      await refreshUser();
      toast("Password updated", "success");
    } catch (err) {
      setPwError((err as Error).message || "Could not update password.");
    } finally {
      pwBusyRef.current = false;
      setPwBusy(false);
    }
  };

  useEffect(() => {
    if (pwLinkCooldown <= 0) return;
    const t = window.setTimeout(() => setPwLinkCooldown((v) => Math.max(0, v - 1)), 1000);
    return () => window.clearTimeout(t);
  }, [pwLinkCooldown]);

  const handleSendPasswordLink = async () => {
    if (pwLinkBusy || pwLinkCooldown > 0) return;
    setPwLinkBusy(true);
    setPwError(null);
    setPwLinkNote(null);
    setPwLinkUrl(null);
    try {
      if (isFirebaseConfigured() && user?.email) {
        const continueUrl =
          typeof window !== "undefined" ? `${window.location.origin}/login` : undefined;
        await firebaseSendPasswordReset(user.email, continueUrl);
        setPwLinkCooldown(60);
        setPwLinkNote(
          `We sent a password change link to ${user.email} via Firebase. Check your inbox (and Spam/Promotions).`,
        );
        toast("Password change link sent! Check your email.", "success");
        return;
      }
      const res = await requestPasswordChangeLink();
      setPwLinkCooldown(60);
      setPwLinkNote(res.message);
      if (res.reset_url) setPwLinkUrl(res.reset_url);
      toast("Password change link ready! Check your email.", "success");
    } catch (err) {
      setPwError((err as Error).message || "Could not send password change link.");
    } finally {
      setPwLinkBusy(false);
    }
  };

  const handleSaveName = async (e: React.FormEvent) => {
    e.preventDefault();
    if (nameBusyRef.current) return;
    const trimmed = displayName.trim();
    if (trimmed.length < 2) {
      toast("Display name must be at least 2 characters.", "error");
      return;
    }
    nameBusyRef.current = true;
    setNameBusy(true);
    try {
      const updated = await updateProfile(trimmed);
      setUser(updated);
      toast("Profile updated", "success");
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      nameBusyRef.current = false;
      setNameBusy(false);
    }
  };

  const handleSaveAvatarUrl = async (e: React.FormEvent) => {
    e.preventDefault();
    if (avatarBusyRef.current) return;
    const trimmed = avatarUrlInput.trim();
    if (trimmed && !safeHttpUrl(trimmed)) {
      toast("Avatar URL must be a valid http:// or https:// URL.", "error");
      return;
    }
    avatarBusyRef.current = true;
    setAvatarBusy(true);
    try {
      const updated = await updateProfile((user?.full_name || displayName || "User").trim(), trimmed || null);
      setUser(updated);
      setAvatarLoadFailed(false);
      setAvatarOpen(false);
      toast(trimmed ? "Avatar updated" : "Avatar removed", "success");
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      avatarBusyRef.current = false;
      setAvatarBusy(false);
    }
  };

  const handleRemoveAvatar = async () => {
    if (avatarBusyRef.current) return;
    avatarBusyRef.current = true;
    setAvatarBusy(true);
    try {
      const updated = await updateProfile((user?.full_name || displayName || "User").trim(), null);
      setUser(updated);
      setAvatarUrlInput("");
      setAvatarLoadFailed(false);
      setAvatarOpen(false);
      toast("Avatar removed", "info");
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      avatarBusyRef.current = false;
      setAvatarBusy(false);
    }
  };

  const handleExportData = async () => {
    if (exportBusyRef.current) return;
    exportBusyRef.current = true;
    setExporting(true);
    try {
      await downloadAccountExport();
      toast("Account export downloaded", "success");
    } catch (err) {
      toast((err as Error).message || "Export failed", "error");
    } finally {
      exportBusyRef.current = false;
      setExporting(false);
    }
  };

  const handleVerifyRequest = async () => {
    if (verifyBusyRef.current) return;
    verifyBusyRef.current = true;
    setVerifyingEmail(true);
    try {
      const res = await requestEmailVerification();
      const localUrl =
        res.verify_token && typeof window !== "undefined"
          ? `${window.location.origin}/verify-email?token=${encodeURIComponent(res.verify_token)}`
          : "";
      setVerifyUrl(safeHttpUrl(localUrl || res.verify_url || "") || "");
      toast(res.message || "Verification email sent", "success");
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      verifyBusyRef.current = false;
      setVerifyingEmail(false);
    }
  };

  const startMfaSetupFlow = () => {
    if (user?.has_password) {
      setMfaSetupPassword("");
      setMfaSetupError(null);
      setMfaSetupOpen(true);
      return;
    }
    void runMfaSetup();
  };

  const runMfaSetup = async (password?: string) => {
    if (mfaBusyRef.current) return;
    if (user?.has_password && !password) {
      setMfaSetupError("Enter your current password to begin 2FA setup.");
      return;
    }
    mfaBusyRef.current = true;
    setMfaBusy(true);
    setMfaSetupError(null);
    try {
      const data = await apiFetch<{ secret: string; otpauth_url: string; recovery_codes: string[] }>(
        "/api/v1/mfa/setup",
        {
          method: "POST",
          body: JSON.stringify(password ? { password } : {}),
        },
      );
      setMfaPending(data);
      setMfaSetupOpen(false);
      setMfaSetupPassword("");
    } catch (err) {
      const msg = (err as Error).message || "Could not start 2FA setup.";
      setMfaSetupError(msg);
      toast(msg, "error");
    } finally {
      mfaBusyRef.current = false;
      setMfaBusy(false);
    }
  };

  const handleMfaEnable = async () => {
    if (!mfaCode.trim() || mfaBusyRef.current) return;
    mfaBusyRef.current = true;
    setMfaBusy(true);
    try {
      await mfaEnable(mfaCode.trim());
      setMfaEnabled(true);
      setMfaPending(null);
      setMfaCode("");
      const statusData = await mfaStatus().catch(() => null);
      if (statusData && typeof statusData.remaining_recovery_codes === "number") {
        setMfaRemainingCodes(statusData.remaining_recovery_codes);
      }
      toast("Two-factor authentication enabled", "success");
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      mfaBusyRef.current = false;
      setMfaBusy(false);
    }
  };

  const handleMfaDisable = () => {
    setMfaDisablePassword("");
    setMfaDisableMethod("code");
    setMfaDisableInput("");
    setMfaDisableError(null);
    setMfaDisableOpen(true);
  };

  const disableMfaWithFactors = async (e: React.FormEvent) => {
    e.preventDefault();
    if (mfaBusyRef.current) return;
    const secondFactor = mfaDisableInput.trim();
    if (user?.has_password && !mfaDisablePassword) {
      setMfaDisableError("Enter your current password.");
      return;
    }
    if (!secondFactor) {
      setMfaDisableError(
        mfaDisableMethod === "code" ? "Enter your 6-digit authenticator code." : "Enter a recovery code.",
      );
      return;
    }
    mfaBusyRef.current = true;
    setMfaBusy(true);
    setMfaDisableError(null);
    try {
      const payload: { password?: string; code?: string; recovery_code?: string } = {};
      if (user?.has_password) payload.password = mfaDisablePassword;
      if (mfaDisableMethod === "recovery") payload.recovery_code = secondFactor;
      else payload.code = secondFactor;
      await mfaDisable(payload);
      setMfaEnabled(false);
      setMfaRemainingCodes(0);
      setMfaDisableOpen(false);
      setMfaDisablePassword("");
      setMfaDisableInput("");
      toast("Two-factor authentication disabled", "info");
    } catch (err) {
      const message = (err as Error).message || "Could not disable two-factor authentication.";
      setMfaDisableError(message);
      toast(message, "error");
    } finally {
      mfaBusyRef.current = false;
      setMfaBusy(false);
    }
  };

  const handleMfaRegenOpen = () => {
    setMfaRegenPassword("");
    setMfaRegenMethod("code");
    setMfaRegenInput("");
    setMfaRegenError(null);
    setMfaRegenOpen(true);
  };

  const regenerateRecoveryCodes = async (e: React.FormEvent) => {
    e.preventDefault();
    if (mfaBusyRef.current) return;
    const secondFactor = mfaRegenInput.trim();
    if (user?.has_password && !mfaRegenPassword) {
      setMfaRegenError("Enter your current password.");
      return;
    }
    if (!secondFactor) {
      setMfaRegenError(
        mfaRegenMethod === "code" ? "Enter your 6-digit authenticator code." : "Enter a recovery code.",
      );
      return;
    }
    mfaBusyRef.current = true;
    setMfaBusy(true);
    setMfaRegenError(null);
    try {
      const payload: { password?: string; code?: string; recovery_code?: string } = {};
      if (user?.has_password) payload.password = mfaRegenPassword;
      if (mfaRegenMethod === "recovery") payload.recovery_code = secondFactor;
      else payload.code = secondFactor;
      const res = await apiFetch<{ recovery_codes: string[] }>("/api/v1/mfa/recovery-codes", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      setMfaNewRecoveryCodes(res.recovery_codes || []);
      setMfaRemainingCodes((res.recovery_codes || []).length);
      setMfaRegenOpen(false);
      setMfaRegenPassword("");
      setMfaRegenInput("");
      toast("Recovery codes regenerated", "success");
    } catch (err) {
      const msg = (err as Error).message || "Could not regenerate recovery codes.";
      setMfaRegenError(msg);
      toast(msg, "error");
    } finally {
      mfaBusyRef.current = false;
      setMfaBusy(false);
    }
  };

  const providerLabel =
    user?.auth_provider === "google"
      ? "Google OAuth 2.0"
      : user?.auth_provider === "firebase"
        ? "Firebase Auth"
        : "Email & Password";

  return (
    <div className="mx-auto w-full max-w-5xl px-4 py-6 sm:px-7 lg:px-8 space-y-6">
      <div>
        <h1 className="apple-title text-[34px] sm:text-[44px]">
          Profile &amp; Settings
        </h1>
        <p className="mt-0.5 text-[14px] text-[var(--text-secondary)]">
          Account, devices, and study preferences.
        </p>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-12 gap-5">
        {/* Left Column */}
        <div className="lg:col-span-6 space-y-5">
          <div className="ios-card flex items-center gap-4 p-5">
            <button
              type="button"
              onClick={() => {
                setAvatarUrlInput(user?.avatar_url || "");
                setAvatarOpen(true);
              }}
              className="relative flex h-16 w-16 shrink-0 items-center justify-center overflow-hidden rounded-full bg-[var(--accent)] text-[22px] font-semibold text-white transition hover:opacity-90"
              aria-label="Change avatar"
            >
              {user ? getInitials(user.full_name) : "U"}
              {userAvatarUrl && !avatarLoadFailed && (
                <img
                  src={userAvatarUrl}
                  alt=""
                  referrerPolicy="no-referrer"
                  onError={() => setAvatarLoadFailed(true)}
                  className="absolute inset-0 h-full w-full object-cover"
                />
              )}
            </button>
            <div className="min-w-0 flex-1">
              <p className="truncate text-[20px] font-semibold tracking-[-0.03em]">{user?.full_name}</p>
              <p className="truncate text-[13px] text-[var(--text-secondary)]">{user?.email}</p>
              <p className="mt-0.5 text-[11.5px] font-medium capitalize text-[var(--accent)]">
                {user?.role === "super_admin"
                  ? "Super administrator"
                  : user?.role === "admin"
                    ? "Administrator · Full access"
                    : user?.role === "moderator"
                      ? "Moderator"
                      : "Standard workspace"}
              </p>
            </div>
            <button
              type="button"
              onClick={() => {
                setAvatarUrlInput(user?.avatar_url || "");
                setAvatarOpen(true);
              }}
              className="ios-btn-secondary shrink-0 px-3.5 py-2 text-[12px] font-medium"
            >
              Change avatar
            </button>
          </div>

          <section className="space-y-2">
            <p className="px-1 text-[11px] font-semibold uppercase tracking-wider text-[var(--text-tertiary)]">
              Appearance
            </p>
            <div className="ios-card p-3">
              <SegmentedControl
                className="w-full"
                layoutId="settings-theme-match"
                value={theme}
                onChange={(m) => {
                  const prevTheme = theme;
                  setTheme(m);
                  void savePrefs({ theme: m }, () => setTheme(prevTheme));
                }}
                options={[
                  { value: "light", label: "Light" },
                  { value: "dark", label: "Dark" },
                  { value: "system", label: "System" },
                ]}
              />
            </div>
          </section>

          <section className="space-y-2">
            <p className="px-1 text-[11px] font-semibold uppercase tracking-wider text-[var(--text-tertiary)]">
              Study preferences
            </p>
            <div className="ios-card overflow-hidden divide-y divide-[var(--separator)]">
              <div className="flex items-center justify-between gap-4 px-4 py-3.5">
                <div>
                  <p className="text-[14.5px] font-semibold">Strict Grounding</p>
                  <p className="text-[12px] text-[var(--text-tertiary)]">Answers come only from your PDFs</p>
                </div>
                <ToggleSwitch
                  checked={strictGrounding}
                  onChange={(v) => {
                    const prev = strictGrounding;
                    setStrictGrounding(v);
                    void savePrefs({ strict_grounding: v }, () => setStrictGrounding(prev));
                  }}
                />
              </div>

              <div className="flex items-center justify-between gap-4 px-4 py-3.5">
                <div>
                  <p className="text-[14.5px] font-semibold">Top-K Chunks</p>
                  <p className="text-[12px] text-[var(--text-tertiary)]">Passages retrieved per question</p>
                </div>
                <select
                  value={topK}
                  aria-label="Top-K chunks"
                  onChange={(e) => {
                    const prev = topK;
                    const n = Number(e.target.value);
                    setTopK(n);
                    void savePrefs({ top_k: n }, () => setTopK(prev));
                  }}
                  className="rounded-lg bg-transparent text-[14px] font-semibold text-[var(--accent)] outline-none cursor-pointer"
                >
                  {[4, 6, 8, 10].map((n) => <option key={n} value={n}>{n}</option>)}
                </select>
              </div>

              <div className="flex items-center justify-between gap-4 px-4 py-3.5">
                <div>
                  <p className="text-[14.5px] font-semibold">Inline Citations</p>
                  <p className="text-[12px] text-[var(--text-tertiary)]">Show [1] markers beside each claim</p>
                </div>
                <ToggleSwitch
                  checked={inlineCitations}
                  onChange={(v) => {
                    const prev = inlineCitations;
                    setInlineCitations(v);
                    void savePrefs({ inline_citations: v }, () => setInlineCitations(prev));
                  }}
                />
              </div>
            </div>
          </section>
        </div>

        {/* Right Column */}
        <div className="lg:col-span-6 space-y-5">
          <section className="space-y-2">
            <p className="px-1 text-[11px] font-semibold uppercase tracking-wider text-[var(--text-tertiary)]">
              Account
            </p>
            <div className="ios-card overflow-hidden divide-y divide-[var(--separator)]">
              <div className="flex items-center justify-between px-4 py-3.5">
                <div>
                  <p className="text-[14.5px] font-semibold">{providerLabel}</p>
                  <p className="text-[12px] text-[var(--text-tertiary)]">{user?.email}</p>
                </div>
                {user?.auth_provider === "google" || user?.auth_provider === "firebase" ? (
                  <span className={system?.google_oauth_configured || system?.firebase_auth_configured ? "rounded-full bg-[var(--success-soft)] px-2.5 py-0.5 text-[11px] font-semibold text-[var(--success)]" : "rounded-full bg-[var(--warning-soft)] px-2.5 py-0.5 text-[11px] font-semibold text-[var(--warning)]"}>
                    {system?.firebase_auth_configured ? "Firebase Ready" : system?.google_oauth_configured ? "Connected" : "Setup Pending"}
                  </span>
                ) : (
                  <span className={user?.email_verified ? "rounded-full bg-[var(--success-soft)] px-2.5 py-0.5 text-[11px] font-semibold text-[var(--success)]" : "rounded-full bg-[var(--warning-soft)] px-2.5 py-0.5 text-[11px] font-semibold text-[var(--warning)]"}>
                    {user?.email_verified ? "Verified" : "Unverified"}
                  </span>
                )}
              </div>
              <div className="flex items-center justify-between px-4 py-3.5 text-[14px]">
                <span className="font-semibold">Sign-in method</span>
                <span className="text-[var(--text-secondary)]">{providerLabel}</span>
              </div>
            </div>
          </section>

          {user?.force_password_reset ? (
            <div className="rounded-2xl border border-[var(--warning)]/30 bg-[var(--warning-soft)] px-4 py-3 text-[12.5px] font-medium text-[var(--warning)]">
              Your administrator requires a password change before you can continue using the workspace.
            </div>
          ) : null}

          <form onSubmit={handleSaveName} className="ios-card space-y-2.5 p-4">
            <p className="text-[11px] font-semibold uppercase tracking-wider text-[var(--text-tertiary)]">Profile</p>
            <div className="flex gap-2">
              <input value={displayName} onChange={(e) => setDisplayName(e.target.value)} className="ios-input flex-1 min-w-0 px-3 py-2 text-[13.5px]" placeholder="Display name" />
              <button type="submit" disabled={nameBusy} className="ios-btn-secondary rounded-full px-3.5 py-2 text-[12.5px] font-semibold disabled:opacity-50">{nameBusy ? "Saving…" : "Save"}</button>
            </div>
            <div className="flex flex-wrap gap-2 pt-1">
              {!user?.email_verified ? (
                <button type="button" disabled={verifyingEmail} onClick={() => void handleVerifyRequest()} className="rounded-full bg-[var(--accent-soft)] px-3 py-1.5 text-[11.5px] font-semibold text-[var(--accent)] disabled:opacity-50">
                  {verifyingEmail ? "Sending…" : "Resend verification email"}
                </button>
              ) : null}
              <button type="button" disabled={exporting} onClick={() => void handleExportData()} className="rounded-full bg-[var(--bg-secondary)] px-3 py-1.5 text-[11.5px] font-semibold text-[var(--text-secondary)] disabled:opacity-50">
                {exporting ? "Exporting…" : "Export my data"}
              </button>
            </div>
            {verifyUrl ? (
              <a href={verifyUrl} target="_blank" rel="noreferrer" className="block break-all rounded-xl bg-[var(--accent-soft)] px-3 py-2 text-[11.5px] font-medium text-[var(--accent)] hover:underline">
                Open verification link
              </a>
            ) : null}
          </form>

          <section className="space-y-2">
            <p className="px-1 text-[11px] font-semibold uppercase tracking-wider text-[var(--text-tertiary)]">
              Change Password
            </p>
            <form onSubmit={handleChangePassword} className="ios-card space-y-3 p-4">
              {user?.has_password ? (
                <input
                  type="password"
                  value={currentPw}
                  onChange={(e) => setCurrentPw(e.target.value)}
                  placeholder="Current password"
                  className="ios-input w-full px-3.5 py-2.5 text-[14px]"
                />
              ) : (
                <p className="text-[12.5px] text-[var(--text-secondary)]">
                  Your account signs in with {user?.auth_provider === "firebase" ? "Firebase" : "Google"}. Set a password to also sign in with email.
                </p>
              )}
              <input
                type="password"
                value={newPw}
                onChange={(e) => setNewPw(e.target.value)}
                placeholder="New password"
                className="ios-input w-full px-3.5 py-2.5 text-[14px]"
              />
              <input
                type="password"
                value={confirmPw}
                onChange={(e) => setConfirmPw(e.target.value)}
                placeholder="Confirm new password"
                className="ios-input w-full px-3.5 py-2.5 text-[14px]"
              />
              {pwError && <p className="text-[12.5px] font-medium text-[var(--danger)]">{pwError}</p>}
              <button type="submit" disabled={pwBusy} className="ios-btn-primary w-full rounded-full py-2.5 text-[13.5px] disabled:opacity-50">
                {pwBusy ? "Updating…" : "Update Password"}
              </button>
              <div className="space-y-2 border-t border-[var(--separator)] pt-3">
                <p className="text-[12px] text-[var(--text-secondary)]">
                  Forgot your current password or prefer email confirmation?
                </p>
                <button
                  type="button"
                  disabled={pwLinkBusy || pwLinkCooldown > 0}
                  onClick={handleSendPasswordLink}
                  className="ios-btn-secondary w-full rounded-full py-2 text-[13px] font-medium disabled:opacity-50"
                >
                  {pwLinkBusy
                    ? "Sending link…"
                    : pwLinkCooldown > 0
                      ? `Resend link in ${pwLinkCooldown}s`
                      : "Email me a password change link"}
                </button>
                {pwLinkNote && (
                  <p className="text-[12px] text-[var(--success)]">{pwLinkNote}</p>
                )}
                {pwLinkUrl && (
                  <a
                    href={pwLinkUrl}
                    className="block truncate text-[12px] font-medium text-[var(--accent)] hover:underline"
                  >
                    Open password change link (local dev)
                  </a>
                )}
              </div>
            </form>
          </section>

          <section className="space-y-2">
            <p className="px-1 text-[11px] font-semibold uppercase tracking-wider text-[var(--text-tertiary)]">
              Two-Factor Authentication
            </p>
            <div className="ios-card space-y-3 p-4">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div>
                  <p className="text-[13.5px] font-semibold">
                    {mfaLoadError && !mfaLoaded
                      ? "Unavailable"
                      : !mfaLoaded
                        ? "Checking…"
                        : mfaEnabled
                          ? "Enabled"
                          : mfaPending
                            ? "Finish setup"
                            : "Disabled"}
                    {mfaRequired ? (
                      <span className="ml-2 rounded-full bg-[var(--warning-soft)] px-2 py-0.5 text-[10.5px] font-semibold text-[var(--warning)]">
                        Required for your role
                      </span>
                    ) : null}
                  </p>
                  {mfaEnabled && mfaRemainingCodes !== null ? (
                    <p className="text-[11.5px] text-[var(--text-tertiary)]">
                      {mfaRemainingCodes} recovery code{mfaRemainingCodes === 1 ? "" : "s"} remaining
                    </p>
                  ) : mfaLoadError && !mfaLoaded ? (
                    <p className="text-[11.5px] text-[var(--danger)]">{mfaLoadError}</p>
                  ) : null}
                </div>
                {mfaLoadError && !mfaLoaded ? (
                  <button
                    type="button"
                    onClick={() => void loadMfaStatus()}
                    className="ios-btn-secondary rounded-full px-3 py-1.5 text-[11.5px] font-semibold"
                  >
                    Retry
                  </button>
                ) : mfaEnabled ? (
                  <div className="flex flex-wrap items-center gap-2">
                    <button onClick={handleMfaRegenOpen} disabled={mfaBusy} className="ios-btn-secondary rounded-full px-3 py-1.5 text-[11.5px] font-semibold disabled:opacity-50">
                      Regenerate codes
                    </button>
                    {!mfaRequired ? (
                      <button onClick={handleMfaDisable} disabled={mfaBusy} className="rounded-full bg-[var(--danger-soft)] px-3 py-1.5 text-[11.5px] font-semibold text-[var(--danger)] disabled:opacity-50">
                        Disable
                      </button>
                    ) : null}
                  </div>
                ) : mfaLoaded && !mfaPending ? (
                  <button onClick={startMfaSetupFlow} disabled={mfaBusy} className="ios-btn-secondary rounded-full px-3 py-1.5 text-[11.5px] font-semibold disabled:opacity-50">
                    Set up 2FA
                  </button>
                ) : null}
              </div>
              {mfaPending ? (
                <div className="space-y-2.5">
                  <div className="space-y-1 rounded-xl bg-[var(--bg-secondary)] px-3 py-2 text-[11.5px]">
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-semibold text-[var(--text-secondary)]">Authenticator secret</span>
                      <button type="button" onClick={() => void copyText(mfaPending.secret, "Secret")} className="font-semibold text-[var(--accent)] hover:underline">Copy</button>
                    </div>
                    <p className="break-all font-mono">{mfaPending.secret}</p>
                  </div>
                  {mfaPending.otpauth_url ? (
                    <div className="space-y-1 rounded-xl bg-[var(--bg-secondary)] px-3 py-2 text-[11.5px]">
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-semibold text-[var(--text-secondary)]">otpauth URI</span>
                        <button type="button" onClick={() => void copyText(mfaPending.otpauth_url, "otpauth URI")} className="font-semibold text-[var(--accent)] hover:underline">Copy</button>
                      </div>
                      <p className="break-all font-mono text-[10.5px] text-[var(--text-secondary)]">{mfaPending.otpauth_url}</p>
                    </div>
                  ) : null}
                  <div className="space-y-1 rounded-xl bg-[var(--bg-secondary)] px-3 py-2 text-[11.5px]">
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-semibold text-[var(--text-secondary)]">Recovery codes (save now)</span>
                      <button type="button" onClick={() => void copyText(mfaPending.recovery_codes.join("\n"), "Recovery codes")} className="font-semibold text-[var(--accent)] hover:underline">Copy all</button>
                    </div>
                    <p className="break-all font-mono text-[var(--text-secondary)]">{mfaPending.recovery_codes.join(", ")}</p>
                  </div>
                  <div className="flex gap-2">
                    <input value={mfaCode} onChange={(e) => setMfaCode(e.target.value)} placeholder="6-digit code" inputMode="numeric" className="ios-input flex-1 min-w-0 px-3 py-2 text-[13px]" />
                    <button onClick={() => void handleMfaEnable()} disabled={mfaBusy || !mfaCode.trim()} className="ios-btn-primary rounded-full px-3.5 py-2 text-[12px] disabled:opacity-50">
                      Verify &amp; Enable
                    </button>
                  </div>
                </div>
              ) : null}
              {mfaNewRecoveryCodes ? (
                <div className="space-y-1 rounded-xl bg-[var(--accent-soft)] px-3 py-2 text-[11.5px]">
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-semibold text-[var(--accent)]">New recovery codes (copy now)</span>
                    <div className="flex items-center gap-2">
                      <button type="button" onClick={() => void copyText(mfaNewRecoveryCodes.join("\n"), "Recovery codes")} className="font-semibold text-[var(--accent)] hover:underline">Copy all</button>
                      <button type="button" onClick={() => setMfaNewRecoveryCodes(null)} className="text-[var(--text-secondary)] hover:underline">Dismiss</button>
                    </div>
                  </div>
                  <p className="break-all font-mono text-[var(--text-primary)]">{mfaNewRecoveryCodes.join(", ")}</p>
                </div>
              ) : null}
            </div>
          </section>

          <section className="space-y-2">
            <p className="px-1 text-[11px] font-semibold uppercase tracking-wider text-[var(--text-tertiary)]">
              Active Devices
            </p>
            <div className="ios-card overflow-hidden divide-y divide-[var(--separator)]">
              {sessionsError && sessions.length === 0 ? (
                <div className="flex items-center justify-between gap-3 px-4 py-3.5">
                  <p className="text-[12.5px] text-[var(--danger)]">{sessionsError}</p>
                  <button
                    type="button"
                    onClick={() => void loadSessions()}
                    className="ios-btn-secondary shrink-0 rounded-full px-3 py-1 text-[11.5px] font-semibold"
                  >
                    Retry
                  </button>
                </div>
              ) : sessions.length === 0 ? (
                <p className="px-4 py-3.5 text-[12.5px] text-[var(--text-tertiary)]">No active sessions found.</p>
              ) : sessions.map((s) => (
                <div key={s.id} className="flex items-center justify-between gap-3 px-4 py-3.5">
                  <div className="min-w-0">
                    <p className="truncate text-[14px] font-semibold">{s.device_label}</p>
                    <p className="text-[12px] text-[var(--text-tertiary)]">
                      Active {formatRelativeTime(s.last_active_at)}
                    </p>
                  </div>
                  {s.is_current ? (
                    <span className="rounded-full bg-[var(--accent-soft)] px-2.5 py-0.5 text-[11px] font-semibold text-[var(--accent)]">
                      Current
                    </span>
                  ) : (
                    <UndoButton
                      label="Revoke"
                      doneLabel="Revoked"
                      duration={4000}
                      pauseOnHover={false}
                      resetAfter={1200}
                      onCommit={() => {
                        void revokeSession(s.id);
                      }}
                      className="h-8 border-[var(--separator)] bg-[var(--bg-surface)] text-[12px] text-[var(--danger)]"
                    />
                  )}
                </div>
              ))}
            </div>
          </section>

          <section className="space-y-2">
            <p className="px-1 text-[11px] font-semibold uppercase tracking-wider text-[var(--text-tertiary)]">
              Shared links
            </p>
            <div className="ios-card overflow-hidden divide-y divide-[var(--separator)]">
              {sharesError && shares.length === 0 ? (
                <div className="flex items-center justify-between gap-3 px-4 py-3.5">
                  <p className="text-[12.5px] text-[var(--danger)]">{sharesError}</p>
                  <button
                    type="button"
                    onClick={() => void loadShares()}
                    className="ios-btn-secondary shrink-0 rounded-full px-3 py-1 text-[11.5px] font-semibold"
                  >
                    Retry
                  </button>
                </div>
              ) : shares.length === 0 ? (
                <p className="px-4 py-3.5 text-[12.5px] text-[var(--text-tertiary)]">
                  No share links yet. Links you create from chats, notes, quizzes, or documents appear here.
                </p>
              ) : (
                shares.map((s) => (
                  <div key={s.id} className="flex items-center justify-between gap-3 px-4 py-3.5">
                    <div className="min-w-0">
                      <p className="text-[13.5px] font-semibold capitalize">{s.resource_type.replace("_", " ")}</p>
                      <p className="text-[11.5px] text-[var(--text-tertiary)]">
                        {s.active
                          ? `Active · ${s.view_count} view${s.view_count === 1 ? "" : "s"}${
                              s.expires_at
                                ? ` · expires ${new Date(s.expires_at).toLocaleDateString()}`
                                : " · no expiry"
                            }`
                          : "Revoked or expired"}
                      </p>
                    </div>
                    {s.active ? (
                      <button
                        type="button"
                        disabled={revokingShareId === s.id}
                        onClick={() => void handleRevokeShare(s.id)}
                        className="rounded-full bg-[var(--danger-soft)] px-3 py-1.5 text-[11.5px] font-semibold text-[var(--danger)] disabled:opacity-50"
                      >
                        {revokingShareId === s.id ? "Revoking…" : "Revoke"}
                      </button>
                    ) : null}
                  </div>
                ))
              )}
            </div>
          </section>

          <div className="ios-card overflow-hidden divide-y divide-[var(--separator)]">
            <button
              onClick={async () => {
                if (logoutBusyRef.current) return;
                logoutBusyRef.current = true;
                try {
                  await logout();
                  router.replace("/login");
                } finally {
                  logoutBusyRef.current = false;
                }
              }}
              className="w-full py-3.5 text-center text-[14.5px] font-semibold text-[var(--accent)] hover:bg-[var(--bg-secondary)]"
            >
              Sign Out
            </button>
            <button
              onClick={handleDeleteAccount}
              className="w-full py-3.5 text-center text-[14.5px] font-semibold text-[var(--danger)] hover:bg-[var(--danger-soft)]/50"
            >
              Delete All Data
            </button>
          </div>
          <p className="px-1 text-[11.5px] text-[var(--text-tertiary)]">
            Deleting data removes all PDFs, Q&amp;A banks, quizzes, chats, and quotas permanently.
          </p>
        </div>
      </div>

      <ModalSheet
        open={avatarOpen}
        onClose={() => setAvatarOpen(false)}
        title="Profile avatar"
        subtitle="Generate a custom interactive avatar (works on mobile, tablet & desktop) or use a direct image URL."
        maxWidth="max-w-lg"
      >
        <div className="max-h-[80dvh] space-y-4 overflow-y-auto px-0.5 pb-1">
          <SegmentedControl
            value={avatarTab}
            onChange={setAvatarTab}
            options={[
              { value: "generated", label: "Avatar Picker" },
              { value: "url", label: "Image URL" },
            ]}
          />

          {avatarTab === "generated" ? (
            <div className="space-y-3">
              <AvatarPicker
                defaultValue={parseAvatarSeed(user?.preferences?.avatar_seed, userFullName)}
                title="Customize your avatar"
                description="Drag the dial, tap an option, or hit shuffle — works with touch, mouse & keyboard."
                submitLabel={avatarBusy ? "Saving…" : "Save avatar"}
                onComplete={async ({ displayName: pickedName, seed }) => {
                  if (avatarBusyRef.current) return;
                  avatarBusyRef.current = true;
                  setAvatarBusy(true);
                  try {
                    const updated = await updatePreferences({ avatar_seed: seed });
                    setUser(updated);
                    if (pickedName && pickedName !== userFullName) {
                      const renamed = await updateProfile(pickedName);
                      setUser(renamed);
                    }
                    setAvatarOpen(false);
                    toast("Avatar saved", "success");
                  } catch (err) {
                    toast((err as Error).message || "Could not save avatar.", "error");
                  } finally {
                    avatarBusyRef.current = false;
                    setAvatarBusy(false);
                  }
                }}
              />
              {user?.preferences?.avatar_seed && (
                <p className="text-center text-[11.5px] text-[var(--text-tertiary)]">
                  Saved seed: <code className="font-mono">{user.preferences.avatar_seed}</code>
                </p>
              )}
            </div>
          ) : (
            <form onSubmit={handleSaveAvatarUrl} className="space-y-4">
              <input
                type="url"
                value={avatarUrlInput}
                onChange={(e) => setAvatarUrlInput(e.target.value)}
                placeholder="https://example.com/avatar.png"
                className="ios-input w-full px-3.5 py-2.5 text-[14px]"
              />
              <div className="flex flex-wrap justify-between gap-2">
                {userAvatarUrl ? (
                  <button
                    type="button"
                    disabled={avatarBusy}
                    onClick={() => void handleRemoveAvatar()}
                    className="rounded-full bg-[var(--danger-soft)] px-4 py-2 text-[13px] font-semibold text-[var(--danger)] disabled:opacity-50"
                  >
                    Remove avatar
                  </button>
                ) : (
                  <span />
                )}
                <div className="flex gap-2">
                  <button
                    type="button"
                    onClick={() => setAvatarOpen(false)}
                    className="ios-btn-secondary rounded-full px-4 py-2 text-[13px]"
                  >
                    Cancel
                  </button>
                  <button
                    type="submit"
                    disabled={avatarBusy}
                    className="ios-btn-primary rounded-full px-4 py-2 text-[13px] disabled:opacity-50"
                  >
                    {avatarBusy ? "Saving…" : "Save avatar"}
                  </button>
                </div>
              </div>
            </form>
          )}
        </div>
      </ModalSheet>

      <PromptDialog
        open={deleteOpen}
        onClose={() => setDeleteOpen(false)}
        title="Delete account"
        description={
          user?.has_password
            ? "Enter your password to permanently delete your account and all data."
            : "Type your account email to permanently delete your account and all data."
        }
        inputType={user?.has_password ? "password" : "email"}
        placeholder={user?.has_password ? "Your password" : user?.email || "Your account email"}
        required
        confirmLabel="Delete account"
        onSubmit={(value) => performDeleteAccount(value)}
      />

      <ModalSheet
        open={mfaSetupOpen}
        onClose={() => {
          setMfaSetupOpen(false);
          setMfaSetupError(null);
        }}
        title="Confirm password to set up 2FA"
        subtitle="Enter your current account password before generating a new authenticator secret."
        maxWidth="max-w-md"
      >
        <form
          onSubmit={(e) => {
            e.preventDefault();
            void runMfaSetup(mfaSetupPassword);
          }}
          className="space-y-4"
        >
          <input
            autoFocus
            type="password"
            autoComplete="current-password"
            value={mfaSetupPassword}
            onChange={(e) => setMfaSetupPassword(e.target.value)}
            placeholder="Current password"
            className="ios-input w-full px-3.5 py-2.5 text-[14.5px]"
          />
          {mfaSetupError && (
            <div className="rounded-2xl bg-[var(--danger-soft)] px-3.5 py-2.5 text-[12.5px] font-medium text-[var(--danger)]">
              {mfaSetupError}
            </div>
          )}
          <div className="flex justify-end gap-2">
            <button type="button" onClick={() => setMfaSetupOpen(false)} className="ios-btn-secondary rounded-full px-4 py-2 text-[13px]">
              Cancel
            </button>
            <button type="submit" disabled={mfaBusy || !mfaSetupPassword} className="ios-btn-primary rounded-full px-4 py-2 text-[13px] disabled:opacity-50">
              {mfaBusy ? "Starting…" : "Continue"}
            </button>
          </div>
        </form>
      </ModalSheet>

      <ModalSheet
        open={mfaDisableOpen}
        onClose={() => {
          setMfaDisableOpen(false);
          setMfaDisableError(null);
        }}
        title="Disable two-factor authentication"
        subtitle={
          user?.has_password
            ? "Confirm with your password AND a 6-digit authenticator code or recovery code."
            : "Confirm with a 6-digit authenticator code or recovery code."
        }
        maxWidth="max-w-md"
      >
        <form onSubmit={disableMfaWithFactors} className="space-y-4">
          {user?.has_password ? (
            <input
              type="password"
              autoComplete="current-password"
              value={mfaDisablePassword}
              onChange={(e) => setMfaDisablePassword(e.target.value)}
              placeholder="Current password"
              className="ios-input w-full px-3.5 py-2.5 text-[14.5px]"
            />
          ) : null}
          <SegmentedControl
            className="w-full"
            layoutId="mfa-disable-method"
            value={mfaDisableMethod}
            onChange={(next) => {
              setMfaDisableMethod(next);
              setMfaDisableInput("");
              setMfaDisableError(null);
            }}
            options={[
              { value: "code", label: "6-digit code" },
              { value: "recovery", label: "Recovery code" },
            ]}
          />
          <input
            type="text"
            inputMode={mfaDisableMethod === "code" ? "numeric" : "text"}
            autoComplete="one-time-code"
            value={mfaDisableInput}
            onChange={(e) => setMfaDisableInput(e.target.value)}
            placeholder={
              mfaDisableMethod === "code"
                ? "6-digit authenticator code"
                : "8–10 char or hyphenated recovery code"
            }
            className="ios-input w-full px-3.5 py-2.5 text-[14.5px]"
          />
          {mfaDisableError && (
            <div className="rounded-2xl bg-[var(--danger-soft)] px-3.5 py-2.5 text-[12.5px] font-medium text-[var(--danger)]">
              {mfaDisableError}
            </div>
          )}
          <div className="flex justify-end gap-2">
            <button
              type="button"
              onClick={() => {
                setMfaDisableOpen(false);
                setMfaDisableError(null);
              }}
              className="ios-btn-secondary rounded-full px-4 py-2 text-[13px]"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={mfaBusy || !mfaDisableInput.trim() || (Boolean(user?.has_password) && !mfaDisablePassword)}
              className="ios-btn-primary rounded-full px-4 py-2 text-[13px] disabled:opacity-50"
            >
              {mfaBusy ? "Working…" : "Disable 2FA"}
            </button>
          </div>
        </form>
      </ModalSheet>

      <ModalSheet
        open={mfaRegenOpen}
        onClose={() => {
          setMfaRegenOpen(false);
          setMfaRegenError(null);
        }}
        title="Regenerate recovery codes"
        subtitle={
          user?.has_password
            ? "Confirm with your password AND a 6-digit authenticator code or recovery code. Existing recovery codes will stop working."
            : "Confirm with a 6-digit authenticator code or recovery code. Existing recovery codes will stop working."
        }
        maxWidth="max-w-md"
      >
        <form onSubmit={regenerateRecoveryCodes} className="space-y-4">
          {user?.has_password ? (
            <input
              type="password"
              autoComplete="current-password"
              value={mfaRegenPassword}
              onChange={(e) => setMfaRegenPassword(e.target.value)}
              placeholder="Current password"
              className="ios-input w-full px-3.5 py-2.5 text-[14.5px]"
            />
          ) : null}
          <SegmentedControl
            className="w-full"
            layoutId="mfa-regen-method"
            value={mfaRegenMethod}
            onChange={(next) => {
              setMfaRegenMethod(next);
              setMfaRegenInput("");
              setMfaRegenError(null);
            }}
            options={[
              { value: "code", label: "6-digit code" },
              { value: "recovery", label: "Recovery code" },
            ]}
          />
          <input
            type="text"
            inputMode={mfaRegenMethod === "code" ? "numeric" : "text"}
            autoComplete="one-time-code"
            value={mfaRegenInput}
            onChange={(e) => setMfaRegenInput(e.target.value)}
            placeholder={
              mfaRegenMethod === "code"
                ? "6-digit authenticator code"
                : "8–10 char or hyphenated recovery code"
            }
            className="ios-input w-full px-3.5 py-2.5 text-[14.5px]"
          />
          {mfaRegenError && (
            <div className="rounded-2xl bg-[var(--danger-soft)] px-3.5 py-2.5 text-[12.5px] font-medium text-[var(--danger)]">
              {mfaRegenError}
            </div>
          )}
          <div className="flex justify-end gap-2">
            <button type="button" onClick={() => setMfaRegenOpen(false)} className="ios-btn-secondary rounded-full px-4 py-2 text-[13px]">
              Cancel
            </button>
            <button
              type="submit"
              disabled={mfaBusy || !mfaRegenInput.trim() || (Boolean(user?.has_password) && !mfaRegenPassword)}
              className="ios-btn-primary rounded-full px-4 py-2 text-[13px] disabled:opacity-50"
            >
              {mfaBusy ? "Working…" : "Generate new codes"}
            </button>
          </div>
        </form>
      </ModalSheet>
    </div>
  );
}
