"use client";

import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { Check, Copy, Plus, RefreshCw, Search, UserCog, X } from "lucide-react";
import { useAuth, useToast } from "@/components/AdminProviders";
import { ModalSheet, PromptDialog } from "@/components/ui/primitives";
import {
  createAdminUser,
  deleteAdminUser,
  impersonateAdminUser,
  listAdminUsers,
  resetAdminUserPassword,
  revokeAdminUserSessions,
  updateAdminUser,
} from "@/lib/admin-backend";
import type { AdminUserRow, UserRole } from "@/lib/types";
import {
  canImpersonateUsers,
  canManageTargetUser,
  canManageUsers,
  grantableRoles,
} from "@/lib/permissions";
import { cn, formatBytes, getInitials } from "@/lib/utils";

const STATUS_BADGE_MAP: Record<string, { label: string; className: string }> = {
  active: { label: "Active", className: "bg-[var(--success-soft)] text-[var(--success)]" },
  suspended: { label: "Suspended", className: "bg-[var(--danger-soft)] text-[var(--danger)]" },
  pending_verification: { label: "Pending Verification", className: "bg-[var(--warning-soft)] text-[var(--warning)]" },
  deleted: { label: "Deleted", className: "bg-[var(--bg-secondary)] text-[var(--text-tertiary)]" },
};

export default function AdminUsersPage() {
  const router = useRouter();
  const { toast } = useToast();
  const { user, refreshUser } = useAuth();
  const actorRole = user?.role || "user";
  const canManage = canManageUsers(actorRole);
  const roles = useMemo(() => grantableRoles(actorRole), [actorRole]);
  const canImpersonate = canImpersonateUsers(actorRole);
  const [users, setUsers] = useState<AdminUserRow[]>([]);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [q, setQ] = useState("");
  const [filterBy, setFilterBy] = useState("all");
  const [editUser, setEditUser] = useState<AdminUserRow | null>(null);
  const [quotaMb, setQuotaMb] = useState(500);
  const [quotaInput, setQuotaInput] = useState("500");
  const [role, setRole] = useState<UserRole>("user");
  const [createOpen, setCreateOpen] = useState(false);
  const [newForm, setNewForm] = useState({ full_name: "", email: "", password: "", role: "user" as UserRole, force_password_reset: true });
  const [tempPassword, setTempPassword] = useState("");
  const [resetLink, setResetLink] = useState("");
  const [deleteTarget, setDeleteTarget] = useState<AdminUserRow | null>(null);
  const [savingUser, setSavingUser] = useState(false);
  const [creatingUser, setCreatingUser] = useState(false);
  const [busyUserId, setBusyUserId] = useState<string | null>(null);
  const loadReqIdRef = useRef(0);
  const didMountRef = useRef(false);

  const load = useCallback(async (fresh = false) => {
    const reqId = ++loadReqIdRef.current;
    if (fresh) setRefreshing(true);
    try {
      const res = await listAdminUsers(q.trim(), "all", fresh ? { fresh: true } : undefined);
      if (reqId !== loadReqIdRef.current) return;
      setUsers(res.users);
      setLoadError(null);
    } catch (err) {
      if (reqId !== loadReqIdRef.current) return;
      const msg = (err as Error).message || "Failed to load users.";
      setLoadError(msg);
      toast(msg, "error");
    } finally {
      if (reqId === loadReqIdRef.current) {
        setLoading(false);
        setRefreshing(false);
      }
    }
  }, [q, toast]);

  useEffect(() => {
    if (!didMountRef.current) {
      didMountRef.current = true;
      void load(false);
      return;
    }
    const t = setTimeout(() => void load(false), 250);
    return () => clearTimeout(t);
  }, [load]);

  useEffect(() => {
    return () => {
      loadReqIdRef.current += 1;
    };
  }, []);

  const filteredUsers = useMemo(() => {
    if (filterBy === "users") return users.filter((u) => u.role === "user");
    if (filterBy === "admins") return users.filter((u) => ["moderator", "admin", "super_admin"].includes(u.role));
    if (filterBy === "google") return users.filter((u) => u.auth_provider === "google");
    if (filterBy === "suspended") return users.filter((u) => String(u.status) === "suspended");
    if (filterBy === "pending_verification") return users.filter((u) => String(u.status) === "pending_verification");
    if (filterBy === "deleted") return users.filter((u) => String(u.status) === "deleted");
    return users;
  }, [users, filterBy]);

  const handleSaveUser = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!editUser || savingUser) return;
    const trimmed = quotaInput.trim();
    const parsedQuota = Number(trimmed);
    if (!trimmed || !Number.isFinite(parsedQuota) || parsedQuota < 10 || parsedQuota > 102400) {
      toast("Enter a storage quota between 10 and 102,400 MB.", "error");
      return;
    }
    setSavingUser(true);
    try {
      await updateAdminUser(editUser.id, { role, quotaMb: Math.round(parsedQuota) });
      toast("Updated user quota & role", "success");
      setEditUser(null);
      await load();
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      setSavingUser(false);
    }
  };

  const handleToggleSuspend = async (u: AdminUserRow) => {
    if (busyUserId) return;
    const currentStatus = String(u.status || "active");
    if (currentStatus === "deleted") return;
    const next = currentStatus === "active" ? "suspended" : "active";
    if (!window.confirm(`${next === "suspended" ? "Suspend" : "Activate"} ${u.email}?`)) return;
    setBusyUserId(u.id);
    try {
      await updateAdminUser(u.id, { status: next });
      toast(`${u.full_name} is now ${next}`, "info");
      await load();
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      setBusyUserId(null);
    }
  };

  const handleRevoke = async (u: AdminUserRow) => {
    if (busyUserId) return;
    if (!window.confirm(`Revoke all active sessions for ${u.email}?`)) return;
    setBusyUserId(u.id);
    try {
      await revokeAdminUserSessions(u.id);
      toast(`Revoked sessions for ${u.email}`, "info");
      await load();
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      setBusyUserId(null);
    }
  };

  const handleCreateUser = async (e: React.FormEvent) => {
    e.preventDefault();
    if (creatingUser) return;
    setCreatingUser(true);
    try {
      const res = await createAdminUser({
        full_name: newForm.full_name.trim(),
        email: newForm.email.trim(),
        password: newForm.password.trim() || undefined,
        role: newForm.role,
        force_password_reset: newForm.force_password_reset,
      });
      setTempPassword(res.temporary_password || "");
      setCreateOpen(false);
      setNewForm({ full_name: "", email: "", password: "", role: "user", force_password_reset: true });
      await load();
      toast("User created", "success");
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      setCreatingUser(false);
    }
  };

  const handleResetPassword = async (u: AdminUserRow) => {
    if (busyUserId) return;
    if (!window.confirm(`Send a password reset and revoke sessions for ${u.email}?`)) return;
    setBusyUserId(u.id);
    try {
      const res = (await resetAdminUserPassword(u.id, true)) as {
        reset_url?: string | null;
        message?: string;
        emailed?: boolean;
      };
      if (res.reset_url) {
        try {
          const parsed = new URL(res.reset_url, window.location.origin);
          if (parsed.protocol === "http:" || parsed.protocol === "https:") {
            parsed.protocol = window.location.protocol;
            parsed.host = window.location.host;
            setResetLink(parsed.toString());
          }
        } catch {
          setResetLink("");
        }
        toast("Reset link generated", "success");
      } else {
        setResetLink("");
        toast(res.message || "Password reset email sent", "success");
      }
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      setBusyUserId(null);
    }
  };

  const handleImpersonate = async (u: AdminUserRow) => {
    if (busyUserId) return;
    if (!window.confirm(`Impersonate ${u.email} for 15 minutes?`)) return;
    setBusyUserId(u.id);
    try {
      await impersonateAdminUser(u.id);
      await refreshUser();
      toast(`Impersonating ${u.email}`, "info");
      router.push("/");
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      setBusyUserId(null);
    }
  };

  const copySecret = async (value: string, label: string) => {
    try {
      await navigator.clipboard.writeText(value);
      toast(`${label} copied`, "success");
    } catch {
      toast("Clipboard access unavailable", "error");
    }
  };

  const handleDelete = (u: AdminUserRow) => {
    setDeleteTarget(u);
  };

  const confirmDeleteUser = async (confirmation: string) => {
    if (!deleteTarget) return;
    try {
      await deleteAdminUser(deleteTarget.id, confirmation, "soft");
      setDeleteTarget(null);
      await load();
      toast("User deleted", "info");
    } catch (err) {
      toast((err as Error).message, "error");
    }
  };

  return (
    <div className="mx-auto w-full max-w-6xl px-4 py-6 sm:px-7 lg:px-8 space-y-5">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-[32px] sm:text-[36px] font-bold tracking-[-0.03em] leading-tight">
            Users &amp; Quotas
          </h1>
          <p className="mt-0.5 text-[14px] text-[var(--text-secondary)]">
            Manage accounts, storage quotas per tenant, roles, and active sessions.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            disabled={loading || refreshing}
            onClick={() => void load(true)}
            className="ios-btn-secondary inline-flex items-center gap-1.5 rounded-full px-3.5 py-2 text-[13px] font-semibold disabled:opacity-50"
          >
            <RefreshCw className={cn("h-3.5 w-3.5", refreshing && "animate-spin")} />
            Refresh
          </button>
          {canManage ? (
            <button onClick={() => setCreateOpen(true)} className="ios-btn-primary inline-flex items-center gap-1.5 rounded-full px-4 py-2 text-[13px]">
              <Plus className="h-4 w-4" /> New user
            </button>
          ) : null}
        </div>
      </div>

      {tempPassword ? (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-2xl bg-[var(--accent-soft)] px-4 py-2.5 text-[12.5px] text-[var(--accent)]">
          <p className="min-w-0 break-all">
            Temporary password (copy now): <span className="font-mono font-semibold">{tempPassword}</span>
          </p>
          <div className="flex shrink-0 items-center gap-1.5">
            <button
              type="button"
              onClick={() => void copySecret(tempPassword, "Temporary password")}
              className="inline-flex items-center gap-1 rounded-full bg-[var(--bg-surface)] px-2.5 py-1 text-[11.5px] font-semibold border border-[var(--separator)]"
            >
              <Copy className="h-3 w-3" /> Copy
            </button>
            <button
              type="button"
              onClick={() => setTempPassword("")}
              className="rounded-full p-1 hover:bg-[var(--accent)]/15"
              aria-label="Dismiss temporary password"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>
      ) : null}
      {resetLink ? (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-2xl bg-[var(--accent-soft)] px-4 py-2.5 text-[12.5px] text-[var(--accent)]">
          <p className="min-w-0 flex-1 break-all">
            Reset link (copy now): {resetLink}
          </p>
          <div className="flex shrink-0 items-center gap-1.5">
            <button
              type="button"
              onClick={() => void copySecret(resetLink, "Reset link")}
              className="inline-flex items-center gap-1 rounded-full bg-[var(--bg-surface)] px-2.5 py-1 text-[11.5px] font-semibold border border-[var(--separator)]"
            >
              <Copy className="h-3 w-3" /> Copy
            </button>
            <button
              type="button"
              onClick={() => setResetLink("")}
              className="rounded-full p-1 hover:bg-[var(--accent)]/15"
              aria-label="Dismiss reset link"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>
      ) : null}

      <div className="flex flex-wrap items-center gap-2.5">
        <div className="relative flex-1 min-w-[200px] max-w-xs">
          <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-[var(--text-tertiary)]" />
          <input
            value={q}
            onChange={(e) => setQ(e.target.value)}
            placeholder="Search name, email or domain"
            className="ios-input rounded-full w-full py-2 pl-9 pr-3 text-[13.5px]"
          />
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          {[
            { id: "all", label: "All" },
            { id: "users", label: "Users" },
            { id: "admins", label: "Admins" },
            { id: "google", label: "Google OAuth" },
            { id: "suspended", label: "Suspended" },
            { id: "pending_verification", label: "Pending" },
            { id: "deleted", label: "Deleted" },
          ].map((f) => (
            <button
              key={f.id}
              onClick={() => setFilterBy(f.id)}
              className={cn(
                "rounded-full px-3.5 py-1.5 text-[12.5px] font-semibold transition border",
                filterBy === f.id ? "bg-[var(--accent)] text-white border-transparent" : "bg-[var(--bg-surface)] text-[var(--text-secondary)] border-[var(--separator)]",
              )}
            >
              {f.label}
            </button>
          ))}
        </div>
      </div>

      {/* Clean Apple Data Table */}
      <div className="ios-card overflow-x-auto">
        <table className="w-full min-w-[780px] text-left">
          <thead>
            <tr className="border-b border-[var(--separator)] text-[10.5px] font-semibold uppercase tracking-wider text-[var(--text-tertiary)]">
              <th className="px-4 py-3">User</th>
              <th className="px-3 py-3">Auth</th>
              <th className="px-3 py-3">PDFs</th>
              <th className="px-3 py-3">Storage</th>
              <th className="px-3 py-3">Status</th>
              <th className="px-4 py-3 text-right">Actions</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-[var(--separator)] text-[13.5px]">
            {loadError ? (
              <tr>
                <td colSpan={6} className="px-4 py-8 text-center space-y-2.5">
                  <p className="text-[13px] font-semibold text-[var(--danger)]">{loadError}</p>
                  <button
                    type="button"
                    disabled={loading || refreshing}
                    onClick={() => void load(true)}
                    className="ios-btn-secondary rounded-full px-4 py-1.5 text-[12.5px] font-semibold disabled:opacity-50"
                  >
                    Retry
                  </button>
                </td>
              </tr>
            ) : loading ? (
              <tr>
                <td colSpan={6} className="px-4 py-8 text-center text-[13px] text-[var(--text-tertiary)]">
                  Loading users…
                </td>
              </tr>
            ) : filteredUsers.length === 0 ? (
              <tr>
                <td colSpan={6} className="px-4 py-8 text-center text-[13px] text-[var(--text-tertiary)]">
                  No users match your filter.
                </td>
              </tr>
            ) : filteredUsers.map((u) => {
              const pct = Math.min(100, Math.round((u.storage_used_b / Math.max(1, u.storage_quota_b)) * 100));
              const manageable = canManageTargetUser(actorRole, user?.id, { id: u.id, role: u.role });
              const isSelf = u.id === user?.id;
              const statusKey = String(u.status || "active");
              const isDeleted = statusKey === "deleted";
              const statusBadge = STATUS_BADGE_MAP[statusKey] || {
                label: statusKey.replace(/_/g, " "),
                className: "bg-[var(--bg-secondary)] text-[var(--text-secondary)]",
              };
              const isBusy = busyUserId === u.id;
              return (
                <tr key={u.id} className="hover:bg-[var(--bg-secondary)]/45">
                  <td className="px-4 py-3.5">
                    <div className="flex items-center gap-3">
                      <div className="flex h-8.5 w-8.5 shrink-0 items-center justify-center rounded-full bg-[var(--bg-secondary)] text-[11.5px] font-semibold text-[var(--text-primary)]">
                        {getInitials(u.full_name)}
                      </div>
                      <div className="min-w-0">
                        <p className="truncate font-semibold leading-tight">{u.full_name}</p>
                        <p className="truncate text-[11.5px] text-[var(--text-tertiary)]">{u.email}</p>
                      </div>
                    </div>
                  </td>
                  <td className="px-3 py-3.5">
                    <span className={cn(
                      "rounded-full px-2.5 py-0.5 text-[11px] font-semibold",
                      u.auth_provider === "google" || u.auth_provider === "firebase"
                        ? "bg-[var(--accent-soft)] text-[var(--accent)]"
                        : "bg-[var(--bg-secondary)] text-[var(--text-secondary)]",
                    )}>
                      {u.auth_provider === "google" ? "Google" : u.auth_provider === "firebase" ? "Firebase" : "Email"}
                    </span>
                  </td>
                  <td className="px-3 py-3.5 font-semibold tabular-nums">{u.doc_count}</td>
                  <td className="px-3 py-3.5 w-44">
                    <div className="h-1.5 overflow-hidden rounded-full bg-[var(--bg-secondary)]">
                      <div
                        className="h-full rounded-full"
                        style={{ width: `${Math.max(pct, u.storage_used_b > 0 ? 4 : 0)}%`, backgroundColor: pct > 80 ? "var(--warning)" : "var(--accent)" }}
                      />
                    </div>
                    <p className="mt-1 text-[11px] text-[var(--text-tertiary)] tabular-nums">
                      {formatBytes(u.storage_used_b)} / {formatBytes(u.storage_quota_b)}
                    </p>
                  </td>
                  <td className="px-3 py-3.5">
                    <span className={cn(
                      "rounded-full px-2.5 py-0.5 text-[11px] font-semibold",
                      statusBadge.className,
                    )}>
                      {statusBadge.label}
                    </span>
                    <p className="mt-1 text-[10.5px] font-semibold uppercase tracking-wider text-[var(--text-tertiary)]">
                      {u.role.replace("_", " ")}
                    </p>
                  </td>
                  <td className="px-4 py-3.5 text-right whitespace-nowrap space-x-3 text-[12px] font-semibold">
                    {isDeleted ? (
                      <span className="text-[11.5px] font-normal text-[var(--text-tertiary)]">Account deleted</span>
                    ) : manageable ? (
                      <>
                        <button
                          disabled={isBusy}
                          onClick={() => {
                            const mb = Math.round(u.storage_quota_b / (1024 * 1024));
                            setEditUser(u);
                            setQuotaMb(mb);
                            setQuotaInput(String(mb));
                            setRole(u.role);
                          }}
                          className="text-[var(--accent)] hover:underline disabled:opacity-40"
                        >
                          Edit Quota
                        </button>
                        <button disabled={isBusy} onClick={() => void handleToggleSuspend(u)} className="text-[var(--accent)] hover:underline disabled:opacity-40">
                          {statusKey === "active" ? "Suspend" : "Activate"}
                        </button>
                        <button disabled={isBusy} onClick={() => void handleRevoke(u)} className="text-[var(--danger)] hover:underline disabled:opacity-40">
                          Revoke Sessions
                        </button>
                        <button disabled={isBusy} onClick={() => void handleResetPassword(u)} className="text-[var(--accent)] hover:underline disabled:opacity-40">
                          Reset Password
                        </button>
                        {canImpersonate && !isSelf && statusKey === "active" ? (
                          <button disabled={isBusy} onClick={() => void handleImpersonate(u)} className="text-[var(--accent)] hover:underline disabled:opacity-40" title="Super admins only">
                            <UserCog className="mr-0.5 inline h-3.5 w-3.5" />Impersonate
                          </button>
                        ) : null}
                        {!isSelf ? (
                          <button disabled={isBusy} onClick={() => void handleDelete(u)} className="text-[var(--danger)] hover:underline disabled:opacity-40">
                            Delete
                          </button>
                        ) : null}
                      </>
                    ) : (
                      <span className="text-[11.5px] font-normal text-[var(--text-tertiary)]">Read only</span>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      <ModalSheet open={!!editUser} onClose={() => setEditUser(null)} title={`Edit ${editUser?.full_name || ""}`} maxWidth="max-w-md">
        <form onSubmit={handleSaveUser} className="space-y-4">
          <div>
            <label className="mb-1 block text-[12.5px] font-semibold text-[var(--text-secondary)]">Role</label>
            <select value={role} onChange={(e) => setRole(e.target.value as UserRole)} className="ios-input w-full px-3.5 py-2.5 text-[14.5px]">
              {roles.map((r) => (
                <option key={r} value={r}>{r.replace("_", " ")}</option>
              ))}
            </select>
          </div>
          <div>
            <div className="mb-1 flex items-center justify-between gap-2">
              <label className="text-[12.5px] font-semibold text-[var(--text-secondary)]">
                Storage Quota (MB)
              </label>
              <input
                type="number"
                min={10}
                max={102400}
                step={10}
                value={quotaInput}
                onChange={(e) => {
                  setQuotaInput(e.target.value);
                  const n = Number(e.target.value);
                  if (e.target.value.trim() !== "" && Number.isFinite(n)) {
                    setQuotaMb(Math.max(10, Math.round(n)));
                  }
                }}
                aria-label="Storage quota in MB"
                className="ios-input w-28 px-2.5 py-1 text-right text-[13px] tabular-nums"
              />
            </div>
            <input
              type="range"
              min={Math.min(10, quotaMb)}
              max={Math.max(2000, quotaMb)}
              step={50}
              value={quotaMb}
              onChange={(e) => {
                const next = Number(e.target.value);
                setQuotaMb(next);
                setQuotaInput(String(next));
              }}
              aria-label="Storage quota slider"
              className="w-full accent-[var(--accent)]"
            />
          </div>
          <button type="submit" disabled={savingUser} className="ios-btn-primary w-full rounded-full py-2.5 text-[14.5px] disabled:opacity-50">
            {savingUser ? "Saving…" : "Save Changes"}
          </button>
        </form>
      </ModalSheet>

      <ModalSheet open={createOpen} onClose={() => setCreateOpen(false)} title="Create user" maxWidth="max-w-md">
        <form onSubmit={handleCreateUser} className="space-y-3.5">
          <input required value={newForm.full_name} onChange={(e) => setNewForm({ ...newForm, full_name: e.target.value })} placeholder="Full name" className="ios-input w-full px-3.5 py-2.5 text-[14px]" />
          <input required type="email" value={newForm.email} onChange={(e) => setNewForm({ ...newForm, email: e.target.value })} placeholder="Email" className="ios-input w-full px-3.5 py-2.5 text-[14px]" />
          <input type="password" value={newForm.password} onChange={(e) => setNewForm({ ...newForm, password: e.target.value })} placeholder="Password (leave empty to generate)" className="ios-input w-full px-3.5 py-2.5 text-[14px]" />
          <select value={newForm.role} onChange={(e) => setNewForm({ ...newForm, role: e.target.value as UserRole })} className="ios-input w-full px-3.5 py-2.5 text-[14px]">
            {roles.map((r) => (
              <option key={r} value={r}>{r.replace("_", " ")}</option>
            ))}
          </select>
          <label className="flex items-center gap-2 text-[12.5px] text-[var(--text-secondary)]">
            <input type="checkbox" checked={newForm.force_password_reset} onChange={(e) => setNewForm({ ...newForm, force_password_reset: e.target.checked })} />
            Require password change at first login
          </label>
          <button type="submit" disabled={creatingUser} className="ios-btn-primary inline-flex w-full items-center justify-center gap-1.5 rounded-full py-2.5 text-[14.5px] disabled:opacity-50"><Check className="h-4 w-4" /> {creatingUser ? "Creating…" : "Create user"}</button>
        </form>
      </ModalSheet>

      <PromptDialog
        open={!!deleteTarget}
        onClose={() => setDeleteTarget(null)}
        title={`Soft-delete ${deleteTarget?.email || "user"}`}
        description={
          user?.has_password
            ? "Confirm your admin password to delete this user."
            : "Type your admin account email to confirm deleting this user."
        }
        inputType={user?.has_password ? "password" : "text"}
        placeholder={user?.has_password ? "Admin password" : "Admin email"}
        required
        confirmLabel="Delete user"
        onSubmit={(value) => confirmDeleteUser(value)}
      />
    </div>
  );
}
