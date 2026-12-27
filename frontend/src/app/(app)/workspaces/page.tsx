"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import { Check, Copy, FileText, FolderKanban, Plus, Trash2, UserPlus, X } from "lucide-react";
import { useAuth, useToast } from "@/components/providers";
import { EmptyState } from "@/components/ui/primitives";
import {
  acceptWorkspaceInvite,
  acceptWorkspaceInviteById,
  addWorkspaceMember,
  attachWorkspaceDocument,
  createWorkspace,
  createWorkspaceInvite,
  detachWorkspaceDocument,
  getWorkspace,
  listDocuments,
  listWorkspaceInvites,
  listWorkspaces,
  removeWorkspace,
  removeWorkspaceMember,
  revokeWorkspaceInvite,
} from "@/lib/backend";
import type { PdfDocument } from "@/lib/types";
import { cn, formatRelativeTime } from "@/lib/utils";

function extractInviteToken(raw: string): string {
  const trimmed = raw.trim();
  if (!trimmed) return "";
  try {
    const parsed = new URL(trimmed);
    const param = parsed.searchParams.get("invite");
    if (param) return param.trim();
  } catch {
    // not a full URL; treat as raw token or query fragment
  }
  const match = trimmed.match(/[?&]invite=([^&#]+)/);
  return match ? decodeURIComponent(match[1]).trim() : trimmed;
}

export default function WorkspacesPage() {
  const { user } = useAuth();
  const { toast } = useToast();
  const [items, setItems] = useState<Array<Record<string, unknown>>>([]);
  const [pendingInvites, setPendingInvites] = useState<Array<Record<string, unknown>>>([]);
  const [selectedId, setSelectedId] = useState("");
  const [detail, setDetail] = useState<Record<string, unknown> | null>(null);
  const [name, setName] = useState("");
  const [inviteEmail, setInviteEmail] = useState("");
  const [inviteRole, setInviteRole] = useState<"viewer" | "editor">("viewer");
  const [inviteToken, setInviteToken] = useState("");
  const [copiedLink, setCopiedLink] = useState<"signup" | "login" | null>(null);
  const [manualInviteInput, setManualInviteInput] = useState("");
  const [joiningManual, setJoiningManual] = useState(false);
  const [acceptingInviteId, setAcceptingInviteId] = useState<string | null>(null);
  const [memberEmail, setMemberEmail] = useState("");
  const [memberRole, setMemberRole] = useState<"viewer" | "editor">("viewer");
  const [docs, setDocs] = useState<PdfDocument[]>([]);
  const [attachDocId, setAttachDocId] = useState("");
  const [creatingWs, setCreatingWs] = useState(false);
  const [inviting, setInviting] = useState(false);
  const [addingMember, setAddingMember] = useState(false);
  const [attaching, setAttaching] = useState(false);
  const [busyActionId, setBusyActionId] = useState<string | null>(null);
  const detailReqIdRef = useRef(0);
  const canDirectAddMembers = user?.role === "admin" || user?.role === "super_admin";

  const load = useCallback(async () => {
    try {
      const [wsRes, invRes] = await Promise.all([
        listWorkspaces(),
        listWorkspaceInvites(),
      ]);
      const nextItems = wsRes.items || [];
      setItems(nextItems);
      setPendingInvites(invRes.items || []);
      setSelectedId((prev) => {
        if (prev && nextItems.some((item) => String(item.id) === prev)) return prev;
        return nextItems[0] ? String(nextItems[0].id) : "";
      });
    } catch (err) {
      toast((err as Error).message, "error");
    }
  }, [toast]);

  const loadDetail = useCallback(
    async (id: string) => {
      const reqId = ++detailReqIdRef.current;
      if (!id) {
        setDetail(null);
        return;
      }
      try {
        const res = await getWorkspace(id);
        if (reqId !== detailReqIdRef.current) return;
        setDetail(res);
      } catch (err) {
        if (reqId !== detailReqIdRef.current) return;
        toast((err as Error).message, "error");
      }
    },
    [toast],
  );

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    setInviteToken("");
    setCopiedLink(null);
    setInviteEmail("");
    setMemberEmail("");
    setDetail(null);
    if (selectedId) {
      void loadDetail(selectedId);
    }
  }, [selectedId, loadDetail]);

  useEffect(() => {
    let cancelled = false;
    listDocuments()
      .then((res) => {
        if (cancelled) return;
        setDocs(res.documents);
        if (res.documents[0]) setAttachDocId(res.documents[0].id);
      })
      .catch((err) => {
        if (!cancelled) toast((err as Error).message || "Failed to load documents", "error");
      });
    return () => {
      cancelled = true;
    };
  }, [toast]);

  const create = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!name.trim() || creatingWs) return;
    setCreatingWs(true);
    try {
      const res = await createWorkspace(name.trim());
      setName("");
      await load();
      setSelectedId(String(res.workspace.id));
      toast("Workspace created", "success");
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      setCreatingWs(false);
    }
  };

  const invite = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedId || !inviteEmail.trim() || inviting) return;
    setInviting(true);
    try {
      const res = await createWorkspaceInvite(selectedId, inviteEmail.trim(), inviteRole);
      const token = String(res.token || "");
      setInviteToken(token);
      setCopiedLink(null);
      setInviteEmail("");
      await loadDetail(selectedId);
      toast("Invite created", "success");
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      setInviting(false);
    }
  };

  const remove = async () => {
    if (!selectedId || busyActionId || !window.confirm("Delete this workspace?")) return;
    setBusyActionId(selectedId);
    try {
      await removeWorkspace(selectedId);
      setSelectedId("");
      setDetail(null);
      await load();
      toast("Workspace deleted", "info");
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      setBusyActionId(null);
    }
  };

  const handleAcceptPending = async (inviteId: string) => {
    if (acceptingInviteId) return;
    setAcceptingInviteId(inviteId);
    try {
      const res = await acceptWorkspaceInviteById(inviteId);
      await load();
      if (res.workspace?.id) setSelectedId(String(res.workspace.id));
      toast("Workspace invite accepted", "success");
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      setAcceptingInviteId(null);
    }
  };

  const handleJoinWithToken = async (e: React.FormEvent) => {
    e.preventDefault();
    const token = extractInviteToken(manualInviteInput);
    if (!token || joiningManual) return;
    setJoiningManual(true);
    try {
      await acceptWorkspaceInvite(token);
      setManualInviteInput("");
      await load();
      toast("Joined workspace", "success");
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      setJoiningManual(false);
    }
  };

  const copyInviteUrl = async (kind: "signup" | "login", url: string) => {
    try {
      await navigator.clipboard.writeText(url);
      setCopiedLink(kind);
      toast(kind === "signup" ? "Copied sign-up invite link" : "Copied sign-in invite link", "success");
      window.setTimeout(() => setCopiedLink((curr) => (curr === kind ? null : curr)), 1800);
    } catch {
      toast("Clipboard access unavailable", "error");
    }
  };

  const wsInfo = (detail?.workspace as Record<string, unknown> | undefined) || undefined;
  const wsRole = String(wsInfo?.role || "");
  const isOwner = wsRole === "owner";
  const canEditDocs = wsRole === "owner" || wsRole === "editor";
  const outgoingInvites = (detail?.invites as Array<Record<string, unknown>> | undefined) || [];
  const attachedDocs = (detail?.documents as Array<Record<string, unknown>> | undefined) || [];
  const members = (detail?.members as Array<Record<string, unknown>> | undefined) || [];
  const origin = typeof window !== "undefined" ? window.location.origin : "";
  const signupInviteUrl = inviteToken ? `${origin}/signup?invite=${encodeURIComponent(inviteToken)}` : "";
  const loginInviteUrl = inviteToken ? `${origin}/login?invite=${encodeURIComponent(inviteToken)}` : "";

  return (
    <div className="mx-auto w-full max-w-5xl px-4 py-6 sm:px-7 lg:px-8 space-y-5">
      <div>
        <h1 className="apple-title text-[34px] sm:text-[44px]">Team Workspaces</h1>
        <p className="mt-0.5 text-[14px] text-[var(--text-secondary)]">Share documents and invite collaborators.</p>
      </div>

      {/* Pending incoming invites + manual token join */}
      <div className="ios-card overflow-hidden divide-y divide-[var(--separator)]">
        <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-3">
          <div>
            <p className="text-[11px] font-bold uppercase tracking-wider text-[var(--text-tertiary)]">
              Pending Incoming Invites
            </p>
            <p className="text-[12px] text-[var(--text-secondary)]">
              Invites sent to your email address ({user?.email || "your account"}).
            </p>
          </div>
          <form onSubmit={handleJoinWithToken} className="flex flex-wrap items-center gap-2">
            <input
              value={manualInviteInput}
              onChange={(e) => setManualInviteInput(e.target.value)}
              placeholder="Paste invite link or token"
              className="ios-input min-w-[200px] px-3 py-1.5 text-[12.5px]"
            />
            <button
              type="submit"
              disabled={joiningManual || !manualInviteInput.trim()}
              className="ios-btn-secondary rounded-full px-3.5 py-1.5 text-[12px] font-semibold disabled:opacity-50"
            >
              {joiningManual ? "Joining…" : "Join with token"}
            </button>
          </form>
        </div>

        {pendingInvites.length === 0 ? (
          <p className="px-4 py-3 text-[12.5px] text-[var(--text-tertiary)]">
            No pending workspace invites right now.
          </p>
        ) : (
          pendingInvites.map((inv) => {
            const invId = String(inv.id);
            const busy = acceptingInviteId === invId;
            return (
              <div key={invId} className="flex flex-wrap items-center justify-between gap-3 px-4 py-3 text-[13px]">
                <div className="min-w-0">
                  <p className="truncate font-semibold">{String(inv.workspace_name || "Workspace")}</p>
                  <p className="text-[11.5px] text-[var(--text-tertiary)]">
                    Role: <span className="capitalize">{String(inv.role || "viewer")}</span>
                    {inv.expires_at ? ` · expires ${formatRelativeTime(String(inv.expires_at))}` : ""}
                  </p>
                </div>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void handleAcceptPending(invId)}
                  className="ios-btn-primary rounded-full px-3.5 py-1.5 text-[12px] font-semibold disabled:opacity-50"
                >
                  {busy ? "Accepting…" : "Accept"}
                </button>
              </div>
            );
          })
        )}
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-12 gap-5">
        <aside className="lg:col-span-4 space-y-3">
          <form onSubmit={create} className="ios-card flex gap-2 p-3">
            <input
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="New workspace name"
              className="ios-input flex-1 min-w-0 px-3 py-2 text-[13px]"
            />
            <button type="submit" className="ios-btn-primary rounded-full px-3 py-2" aria-label="Create workspace">
              <Plus className="h-3.5 w-3.5" />
            </button>
          </form>
          <div className="ios-card overflow-hidden divide-y divide-[var(--separator)]">
            {items.map((ws) => (
              <button
                key={String(ws.id)}
                onClick={() => setSelectedId(String(ws.id))}
                className={cn(
                  "flex w-full items-center gap-2.5 px-3.5 py-3 text-left",
                  selectedId === String(ws.id) && "bg-[var(--accent-soft)]",
                )}
              >
                <FolderKanban className="h-4 w-4 shrink-0 text-[var(--accent)]" />
                <div className="min-w-0 flex-1">
                  <p className="truncate text-[13.5px] font-semibold">{String(ws.name || "")}</p>
                  <p className="text-[11.5px] text-[var(--text-tertiary)]">
                    {String(ws.member_count ?? 0)} members · {String(ws.document_count ?? 0)} docs
                  </p>
                </div>
              </button>
            ))}
            {items.length === 0 ? (
              <p className="px-4 py-6 text-center text-[12.5px] text-[var(--text-tertiary)]">No workspaces yet.</p>
            ) : null}
          </div>
        </aside>

        <section className="lg:col-span-8 space-y-4">
          {!detail ? (
            <EmptyState
              icon={<FolderKanban className="h-6 w-6" />}
              title="Select or create a workspace"
              description="Workspaces let you invite viewers and editors."
            />
          ) : (
            <>
              <div className="ios-card flex items-center justify-between gap-3 p-4">
                <div>
                  <h2 className="text-[18px] font-bold">{String(wsInfo?.name || "Workspace")}</h2>
                  <p className="text-[12px] text-[var(--text-tertiary)] capitalize">Role: {wsRole}</p>
                </div>
                {isOwner ? (
                  <button
                    onClick={() => void remove()}
                    className="rounded-full bg-[var(--danger-soft)] px-3 py-1.5 text-[12px] font-semibold text-[var(--danger)]"
                  >
                    <Trash2 className="inline h-3.5 w-3.5" /> Delete
                  </button>
                ) : null}
              </div>

              {isOwner ? (
                <>
                  <form onSubmit={invite} className="ios-card flex flex-wrap items-center gap-2 p-4">
                    <input
                      type="email"
                      required
                      value={inviteEmail}
                      onChange={(e) => setInviteEmail(e.target.value)}
                      placeholder="Invite email"
                      className="ios-input flex-1 min-w-[180px] px-3 py-2 text-[13px]"
                    />
                    <select
                      value={inviteRole}
                      onChange={(e) => setInviteRole(e.target.value as "viewer" | "editor")}
                      className="rounded-full bg-[var(--bg-secondary)] px-3 py-2 text-[12.5px] font-semibold"
                    >
                      <option value="viewer">Viewer</option>
                      <option value="editor">Editor</option>
                    </select>
                    <button
                      type="submit"
                      className="ios-btn-secondary inline-flex items-center gap-1.5 rounded-full px-4 py-2 text-[12.5px] font-semibold"
                    >
                      <UserPlus className="h-3.5 w-3.5" /> Invite
                    </button>

                    {inviteToken ? (
                      <div className="w-full space-y-2 rounded-2xl bg-[var(--accent-soft)] p-3 text-[12px]">
                        <div className="flex items-center justify-between gap-2">
                          <div className="min-w-0 flex-1">
                            <p className="font-semibold text-[var(--accent)]">New user sign-up link</p>
                            <p className="truncate text-[var(--text-secondary)]">{signupInviteUrl}</p>
                          </div>
                          <button
                            type="button"
                            onClick={() => void copyInviteUrl("signup", signupInviteUrl)}
                            className="inline-flex shrink-0 items-center gap-1 rounded-full bg-[var(--bg-surface)] px-2.5 py-1 text-[11.5px] font-semibold border border-[var(--separator)]"
                          >
                            {copiedLink === "signup" ? <Check className="h-3 w-3 text-[var(--success)]" /> : <Copy className="h-3 w-3" />}
                            Copy
                          </button>
                        </div>
                        <div className="flex items-center justify-between gap-2 border-t border-[var(--accent)]/15 pt-2">
                          <div className="min-w-0 flex-1">
                            <p className="font-semibold text-[var(--accent)]">Existing user sign-in link</p>
                            <p className="truncate text-[var(--text-secondary)]">{loginInviteUrl}</p>
                          </div>
                          <button
                            type="button"
                            onClick={() => void copyInviteUrl("login", loginInviteUrl)}
                            className="inline-flex shrink-0 items-center gap-1 rounded-full bg-[var(--bg-surface)] px-2.5 py-1 text-[11.5px] font-semibold border border-[var(--separator)]"
                          >
                            {copiedLink === "login" ? <Check className="h-3 w-3 text-[var(--success)]" /> : <Copy className="h-3 w-3" />}
                            Copy
                          </button>
                        </div>
                      </div>
                    ) : null}
                  </form>

                  <div className="ios-card overflow-hidden divide-y divide-[var(--separator)]">
                    <p className="px-4 py-2.5 text-[11px] font-bold uppercase tracking-wider text-[var(--text-tertiary)]">
                      Pending Outgoing Invites
                    </p>
                    {outgoingInvites.length === 0 ? (
                      <p className="px-4 py-3 text-[12.5px] text-[var(--text-tertiary)]">No pending invites sent.</p>
                    ) : (
                      outgoingInvites.map((inv) => {
                        const invId = String(inv.id);
                        return (
                          <div key={invId} className="flex items-center justify-between gap-3 px-4 py-3 text-[13px]">
                            <div className="min-w-0">
                              <p className="truncate font-semibold">{String(inv.email || "")}</p>
                              <p className="text-[11.5px] text-[var(--text-tertiary)]">
                                <span className="capitalize">{String(inv.role || "viewer")}</span>
                                {inv.expires_at ? ` · expires ${formatRelativeTime(String(inv.expires_at))}` : ""}
                              </p>
                            </div>
                            <button
                              type="button"
                              disabled={busyActionId === invId}
                              onClick={async () => {
                                if (!window.confirm(`Revoke invite for ${String(inv.email || "")}?`)) return;
                                setBusyActionId(invId);
                                try {
                                  await revokeWorkspaceInvite(selectedId, invId);
                                  await loadDetail(selectedId);
                                  toast("Invite revoked", "info");
                                } catch (err) {
                                  toast((err as Error).message, "error");
                                } finally {
                                  setBusyActionId(null);
                                }
                              }}
                              className="inline-flex items-center gap-1 rounded-full bg-[var(--danger-soft)] px-2.5 py-1 text-[11.5px] font-semibold text-[var(--danger)] disabled:opacity-50"
                            >
                              <X className="h-3 w-3" />
                              Revoke
                            </button>
                          </div>
                        );
                      })
                    )}
                  </div>

                  {canDirectAddMembers ? (
                    <form
                      onSubmit={async (e) => {
                        e.preventDefault();
                        if (!selectedId || !memberEmail.trim() || addingMember) return;
                        setAddingMember(true);
                        try {
                          await addWorkspaceMember(selectedId, memberEmail.trim(), memberRole);
                          setMemberEmail("");
                          await Promise.all([loadDetail(selectedId), load()]);
                          toast("Member added", "success");
                        } catch (err) {
                          toast((err as Error).message, "error");
                        } finally {
                          setAddingMember(false);
                        }
                      }}
                      className="ios-card flex flex-wrap items-center gap-2 p-4"
                    >
                      <input
                        type="email"
                        required
                        value={memberEmail}
                        onChange={(e) => setMemberEmail(e.target.value)}
                        placeholder="Add existing user by email (admin)"
                        className="ios-input flex-1 min-w-[180px] px-3 py-2 text-[13px]"
                      />
                      <select
                        value={memberRole}
                        onChange={(e) => setMemberRole(e.target.value as "viewer" | "editor")}
                        className="rounded-full bg-[var(--bg-secondary)] px-3 py-2 text-[12.5px] font-semibold"
                      >
                        <option value="viewer">Viewer</option>
                        <option value="editor">Editor</option>
                      </select>
                      <button type="submit" disabled={addingMember} className="ios-btn-primary rounded-full px-4 py-2 text-[12.5px] font-semibold disabled:opacity-50">
                        {addingMember ? "Adding…" : "Add member"}
                      </button>
                    </form>
                  ) : (
                    <p className="px-1 text-[12px] text-[var(--text-tertiary)]">
                      Use Invite above to add collaborators — recipients must accept their invite before joining.
                    </p>
                  )}
                </>
              ) : null}

              {canEditDocs ? (
                <div className="ios-card flex flex-wrap items-center gap-2 p-4">
                  <select
                    value={attachDocId}
                    onChange={(e) => setAttachDocId(e.target.value)}
                    disabled={docs.length === 0}
                    className="max-w-full flex-1 truncate rounded-full bg-[var(--bg-secondary)] px-3 py-2 text-[12.5px] font-semibold disabled:opacity-60"
                  >
                    {docs.length === 0 ? (
                      <option value="">No documents available</option>
                    ) : (
                      docs.map((doc) => (
                        <option key={doc.id} value={doc.id}>
                          {doc.title}
                        </option>
                      ))
                    )}
                  </select>
                  <button
                    disabled={!attachDocId || attaching}
                    onClick={async () => {
                      if (!selectedId || !attachDocId || attaching) return;
                      setAttaching(true);
                      try {
                        await attachWorkspaceDocument(selectedId, attachDocId);
                        await Promise.all([loadDetail(selectedId), load()]);
                        toast("Document attached", "success");
                      } catch (err) {
                        toast((err as Error).message, "error");
                      } finally {
                        setAttaching(false);
                      }
                    }}
                    className="ios-btn-secondary rounded-full px-4 py-2 text-[12.5px] font-semibold disabled:opacity-50"
                  >
                    {attaching ? "Attaching…" : "Attach document"}
                  </button>
                </div>
              ) : null}

              <div className="ios-card overflow-hidden divide-y divide-[var(--separator)]">
                <p className="px-4 py-2.5 text-[11px] font-bold uppercase tracking-wider text-[var(--text-tertiary)]">
                  Attached Documents
                </p>
                {attachedDocs.length === 0 ? (
                  <p className="px-4 py-3 text-[12.5px] text-[var(--text-tertiary)]">No documents attached yet.</p>
                ) : (
                  attachedDocs.map((doc) => {
                    const docId = String(doc.id);
                    const canDetach = isOwner || (canEditDocs && String(doc.owner_id || "") === user?.id);
                    return (
                      <div key={docId} className="flex items-center justify-between gap-3 px-4 py-3 text-[13px]">
                        <div className="flex min-w-0 items-center gap-2.5">
                          <FileText className="h-4 w-4 shrink-0 text-[var(--accent)]" />
                          <div className="min-w-0">
                            <p className="truncate font-semibold">{String(doc.title || "Document")}</p>
                            <p className="text-[11.5px] text-[var(--text-tertiary)]">
                              <span className="capitalize">{String(doc.status || "ready")}</span> ·{" "}
                              {String(doc.page_count ?? 0)} pages
                            </p>
                          </div>
                        </div>
                        {canDetach ? (
                          <button
                            type="button"
                            disabled={busyActionId === docId}
                            onClick={async () => {
                              if (!window.confirm(`Detach “${String(doc.title || "this document")}” from this workspace?`)) return;
                              setBusyActionId(docId);
                              try {
                                await detachWorkspaceDocument(selectedId, docId);
                                await Promise.all([loadDetail(selectedId), load()]);
                                toast("Document detached", "info");
                              } catch (err) {
                                toast((err as Error).message, "error");
                              } finally {
                                setBusyActionId(null);
                              }
                            }}
                            className="shrink-0 rounded-full bg-[var(--danger-soft)] px-2.5 py-1 text-[11.5px] font-semibold text-[var(--danger)] disabled:opacity-50"
                          >
                            Detach
                          </button>
                        ) : null}
                      </div>
                    );
                  })
                )}
              </div>

              <div className="ios-card overflow-hidden divide-y divide-[var(--separator)]">
                <p className="px-4 py-2.5 text-[11px] font-bold uppercase tracking-wider text-[var(--text-tertiary)]">
                  Members
                </p>
                {members.map((member) => {
                  const memberId = String(member.user_id);
                  const memberRoleLabel = String(member.role || "");
                  const canRemove = memberRoleLabel !== "owner" && (isOwner || memberId === user?.id);
                  return (
                    <div key={memberId} className="flex items-center justify-between px-4 py-3 text-[13px]">
                      <div>
                        <p className="font-semibold">{String(member.full_name || "")}</p>
                        <p className="text-[11.5px] text-[var(--text-tertiary)]">{String(member.email || "")}</p>
                      </div>
                      <div className="flex items-center gap-2">
                        <span className="rounded-full bg-[var(--bg-secondary)] px-2.5 py-0.5 text-[11px] font-semibold capitalize">
                          {memberRoleLabel}
                        </span>
                        {canRemove ? (
                          <button
                            disabled={busyActionId === memberId}
                            onClick={async () => {
                              const promptMsg =
                                memberId === user?.id
                                  ? "Leave this workspace?"
                                  : `Remove ${String(member.email || member.full_name || "this member")} from the workspace?`;
                              if (!window.confirm(promptMsg)) return;
                              setBusyActionId(memberId);
                              try {
                                await removeWorkspaceMember(selectedId, memberId);
                                if (memberId === user?.id) {
                                  setSelectedId("");
                                  setDetail(null);
                                  await load();
                                  toast("Left workspace", "info");
                                } else {
                                  await Promise.all([loadDetail(selectedId), load()]);
                                  toast("Member removed", "info");
                                }
                              } catch (err) {
                                toast((err as Error).message, "error");
                              } finally {
                                setBusyActionId(null);
                              }
                            }}
                            className="text-[11.5px] font-semibold text-[var(--danger)] disabled:opacity-50"
                          >
                            {memberId === user?.id ? "Leave" : "Remove"}
                          </button>
                        ) : null}
                      </div>
                    </div>
                  );
                })}
              </div>
            </>
          )}
        </section>
      </div>
    </div>
  );
}
