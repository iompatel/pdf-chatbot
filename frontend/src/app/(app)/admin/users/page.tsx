"use client";

import React, { useCallback, useEffect, useState } from "react";
import { Check, Plus, Search, UserCog } from "lucide-react";
import { useAuth, useToast } from "@/components/providers";
import { ModalSheet, PromptDialog } from "@/components/ui/primitives";
import {
  createAdminUser,
  deleteAdminUser,
  impersonateAdminUser,
  listAdminUsers,
  resetAdminUserPassword,
  revokeAdminUserSessions,
  updateAdminUser,
} from "@/lib/backend";
import type { AdminUserRow, UserRole } from "@/lib/types";
import {
  canImpersonateUsers,
  canManageTargetUser,
  canManageUsers,
  grantableRoles,
} from "@/lib/permissions";
import { cn, formatBytes, getInitials } from "@/lib/utils";
import { apiFetch } from "@/lib/api";

export default function AdminUsersPage() {
  const { toast } = useToast();
  const { user, refreshUser } = useAuth();
  const actorRole = user?.role || "user";
  const canManage = canManageUsers(actorRole);
  const roles = grantableRoles(actorRole);
  const canImpersonate = canImpersonateUsers(actorRole);
  const [users, setUsers] = useState<AdminUserRow[]>([]);
  const [q, setQ] = useState("");
  const [filterBy, setFilterBy] = useState("all");
  const [editUser, setEditUser] = useState<AdminUserRow | null>(null);
  const [quotaMb, setQuotaMb] = useState(500);
  const [role, setRole] = useState<UserRole>("user");
  const [createOpen, setCreateOpen] = useState(false);
  const [newForm, setNewForm] = useState({ full_name: "", email: "", password: "", role: "user" as UserRole, force_password_reset: true });
  const [tempPassword, setTempPassword] = useState("");
  const [resetLink, setResetLink] = useState("");
  const [impersonating, setImpersonating] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<AdminUserRow | null>(null);

  const load = useCallback(async () => {
    try {
      const res = await listAdminUsers(q.trim(), filterBy);
      setUsers(res.users);
    } catch (err) {
      toast((err as Error).message, "error");
    }
  }, [q, filterBy, toast]);

  useEffect(() => {
    const t = setTimeout(load, 120);
    return () => clearTimeout(t);
  }, [load]);

  useEffect(() => {
    let cancelled = false;
    apiFetch<{ impersonating?: unknown }>("/api/v1/me")
      .then((res) => {
        if (!cancelled) setImpersonating(Boolean(res.impersonating));
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, []);

  const handleSaveUser = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!editUser) return;
    try {
      await updateAdminUser(editUser.id, { role, quotaMb });
      toast("Updated user quota & role", "success");
      setEditUser(null);
      load();
    } catch (err) {
      toast((err as Error).message, "error");
    }
  };

  const handleToggleSuspend = async (u: AdminUserRow) => {
    const next = u.status === "suspended" ? "active" : "suspended";
    try {
      await updateAdminUser(u.id, { status: next });
      toast(`${u.full_name} is now ${next}`, "info");
      load();
    } catch (err) {
      toast((err as Error).message, "error");
    }
  };

  const handleRevoke = async (u: AdminUserRow) => {
    try {
      await revokeAdminUserSessions(u.id);
      toast(`Revoked sessions for ${u.email}`, "info");
      load();
    } catch (err) {
      toast((err as Error).message, "error");
    }
  };

  const handleCreateUser = async (e: React.FormEvent) => {
    e.preventDefault();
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
    }
  };

  const handleResetPassword = async (u: AdminUserRow) => {
    try {
      const res = await resetAdminUserPassword(u.id, true);
      try {
        const parsed = new URL(res.reset_url, window.location.origin);
        parsed.protocol = window.location.protocol;
        parsed.host = window.location.host;
        setResetLink(parsed.toString());
      } catch {
        setResetLink(res.reset_url);
      }
      toast("Reset link generated", "success");
    } catch (err) {
      toast((err as Error).message, "error");
    }
  };

  const handleImpersonate = async (u: AdminUserRow) => {
    if (!window.confirm(`Impersonate ${u.email} for 30 minutes?`)) return;
    try {
      await impersonateAdminUser(u.id);
      setImpersonating(true);
      await refreshUser();
      toast(`Impersonating ${u.email}`, "info");
    } catch (err) {
      toast((err as Error).message, "error");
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
        {canManage ? (
          <button onClick={() => setCreateOpen(true)} className="ios-btn-primary inline-flex items-center gap-1.5 rounded-full px-4 py-2 text-[13px]">
            <Plus className="h-4 w-4" /> New user
          </button>
        ) : null}
      </div>

      {impersonating ? (
        <button
          onClick={async () => {
            const { stopImpersonation } = await import("@/lib/backend");
            try {
              await stopImpersonation();
              setImpersonating(false);
              await refreshUser();
              toast("Impersonation stopped", "info");
            } catch (err) {
              toast((err as Error).message, "error");
            }
          }}
          className="w-full rounded-2xl bg-[var(--warning-soft)] px-4 py-2.5 text-[13px] font-semibold text-[var(--warning)]"
        >
          Stop impersonating
        </button>
      ) : null}

      {tempPassword ? (
        <p className="rounded-2xl bg-[var(--accent-soft)] px-4 py-2.5 text-[12.5px] text-[var(--accent)]">
          Temporary password (copy now): <span className="font-mono font-semibold">{tempPassword}</span>
        </p>
      ) : null}
      {resetLink ? (
        <p className="break-all rounded-2xl bg-[var(--accent-soft)] px-4 py-2.5 text-[12.5px] text-[var(--accent)]">
          Reset link (copy now): {resetLink}
        </p>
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
            {users.map((u) => {
              const pct = Math.min(100, Math.round((u.storage_used_b / Math.max(1, u.storage_quota_b)) * 100));
              const manageable = canManageTargetUser(actorRole, user?.id, { id: u.id, role: u.role });
              const isSelf = u.id === user?.id;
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
                      u.auth_provider === "google" ? "bg-[var(--accent-soft)] text-[var(--accent)]" : "bg-[var(--bg-secondary)] text-[var(--text-secondary)]",
                    )}>
                      {u.auth_provider === "google" ? "Google" : "Email"}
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
                      u.status === "active" ? "bg-[var(--success-soft)] text-[var(--success)]" : "bg-[var(--danger-soft)] text-[var(--danger)]",
                    )}>
                      {u.status === "active" ? "Active" : "Suspended"}
                    </span>
                    <p className="mt-1 text-[10.5px] font-semibold uppercase tracking-wider text-[var(--text-tertiary)]">
                      {u.role.replace("_", " ")}
                    </p>
                  </td>
                  <td className="px-4 py-3.5 text-right whitespace-nowrap space-x-3 text-[12px] font-semibold">
                    {manageable ? (
                      <>
                        <button
                          onClick={() => {
                            setEditUser(u);
                            setQuotaMb(Math.round(u.storage_quota_b / (1024 * 1024)));
                            setRole(u.role);
                          }}
                          className="text-[var(--accent)] hover:underline"
                        >
                          Edit Quota
                        </button>
                        <button onClick={() => handleToggleSuspend(u)} className="text-[var(--accent)] hover:underline">
                          {u.status === "suspended" ? "Activate" : "Suspend"}
                        </button>
                        <button onClick={() => handleRevoke(u)} className="text-[var(--danger)] hover:underline">
                          Revoke Sessions
                        </button>
                        <button onClick={() => void handleResetPassword(u)} className="text-[var(--accent)] hover:underline">
                          Reset Password
                        </button>
                        {canImpersonate && !isSelf ? (
                          <button onClick={() => void handleImpersonate(u)} className="text-[var(--accent)] hover:underline" title="Super admins only">
                            <UserCog className="mr-0.5 inline h-3.5 w-3.5" />Impersonate
                          </button>
                        ) : null}
                        {!isSelf ? (
                          <button onClick={() => void handleDelete(u)} className="text-[var(--danger)] hover:underline">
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
            <label className="mb-1 block text-[12.5px] font-semibold text-[var(--text-secondary)]">
              Storage Quota: {quotaMb} MB
            </label>
            <input type="range" min={100} max={2000} step={50} value={quotaMb} onChange={(e) => setQuotaMb(Number(e.target.value))} className="w-full accent-[var(--accent)]" />
          </div>
          <button type="submit" className="ios-btn-primary w-full rounded-full py-2.5 text-[14.5px]">Save Changes</button>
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
          <button type="submit" className="ios-btn-primary inline-flex w-full items-center justify-center gap-1.5 rounded-full py-2.5 text-[14.5px]"><Check className="h-4 w-4" /> Create user</button>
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
