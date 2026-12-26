"use client";

import React, { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { useAuth, useTheme, useToast } from "@/components/providers";
import { ModalSheet, PromptDialog, SegmentedControl, ToggleSwitch } from "@/components/ui/primitives";
import AvatarPicker from "@/components/kokonutui/avatar-picker";
import UndoButton from "@/components/kokonutui/undo-button";
import {
  changePassword,
  deleteAccount,
  downloadAccountExport,
  listSessions,
  listShares,
  mfaDisable,
  mfaEnable,
  mfaSetup,
  mfaStatus,
  requestEmailVerification,
  revokeSession as revokeSessionApi,
  revokeShare,
  updatePreferences,
  updateProfile,
} from "@/lib/backend";
import type { SessionInfo, ShareLinkInfo, User } from "@/lib/types";
import { formatRelativeTime, getInitials } from "@/lib/utils";

export default function SettingsPage() {
  const { user, system, setUser, refreshUser, logout } = useAuth();
  const { theme, setTheme } = useTheme();
  const { toast } = useToast();
  const router = useRouter();

  const [strictGrounding, setStrictGrounding] = useState(user?.preferences?.strict_grounding ?? true);
  const [inlineCitations, setInlineCitations] = useState(user?.preferences?.inline_citations ?? true);
  const [topK, setTopK] = useState(user?.preferences?.top_k ?? 6);
  const [sessions, setSessions] = useState<SessionInfo[]>([]);
  const [shares, setShares] = useState<ShareLinkInfo[]>([]);
  const [currentPw, setCurrentPw] = useState("");
  const [newPw, setNewPw] = useState("");
  const [confirmPw, setConfirmPw] = useState("");
  const [pwError, setPwError] = useState<string | null>(null);
  const [pwBusy, setPwBusy] = useState(false);
  const [displayName, setDisplayName] = useState(user?.full_name || "");
  const [nameBusy, setNameBusy] = useState(false);
  const [avatarOpen, setAvatarOpen] = useState(false);
  const [avatarBusy, setAvatarBusy] = useState(false);
  const [verifyUrl, setVerifyUrl] = useState("");
  const [mfaEnabled, setMfaEnabled] = useState(false);
  const [mfaPending, setMfaPending] = useState<{ secret: string; otpauth_url: string; recovery_codes: string[] } | null>(null);
  const [mfaCode, setMfaCode] = useState("");
  const [mfaBusy, setMfaBusy] = useState(false);
  const [deleteOpen, setDeleteOpen] = useState(false);
  const [mfaDisableOpen, setMfaDisableOpen] = useState(false);
  const [mfaDisableMethod, setMfaDisableMethod] = useState<"password" | "code" | "recovery">("password");
  const [mfaDisableInput, setMfaDisableInput] = useState("");
  const [mfaDisableError, setMfaDisableError] = useState<string | null>(null);

  useEffect(() => {
    if (user) {
      setStrictGrounding(user.preferences?.strict_grounding ?? true);
      setInlineCitations(user.preferences?.inline_citations ?? true);
      setTopK(user.preferences?.top_k ?? 6);
      setDisplayName(user.full_name);
    }
    listSessions()
      .then((items) => setSessions(items))
      .catch(() => {});
    listShares()
      .then((items) => setShares(items))
      .catch(() => {});
    mfaStatus()
      .then((data) => setMfaEnabled(Boolean(data.enabled)))
      .catch(() => {});
  }, [user]);

  const savePrefs = async (patch: Record<string, unknown>) => {
    try {
      const updated = await updatePreferences(patch);
      setUser(updated);
      toast("Preferences saved", "success");
    } catch (err) {
      toast((err as Error).message, "error");
    }
  };

  const revokeSession = async (id: string) => {
    try {
      await revokeSessionApi(id);
      setSessions((p) => p.filter((s) => s.id !== id));
      toast("Session revoked", "info");
    } catch (err) {
      toast((err as Error).message, "error");
    }
  };

  const handleRevokeShare = async (id: string) => {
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
    }
  };

  const performDeleteAccount = async (password?: string) => {
    try {
      await deleteAccount(password);
      setDeleteOpen(false);
      setUser(null);
      router.replace("/login");
    } catch (err) {
      toast((err as Error).message, "error");
    }
  };

  const handleDeleteAccount = () => {
    if (!confirm("Delete your account, all PDFs, vectors, and chat history permanently?")) return;
    if (!user?.has_password) {
      void performDeleteAccount(undefined);
      return;
    }
    setDeleteOpen(true);
  };

  const handleChangePassword = async (e: React.FormEvent) => {
    e.preventDefault();
    if (pwBusy) return;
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
      setPwBusy(false);
    }
  };

  const handleSaveName = async (e: React.FormEvent) => {
    e.preventDefault();
    if (nameBusy || displayName.trim().length < 2) return;
    setNameBusy(true);
    try {
      const updated = await updateProfile(displayName.trim());
      setUser(updated);
      toast("Profile updated", "success");
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      setNameBusy(false);
    }
  };

  const handleSaveAvatar = async (value: { seed: string; displayName: string }) => {
    if (avatarBusy) return;
    setAvatarBusy(true);
    try {
      const url = `https://api.dicebear.com/9.x/notionists/svg?seed=${encodeURIComponent(value.seed)}&backgroundColor=e5e5e5`;
      const updated = await updateProfile((user?.full_name || displayName || value.displayName).trim(), url);
      setUser(updated);
      setAvatarOpen(false);
      toast("Avatar updated", "success");
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      setAvatarBusy(false);
    }
  };

  const handleVerifyRequest = async () => {
    try {
      const res = await requestEmailVerification();
      const localUrl =
        res.verify_token && typeof window !== "undefined"
          ? `${window.location.origin}/verify-email?token=${encodeURIComponent(res.verify_token)}`
          : "";
      setVerifyUrl(localUrl || res.verify_url || "");
      toast(res.message || "Verification email sent", "success");
    } catch (err) {
      toast((err as Error).message, "error");
    }
  };

  const handleMfaSetup = async () => {
    setMfaBusy(true);
    try {
      const data = await mfaSetup();
      setMfaPending(data);
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      setMfaBusy(false);
    }
  };

  const handleMfaEnable = async () => {
    if (!mfaCode.trim()) return;
    setMfaBusy(true);
    try {
      await mfaEnable(mfaCode.trim());
      setMfaEnabled(true);
      setMfaPending(null);
      setMfaCode("");
      toast("Two-factor authentication enabled", "success");
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      setMfaBusy(false);
    }
  };

  const handleMfaDisable = () => {
    setMfaDisableMethod(user?.has_password ? "password" : "code");
    setMfaDisableInput("");
    setMfaDisableError(null);
    setMfaDisableOpen(true);
  };

  const disableMfaWithCode = async (
    code: string,
    method: "password" | "code" | "recovery" = mfaDisableMethod,
  ) => {
    const trimmed = code.trim();
    if (!trimmed) return;
    setMfaBusy(true);
    setMfaDisableError(null);
    try {
      let payload: { password?: string; code?: string; recovery_code?: string };
      if (method === "recovery") {
        payload = { recovery_code: trimmed };
      } else if (method === "code") {
        payload = { code: trimmed };
      } else if (/^\d{6}$/.test(trimmed)) {
        payload = { code: trimmed };
      } else if (/^[a-f0-9]{4,8}-[a-f0-9]{4,8}$/i.test(trimmed) || !user?.has_password) {
        payload = { recovery_code: trimmed };
      } else {
        payload = { password: trimmed };
      }
      await mfaDisable(payload);
      setMfaEnabled(false);
      setMfaDisableOpen(false);
      setMfaDisableInput("");
      toast("Two-factor authentication disabled", "info");
    } catch (err) {
      const message = (err as Error).message || "Could not disable two-factor authentication.";
      setMfaDisableError(message);
      toast(message, "error");
    } finally {
      setMfaBusy(false);
    }
  };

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
              onClick={() => setAvatarOpen(true)}
              className="relative flex h-16 w-16 shrink-0 items-center justify-center overflow-hidden rounded-full bg-[var(--accent)] text-[22px] font-semibold text-white transition hover:opacity-90"
              aria-label="Change avatar"
            >
              {user ? getInitials(user.full_name) : "U"}
              {user?.avatar_url && (
                <span
                  aria-hidden
                  className="absolute inset-0 bg-cover bg-center"
                  style={{ backgroundImage: `url("${user.avatar_url}")` }}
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
              onClick={() => setAvatarOpen(true)}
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
                  setTheme(m);
                  savePrefs({ theme: m });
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
                  onChange={(v) => { setStrictGrounding(v); savePrefs({ strict_grounding: v }); }}
                />
              </div>

              <div className="flex items-center justify-between gap-4 px-4 py-3.5">
                <div>
                  <p className="text-[14.5px] font-semibold">Top-K Chunks</p>
                  <p className="text-[12px] text-[var(--text-tertiary)]">Passages retrieved per question</p>
                </div>
                <select
                  value={topK}
                  onChange={(e) => { const n = Number(e.target.value); setTopK(n); savePrefs({ top_k: n }); }}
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
                  onChange={(v) => { setInlineCitations(v); savePrefs({ inline_citations: v }); }}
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
                  <p className="text-[14.5px] font-semibold">Google Account</p>
                  <p className="text-[12px] text-[var(--text-tertiary)]">{user?.email}</p>
                </div>
                <span className={system?.google_oauth_configured || system?.firebase_auth_configured ? "rounded-full bg-[var(--success-soft)] px-2.5 py-0.5 text-[11px] font-semibold text-[var(--success)]" : "rounded-full bg-[var(--warning-soft)] px-2.5 py-0.5 text-[11px] font-semibold text-[var(--warning)]"}>
                  {system?.firebase_auth_configured ? "Firebase Ready" : system?.google_oauth_configured ? "Connected" : "Setup Pending"}
                </span>
              </div>
              <div className="flex items-center justify-between px-4 py-3.5 text-[14px]">
                <span className="font-semibold">Sign-in method</span>
                <span className="text-[var(--text-secondary)]">
                  {user?.auth_provider === "google" ? "Google OAuth 2.0" : user?.auth_provider === "firebase" ? "Firebase Auth" : "Email & Password"}
                </span>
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
              <button type="submit" disabled={nameBusy} className="ios-btn-secondary rounded-full px-3.5 py-2 text-[12.5px] font-semibold">Save</button>
            </div>
            <div className="flex flex-wrap gap-2 pt-1">
              {!user?.email_verified ? (
                <button type="button" onClick={() => void handleVerifyRequest()} className="rounded-full bg-[var(--accent-soft)] px-3 py-1.5 text-[11.5px] font-semibold text-[var(--accent)]">Resend verification email</button>
              ) : null}
              <button type="button" onClick={() => void downloadAccountExport()} className="rounded-full bg-[var(--bg-secondary)] px-3 py-1.5 text-[11.5px] font-semibold text-[var(--text-secondary)]">Export my data</button>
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
              <button type="submit" disabled={pwBusy} className="ios-btn-primary w-full rounded-full py-2.5 text-[13.5px]">
                {pwBusy ? "Updating…" : "Update Password"}
              </button>
            </form>
          </section>

          <section className="space-y-2">
            <p className="px-1 text-[11px] font-semibold uppercase tracking-wider text-[var(--text-tertiary)]">
              Two-Factor Authentication
            </p>
            <div className="ios-card space-y-3 p-4">
              <div className="flex items-center justify-between gap-3">
                <p className="text-[13.5px] font-semibold">{mfaEnabled ? "Enabled" : mfaPending ? "Finish setup" : "Disabled"}</p>
                {mfaEnabled ? (
                  <button onClick={() => void handleMfaDisable()} disabled={mfaBusy} className="rounded-full bg-[var(--danger-soft)] px-3 py-1.5 text-[11.5px] font-semibold text-[var(--danger)]">Disable</button>
                ) : !mfaPending ? (
                  <button onClick={() => void handleMfaSetup()} disabled={mfaBusy} className="ios-btn-secondary rounded-full px-3 py-1.5 text-[11.5px] font-semibold">Set up 2FA</button>
                ) : null}
              </div>
              {mfaPending ? (
                <>
                  <p className="break-all rounded-xl bg-[var(--bg-secondary)] px-3 py-2 text-[11.5px] font-mono">Secret: {mfaPending.secret}</p>
                  <p className="break-all text-[11.5px] text-[var(--text-secondary)]">Recovery codes: {mfaPending.recovery_codes.join(", ")}</p>
                  <div className="flex gap-2">
                    <input value={mfaCode} onChange={(e) => setMfaCode(e.target.value)} placeholder="6-digit code" className="ios-input flex-1 min-w-0 px-3 py-2 text-[13px]" />
                    <button onClick={() => void handleMfaEnable()} disabled={mfaBusy} className="ios-btn-primary rounded-full px-3.5 py-2 text-[12px]">Verify & Enable</button>
                  </div>
                </>
              ) : null}
            </div>
          </section>

          <section className="space-y-2">
            <p className="px-1 text-[11px] font-semibold uppercase tracking-wider text-[var(--text-tertiary)]">
              Active Devices
            </p>
            <div className="ios-card overflow-hidden divide-y divide-[var(--separator)]">
              {sessions.map((s) => (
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
              {shares.length === 0 ? (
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
                        onClick={() => void handleRevokeShare(s.id)}
                        className="rounded-full bg-[var(--danger-soft)] px-3 py-1.5 text-[11.5px] font-semibold text-[var(--danger)]"
                      >
                        Revoke
                      </button>
                    ) : null}
                  </div>
                ))
              )}
            </div>
          </section>

          <div className="ios-card overflow-hidden divide-y divide-[var(--separator)]">
            <button
              onClick={async () => { await logout(); router.replace("/login"); }}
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
        title="Choose your avatar"
        subtitle="Drag the coin or shuffle to pick a face for your profile."
        maxWidth="max-w-xl"
      >
        <AvatarPicker
          defaultValue={{ displayName: user?.full_name || "User", variant: 0 }}
          title="Notionist avatar"
          description="A generated face from your display name. Drag to flip or shuffle."
          submitLabel={avatarBusy ? "Saving…" : "Use this avatar"}
          onComplete={(value) => void handleSaveAvatar(value)}
        />
      </ModalSheet>

      <PromptDialog
        open={deleteOpen}
        onClose={() => setDeleteOpen(false)}
        title="Delete account"
        description="Enter your password to permanently delete your account and all data."
        inputType="password"
        placeholder="Your password"
        required
        confirmLabel="Delete account"
        onSubmit={(value) => performDeleteAccount(value)}
      />
      <ModalSheet
        open={mfaDisableOpen}
        onClose={() => {
          setMfaDisableOpen(false);
          setMfaDisableError(null);
        }}
        title="Disable two-factor authentication"
        subtitle={
          user?.has_password
            ? "Confirm with your password, a 6-digit authenticator code, or a recovery code."
            : "Confirm with a 6-digit authenticator code or a recovery code."
        }
        maxWidth="max-w-md"
      >
        <form
          onSubmit={(e) => {
            e.preventDefault();
            void disableMfaWithCode(mfaDisableInput, mfaDisableMethod);
          }}
          className="space-y-4"
        >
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
              ...(user?.has_password ? [{ value: "password" as const, label: "Password" }] : []),
              { value: "code" as const, label: "6-digit code" },
              { value: "recovery" as const, label: "Recovery code" },
            ]}
          />
          <input
            autoFocus
            type={mfaDisableMethod === "password" ? "password" : "text"}
            inputMode={mfaDisableMethod === "code" ? "numeric" : "text"}
            autoComplete={mfaDisableMethod === "password" ? "current-password" : "one-time-code"}
            value={mfaDisableInput}
            onChange={(e) => setMfaDisableInput(e.target.value)}
            placeholder={
              mfaDisableMethod === "password"
                ? "Account password"
                : mfaDisableMethod === "code"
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
              disabled={mfaBusy || !mfaDisableInput.trim()}
              className="ios-btn-primary rounded-full px-4 py-2 text-[13px]"
            >
              {mfaBusy ? "Working…" : "Disable 2FA"}
            </button>
          </div>
        </form>
      </ModalSheet>
    </div>
  );
}
