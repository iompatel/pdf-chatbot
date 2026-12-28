"use client";

import React, { Suspense, lazy, useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import {
  Activity,
  Bell,
  Bookmark,
  Clock,
  Code2,
  Files,
  Folder,
  GitCompareArrows,
  HelpCircle,
  Home,
  Layers,
  ListChecks,
  MessageSquarePlus,
  MessageSquareText,
  Plus,
  Search,
  Settings,
  Shield,
  Users,
  X,
} from "lucide-react";
import { useAuth, useTheme, useToast } from "@/components/providers";
import { ThemeToggle } from "@/components/ui/theme-toggle";
import { SidebarCreditsFooter } from "@/components/ui/SiteCredits";
import CommandButton from "@/components/kokonutui/command-button";
import { createConversation, listActivities, listCollections, listConversations, listDocuments } from "@/lib/backend";
import type { ActivityItem, Collection, ConversationSummary, PdfDocument } from "@/lib/types";
import { cn, formatRelativeTime, getInitials, safeHttpUrl } from "@/lib/utils";

const ProfileDropdown = lazy(() => import("@/components/kokonutui/profile-dropdown"));

const SHELL_VISIBILITY_STALE_MS = 60_000;
const ACTIVITY_OPEN_STALE_MS = 20_000;

function RouteTransition({
  routeKey,
  className,
  children,
}: {
  routeKey: string;
  className?: string;
  children: React.ReactNode;
}) {
  const firstMountRef = useRef(true);
  const [entered, setEntered] = useState(true);

  useEffect(() => {
    if (firstMountRef.current) {
      firstMountRef.current = false;
      return;
    }
    setEntered(false);
    const raf = window.requestAnimationFrame(() => setEntered(true));
    return () => window.cancelAnimationFrame(raf);
  }, [routeKey]);

  return (
    <div
      style={{
        transition: entered
          ? "opacity 180ms cubic-bezier(0.23, 1, 0.32, 1), transform 200ms cubic-bezier(0.23, 1, 0.32, 1)"
          : "none",
      }}
      className={cn(className, entered ? "translate-y-0 opacity-100" : "translate-y-1.5 opacity-0")}
    >
      {children}
    </div>
  );
}

function PopoverSurface({
  className,
  style,
  children,
  ...rest
}: React.ComponentProps<"div">) {
  const [entered, setEntered] = useState(false);

  useEffect(() => {
    const raf = window.requestAnimationFrame(() => setEntered(true));
    return () => window.cancelAnimationFrame(raf);
  }, []);

  return (
    <div
      {...rest}
      style={{
        transition: "opacity 160ms cubic-bezier(0.23, 1, 0.32, 1), transform 180ms cubic-bezier(0.23, 1, 0.32, 1)",
        ...style,
      }}
      className={cn(
        className,
        entered ? "translate-y-0 scale-100 opacity-100" : "translate-y-1.5 scale-[0.97] opacity-0",
      )}
    >
      {children}
    </div>
  );
}

const USER_NAV = [
  { href: "/dashboard", label: "Home", icon: Home },
  { href: "/library", label: "Library", icon: Files },
  { href: "/chat", label: "Chat", icon: MessageSquareText },
  { href: "/search", label: "Search", icon: Search },
  { href: "/compare", label: "Compare", icon: GitCompareArrows },
  { href: "/qa", label: "All Q&A", icon: HelpCircle },
  { href: "/quiz", label: "Quiz", icon: ListChecks },
  { href: "/flashcards", label: "Flashcards", icon: Layers },
  { href: "/study", label: "Study", icon: Activity },
  { href: "/history", label: "History", icon: Clock },
  { href: "/saved", label: "Saved", icon: Bookmark },
  { href: "/workspaces", label: "Workspaces", icon: Users },
  { href: "/developer", label: "Developer", icon: Code2 },
  { href: "/settings", label: "Settings", icon: Settings },
];

const MOBILE_TABS = [
  { href: "/dashboard", label: "Home", icon: Home },
  { href: "/library", label: "PDFs", icon: Files },
  { href: "/chat", label: "Chat", icon: MessageSquareText },
  { href: "/quiz", label: "Quiz", icon: ListChecks },
  { href: "/history", label: "History", icon: Clock },
];

export function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const { user, impersonating, stopImpersonating, logout } = useAuth();
  const { theme, setTheme } = useTheme();
  const { toast } = useToast();

  const [collections, setCollections] = useState<Collection[]>([]);
  const [activities, setActivities] = useState<ActivityItem[]>([]);
  const [showNotif, setShowNotif] = useState(false);
  const [cmdOpen, setCmdOpen] = useState(false);
  const [cmdQuery, setCmdQuery] = useState("");
  const [cmdDocs, setCmdDocs] = useState<PdfDocument[]>([]);
  const [cmdChats, setCmdChats] = useState<ConversationSummary[]>([]);
  const [stoppingImpersonation, setStoppingImpersonation] = useState(false);
  const [mobileAvatarBroken, setMobileAvatarBroken] = useState(false);
  const [isDesktop, setIsDesktop] = useState(false);
  const cmdPanelRef = useRef<HTMLDivElement>(null);
  const cmdPrevFocusRef = useRef<HTMLElement | null>(null);
  const lastShellFetchRef = useRef(0);
  const lastActivitiesFetchRef = useRef(0);
  const creatingChatRef = useRef(false);
  const mountedRef = useRef(true);

  const userId = user?.id ?? null;
  const safeMobileAvatar = safeHttpUrl(user?.avatar_url);
  useEffect(() => {
    setMobileAvatarBroken(false);
  }, [safeMobileAvatar]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (typeof window === "undefined") return;
    const mq = window.matchMedia("(min-width: 1024px)");
    const sync = () => setIsDesktop(mq.matches);
    sync();
    mq.addEventListener("change", sync);
    return () => mq.removeEventListener("change", sync);
  }, []);

  const unreadCount = useMemo(() => activities.filter((a) => !a.is_read).length, [activities]);

  const mapActivities = useCallback((items: Array<Record<string, unknown>>): ActivityItem[] => {
    return items.map((item) => ({
      id: String(item.id || ""),
      kind: String(item.kind || "activity"),
      title: String(item.title || ""),
      detail: (item.detail as string | null) ?? null,
      status: (item.status as ActivityItem["status"]) || "info",
      is_read: Boolean(item.is_read),
      created_at: String(item.created_at || new Date().toISOString()),
    }));
  }, []);

  const loadCollections = useCallback(async () => {
    try {
      const cols = await listCollections();
      if (mountedRef.current) setCollections(cols.collections);
    } catch {
      // ignore if unauthorized
    }
  }, []);

  const loadActivities = useCallback(async () => {
    try {
      const acts = await listActivities();
      if (mountedRef.current) {
        lastActivitiesFetchRef.current = Date.now();
        setActivities(mapActivities(acts.items || []));
      }
    } catch {
      // ignore if unauthorized
    }
  }, [mapActivities]);

  const loadShellData = useCallback(async () => {
    lastShellFetchRef.current = Date.now();
    try {
      const [cols, acts] = await Promise.all([
        listCollections(),
        listActivities().catch(() => ({ items: [] })),
      ]);
      if (!mountedRef.current) return;
      lastActivitiesFetchRef.current = Date.now();
      setCollections(cols.collections);
      setActivities(mapActivities(acts.items || []));
    } catch {
      // ignore if unauthorized
    }
  }, [mapActivities]);

  useEffect(() => {
    if (!userId) {
      setCollections([]);
      setActivities([]);
      lastShellFetchRef.current = 0;
      lastActivitiesFetchRef.current = 0;
      return;
    }
    void loadShellData();

    const onCollectionsChanged = () => {
      void loadCollections();
    };
    const onVisibilityChange = () => {
      if (document.visibilityState === "visible" && Date.now() - lastShellFetchRef.current > SHELL_VISIBILITY_STALE_MS) {
        void loadShellData();
      }
    };
    window.addEventListener("pdfchat:collections-changed", onCollectionsChanged);
    document.addEventListener("visibilitychange", onVisibilityChange);
    return () => {
      window.removeEventListener("pdfchat:collections-changed", onCollectionsChanged);
      document.removeEventListener("visibilitychange", onVisibilityChange);
    };
  }, [userId, loadShellData, loadCollections]);

  useEffect(() => {
    if (!showNotif || !userId) return;
    if (Date.now() - lastActivitiesFetchRef.current > ACTIVITY_OPEN_STALE_MS) {
      void loadActivities();
    }
  }, [showNotif, userId, loadActivities]);

  useEffect(() => {
    if (!cmdOpen) {
      if (cmdPrevFocusRef.current) {
        cmdPrevFocusRef.current.focus({ preventScroll: true });
        cmdPrevFocusRef.current = null;
      }
      return;
    }
    cmdPrevFocusRef.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setCmdOpen(false);
      } else if (e.key === "Tab" && cmdPanelRef.current) {
        const focusables = Array.from(
          cmdPanelRef.current.querySelectorAll<HTMLElement>(
            'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
          ),
        );
        if (!focusables.length) return;
        const first = focusables[0];
        const last = focusables[focusables.length - 1];
        if (e.shiftKey && document.activeElement === first) {
          e.preventDefault();
          last.focus();
        } else if (!e.shiftKey && document.activeElement === last) {
          e.preventDefault();
          first.focus();
        }
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [cmdOpen]);

  useEffect(() => {
    if (!showNotif) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setShowNotif(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [showNotif]);

  useEffect(() => {
    if (!cmdOpen) return;
    const controller = new AbortController();
    const timer = window.setTimeout(async () => {
      try {
        const [dRes, cRes] = await Promise.all([
          listDocuments({ search: cmdQuery }, controller.signal),
          listConversations({ search: cmdQuery }, controller.signal),
        ]);
        if (!controller.signal.aborted) {
          setCmdDocs(dRes.documents.slice(0, 4));
          setCmdChats(cRes.conversations.slice(0, 4));
        }
      } catch {
        // ignore abort / transient search error
      }
    }, 200);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [cmdOpen, cmdQuery]);

  const handleStopImpersonating = async () => {
    if (stoppingImpersonation) return;
    setStoppingImpersonation(true);
    try {
      await stopImpersonating();
      toast("Stopped impersonating", "info");
      router.replace("/dashboard");
    } catch (err) {
      toast((err as Error).message || "Could not stop impersonating", "error");
    } finally {
      setStoppingImpersonation(false);
    }
  };

  const handleLogout = useCallback(async () => {
    await logout();
    toast("Signed out", "info");
    router.replace("/login");
  }, [logout, toast, router]);

  const handleQuickNewChat = async () => {
    if (creatingChatRef.current) return;
    creatingChatRef.current = true;
    try {
      const res = await createConversation({ scope_mode: "all", document_ids: [] });
      setCmdOpen(false);
      router.push(`/chat/${res.conversation.id}`);
    } catch (err) {
      toast((err as Error).message || "Could not create chat", "error");
    } finally {
      creatingChatRef.current = false;
    }
  };

  const handleQuickDocChat = async (doc: PdfDocument) => {
    if (creatingChatRef.current) return;
    creatingChatRef.current = true;
    setCmdOpen(false);
    try {
      const res = await createConversation({
        scope_mode: "selected",
        document_ids: [doc.id],
        title: doc.title,
      });
      router.push(`/chat/${res.conversation.id}`);
    } catch (err) {
      toast((err as Error).message || "Could not create chat", "error");
    } finally {
      creatingChatRef.current = false;
    }
  };

  const dropdownAccounts = useMemo(() => {
    if (!user) return [];
    return [
      {
        id: user.id,
        name: user.full_name,
        email: user.email,
        initials: getInitials(user.full_name),
        avatarUrl: safeHttpUrl(user.avatar_url),
        plan:
          user.role === "super_admin"
            ? "Super Admin"
            : user.role === "admin"
              ? "Admin"
              : user.role === "moderator"
                ? "Moderator"
                : "Member",
      },
    ];
  }, [user]);

  const dropdownItems = useMemo(
    () => [
      { label: "Dashboard", icon: <Home className="size-4" />, onSelect: () => router.push("/dashboard") },
      { label: "Profile & Settings", icon: <Settings className="size-4" />, onSelect: () => router.push("/settings") },
      { label: "Library", icon: <Files className="size-4" />, onSelect: () => router.push("/library") },
    ],
    [router],
  );

  const isChatRoom = /^\/chat\/[^/]+/.test(pathname);

  return (
    <div className="flex h-screen w-full overflow-hidden bg-[var(--bg-canvas)] text-[var(--text-primary)]">
      {/* Sidebar */}
      <aside className="hidden w-[256px] shrink-0 flex-col border-r border-[var(--separator)] bg-[var(--bg-surface)] px-3 py-4 lg:flex">
        <div className="mb-4 flex items-center justify-between border-b border-[var(--separator)] px-2 pb-4">
          <Link href="/dashboard" className="flex items-center gap-2.5">
            <span className="truncate text-[15px] font-semibold tracking-[-0.02em]">PDF Chatbot</span>
          </Link>
        </div>

        <CommandButton
          shortcut="mod+k"
          global
          onClick={() => setCmdOpen(true)}
          className="h-10 w-full justify-between rounded-2xl border-[var(--separator)] bg-[var(--bg-secondary)]/60 px-3 text-[12.5px] font-medium text-[var(--text-secondary)] shadow-none hover:border-[var(--separator)] hover:bg-[var(--bg-surface)]"
        >
          <span className="flex items-center gap-2">
            <Search className="h-3.5 w-3.5" />
            Search workspace
          </span>
        </CommandButton>

        <nav className="mt-5 flex-1 overflow-y-auto space-y-0.5 pr-0.5">
              {USER_NAV.map((item) => {
                const Icon = item.icon;
                const active =
                  item.href === "/dashboard"
                    ? pathname === "/dashboard"
                    : pathname.startsWith(item.href);
                return (
                  <Link
                    key={item.href}
                    href={item.href}
                    className={cn(
                      "flex items-center gap-2.5 rounded-[14px] px-3 py-2.5 text-[13.5px] font-medium transition-all duration-200",
                      active
                        ? "bg-[var(--bg-secondary)] text-[var(--text-primary)] font-semibold [&_svg]:text-[var(--accent)]"
                        : "border border-transparent text-[var(--text-secondary)] hover:bg-[var(--bg-secondary)]/65 hover:text-[var(--text-primary)] [&_svg]:text-[var(--text-tertiary)]",
                    )}
                  >
                    <Icon className="h-[16px] w-[16px] stroke-[2.1]" />
                    {item.label}
                  </Link>
                );
              })}

              {collections.length > 0 && (
                <div className="pt-5">
                  <div className="flex items-center justify-between px-3 pb-1">
                    <p className="apple-eyebrow text-[9.5px]">
                      Collections
                    </p>
                    <Link href="/library?newCollection=1" className="text-[var(--text-tertiary)] hover:text-[var(--accent)]" title="New collection">
                      <Plus className="h-3.5 w-3.5" />
                    </Link>
                  </div>
                  {collections.map((c) => (
                    <Link
                      key={c.id}
                      href={`/library?collection=${c.id}`}
                      className="flex items-center gap-2.5 rounded-[12px] px-3 py-2 text-[13px] text-[var(--text-secondary)] transition hover:bg-[var(--bg-secondary)]/65 hover:text-[var(--text-primary)]"
                    >
                      <Folder className="h-3.5 w-3.5 shrink-0 text-[var(--text-tertiary)]" />
                      <span className="flex-1 truncate">{c.name}</span>
                      <span className="tabular-nums text-[11px] text-[var(--text-tertiary)]">{c.doc_count}</span>
                    </Link>
                  ))}
                </div>
              )}
        </nav>

        <div className="mt-2 pt-3">
          <button
            onClick={() => setShowNotif((v) => !v)}
            className="flex w-full items-center gap-2.5 rounded-[12px] px-3 py-2 text-[12.5px] font-medium text-[var(--text-secondary)] transition hover:bg-[var(--bg-secondary)]/65 hover:text-[var(--text-primary)]"
            title="Activity"
            aria-label="Notifications"
          >
            <span className="relative flex h-4 w-4 items-center justify-center">
              <Bell className="h-4 w-4" />
              {unreadCount > 0 && (
                <span className="absolute -right-1 -top-1 h-2 w-2 rounded-full bg-[var(--danger)]" />
              )}
            </span>
            Activity
            {unreadCount > 0 && (
              <span className="ml-auto rounded-full bg-[var(--accent-soft)] px-2 py-0.5 text-[10.5px] font-semibold tabular-nums text-[var(--accent)]">
                {unreadCount}
              </span>
            )}
          </button>
          <SidebarCreditsFooter />
        </div>
      </aside>

      {/* Main Content Area */}
      <div className="relative flex flex-1 flex-col min-w-0 overflow-hidden">
        {impersonating && (
          <div
            role="status"
            className="z-30 flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-[var(--warning)]/35 bg-[var(--warning-soft)] px-4 py-2 text-[12.5px] font-medium text-[var(--text-primary)]"
          >
            <div className="flex items-center gap-2 min-w-0">
              <Shield className="h-4 w-4 shrink-0 text-[var(--warning)]" />
              <span className="truncate">
                Viewing as <strong>{user?.email || "user"}</strong>
                {impersonating.impersonator_email
                  ? ` (impersonated by ${impersonating.impersonator_email})`
                  : " (impersonation active)"}
              </span>
            </div>
            <button
              type="button"
              disabled={stoppingImpersonation}
              onClick={() => void handleStopImpersonating()}
              className="shrink-0 rounded-full border border-[var(--warning)]/50 bg-[var(--bg-surface)] px-3 py-1 text-[12px] font-semibold text-[var(--text-primary)] transition hover:bg-[var(--bg-secondary)] disabled:opacity-50"
            >
              {stoppingImpersonation ? "Stopping…" : "Stop impersonating"}
            </button>
          </div>
        )}
        {!isChatRoom && user && (
          <header className="hidden shrink-0 items-center justify-end gap-2 px-6 pt-4 lg:flex">
            <ThemeToggle />
            {isDesktop ? (
              <Suspense
                fallback={
                  <Link
                    href="/settings"
                    className="flex h-[50px] min-w-[168px] items-center gap-2.5 rounded-2xl border border-[var(--separator)] bg-[var(--bg-surface)]/65 p-2 backdrop-blur-xl"
                  >
                    <span className="grid size-8 shrink-0 place-items-center rounded-full bg-zinc-900 text-[11px] font-medium text-white dark:bg-zinc-100 dark:text-zinc-900">
                      {getInitials(user.full_name)}
                    </span>
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-sm font-medium leading-5">{user.full_name}</span>
                      <span className="block truncate text-xs text-[var(--text-tertiary)] leading-4">{user.email}</span>
                    </span>
                  </Link>
                }
              >
                <ProfileDropdown
                  accounts={dropdownAccounts}
                  defaultAccountId={user.id}
                  items={dropdownItems}
                  theme={theme}
                  onThemeChange={setTheme}
                  onSignOut={handleLogout}
                  holdDuration={600}
                  className="[&>button]:rounded-2xl [&>button]:border-[var(--separator)] [&>button]:bg-[var(--bg-surface)]/65 [&>button]:p-2 [&>button]:backdrop-blur-xl"
                />
              </Suspense>
            ) : null}
          </header>
        )}

        {!isChatRoom && (
          <header className="z-20 flex shrink-0 items-center justify-between gap-3 border-b border-[var(--separator)] bg-[var(--bg-surface)] px-4 py-2.5 lg:hidden">
            <Link href="/dashboard" className="flex items-center gap-2">
              <span className="text-[15px] font-semibold tracking-[-0.02em]">PDF Chatbot</span>
            </Link>
            <div className="flex items-center gap-1.5">
              <button
                onClick={() => setCmdOpen(true)}
                className="flex h-8.5 w-8.5 items-center justify-center rounded-full bg-[var(--bg-secondary)] text-[var(--text-secondary)]"
                aria-label="Search"
              >
                <Search className="h-4 w-4" />
              </button>
              <Link
                href="/settings"
                className="relative flex h-8.5 w-8.5 items-center justify-center overflow-hidden rounded-full bg-[var(--accent)] text-[11px] font-semibold text-white"
                aria-label="Settings"
              >
                {user ? getInitials(user.full_name) : "U"}
                {safeMobileAvatar && !mobileAvatarBroken && (
                  <img
                    src={safeMobileAvatar}
                    alt=""
                    referrerPolicy="no-referrer"
                    onError={() => setMobileAvatarBroken(true)}
                    className="absolute inset-0 h-full w-full object-cover"
                  />
                )}
              </Link>
            </div>
          </header>
        )}

        <main className={cn("flex-1 min-h-0", isChatRoom ? "overflow-hidden" : "overflow-y-auto pb-24 lg:pb-10")}>
          <RouteTransition routeKey={pathname} className={isChatRoom ? "h-full" : undefined}>
            {children}
          </RouteTransition>
        </main>

        {/* Mobile tab bar */}
        <nav className="safe-bottom fixed bottom-0 left-0 right-0 z-30 border-t border-[var(--separator)] bg-[var(--bg-surface)] lg:hidden">
          <div className="grid grid-cols-5 px-2 pt-1 pb-1">
            {MOBILE_TABS.map((item) => {
              const Icon = item.icon;
              const active =
                item.href === "/dashboard"
                  ? pathname === "/dashboard"
                  : pathname.startsWith(item.href);
              return (
                <Link
                  key={item.href}
                  href={item.href}
                  className={cn(
                    "flex flex-col items-center justify-center gap-0.5 rounded-xl py-1 text-[10.5px] font-medium transition-colors min-h-[44px]",
                    active ? "text-[var(--accent)]" : "text-[var(--text-tertiary)]",
                  )}
                >
                  <Icon className={cn("h-5 w-5", active ? "stroke-[2.4]" : "stroke-[1.9]")} />
                  <span>{item.label}</span>
                </Link>
              );
            })}
          </div>
        </nav>
      </div>

      {/* Activity Popover */}
      {showNotif && (
        <>
          <div className="fixed inset-0 z-40" onClick={() => setShowNotif(false)} />
          <PopoverSurface className="fixed bottom-16 left-3 right-3 z-50 w-auto max-w-[320px] sm:left-4 sm:right-auto sm:w-[320px] ios-glass-strong rounded-[22px] overflow-hidden">
            <div className="flex items-center justify-between border-b border-[var(--separator)] px-4 py-3">
              <span className="text-[14px] font-semibold">Activity</span>
            </div>
            <div className="max-h-72 overflow-y-auto divide-y divide-[var(--separator)]">
              {activities.length === 0 ? (
                <p className="px-4 py-6 text-center text-[13px] text-[var(--text-tertiary)]">No activity yet.</p>
              ) : (
                activities.map((a) => (
                  <div key={a.id} className="px-4 py-3 text-[13px]">
                    <div className="flex items-start justify-between gap-2">
                      <p className="font-medium leading-snug">{a.title}</p>
                      <span className="shrink-0 text-[11px] text-[var(--text-tertiary)]">
                        {formatRelativeTime(a.created_at)}
                      </span>
                    </div>
                    {a.detail && <p className="mt-0.5 text-[12px] text-[var(--text-secondary)]">{a.detail}</p>}
                  </div>
                ))
              )}
            </div>
          </PopoverSurface>
        </>
      )}

      {/* Command Palette (Cmd+K) */}
      {cmdOpen && (
        <div className="fixed inset-0 z-[70] flex items-start justify-center pt-[12vh] px-4">
          <div
            onClick={() => setCmdOpen(false)}
            className="absolute inset-0 bg-black/35 backdrop-blur-[4px]"
          />
          <PopoverSurface
            ref={cmdPanelRef}
            role="dialog"
            aria-modal="true"
            aria-label="Command palette"
            className="relative z-10 w-full max-w-xl ios-glass-strong rounded-[24px] overflow-hidden"
          >
            <div className="flex items-center gap-3 border-b border-[var(--separator)] px-4 py-3.5">
              <Search className="h-4.5 w-4.5 text-[var(--text-tertiary)]" />
              <input
                autoFocus
                value={cmdQuery}
                onChange={(e) => setCmdQuery(e.target.value)}
                placeholder="Jump to PDF, Q&A bank, quiz, chat, or admin..."
                className="flex-1 bg-transparent text-[15px] outline-none placeholder:text-[var(--text-tertiary)]"
              />
              <button
                onClick={() => setCmdOpen(false)}
                aria-label="Close search"
                className="rounded-full p-1 text-[var(--text-tertiary)] hover:bg-[var(--bg-secondary)]"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            <div className="max-h-[60vh] overflow-y-auto p-2 space-y-2">
              <div className="px-2 pt-1 space-y-0.5">
                <p className="px-2 pb-1 text-[10.5px] font-semibold uppercase tracking-wider text-[var(--text-tertiary)]">
                  Quick Actions
                </p>
                <button
                  onClick={handleQuickNewChat}
                  className="flex w-full items-center gap-2.5 rounded-xl px-2.5 py-2 text-[13.5px] font-medium hover:bg-[var(--accent-soft)] hover:text-[var(--accent)]"
                >
                  <MessageSquarePlus className="h-4 w-4" />
                  New Chat across all PDFs
                </button>
                <button
                  onClick={() => { setCmdOpen(false); router.push("/qa"); }}
                  className="flex w-full items-center gap-2.5 rounded-xl px-2.5 py-2 text-[13.5px] font-medium hover:bg-[var(--accent-soft)] hover:text-[var(--accent)]"
                >
                  <HelpCircle className="h-4 w-4" />
                  Extract All Q&amp;As from PDF
                </button>
                <button
                  onClick={() => { setCmdOpen(false); router.push("/quiz"); }}
                  className="flex w-full items-center gap-2.5 rounded-xl px-2.5 py-2 text-[13.5px] font-medium hover:bg-[var(--accent-soft)] hover:text-[var(--accent)]"
                >
                  <MessageSquareText className="h-4 w-4" />
                  Create Quiz
                </button>
              </div>

              {cmdDocs.length > 0 && (
                <div className="px-2">
                  <p className="px-2 pb-1 text-[10.5px] font-semibold uppercase tracking-wider text-[var(--text-tertiary)]">PDFs</p>
                  {cmdDocs.map((d) => (
                    <button
                      key={d.id}
                      onClick={() => void handleQuickDocChat(d)}
                      className="flex w-full items-center justify-between gap-3 rounded-xl px-2.5 py-2 text-left text-[13.5px] hover:bg-[var(--bg-secondary)]"
                    >
                      <span className="truncate font-medium">{d.title}</span>
                      <span className="text-[11.5px] text-[var(--text-tertiary)]">{d.page_count}p</span>
                    </button>
                  ))}
                </div>
              )}

              {cmdChats.length > 0 && (
                <div className="px-2 pb-2">
                  <p className="px-2 pb-1 text-[10.5px] font-semibold uppercase tracking-wider text-[var(--text-tertiary)]">Chats</p>
                  {cmdChats.map((c) => (
                    <button
                      key={c.id}
                      onClick={() => { setCmdOpen(false); router.push(`/chat/${c.id}`); }}
                      className="flex w-full items-center justify-between gap-3 rounded-xl px-2.5 py-2 text-left text-[13.5px] hover:bg-[var(--bg-secondary)]"
                    >
                      <span className="truncate font-medium">{c.title}</span>
                      <span className="text-[11.5px] text-[var(--text-tertiary)]">{formatRelativeTime(c.last_msg_at)}</span>
                    </button>
                  ))}
                </div>
              )}
            </div>
          </PopoverSurface>
        </div>
      )}
    </div>
  );
}
