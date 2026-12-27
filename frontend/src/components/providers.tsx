"use client";

import React, { createContext, useCallback, useContext, useEffect, useRef, useState } from "react";
import { AnimatePresence, motion } from "motion/react";
import { AlertCircle, CheckCircle2, Info, X } from "lucide-react";
import { ApiError, apiFetch, setForbiddenHandler, setSessionExpiredHandler } from "@/lib/api";
import {
  clearStoredQuizIds,
  getMeWithMeta,
  getSystemInfo,
  normalizePreferences,
  setActiveUserScope,
  stopImpersonation as stopImpersonationApi,
} from "@/lib/backend";
import type { ImpersonationInfo, SystemInfo, User } from "@/lib/types";

function readStorage(key: string): string | null {
  try {
    return typeof window !== "undefined" ? window.localStorage.getItem(key) : null;
  } catch {
    return null;
  }
}

function writeStorage(key: string, value: string): void {
  try {
    if (typeof window !== "undefined") window.localStorage.setItem(key, value);
  } catch {
    // ignore storage errors (e.g. private browsing / quota exceeded)
  }
}

// --- Theme Context ---
type ThemeMode = "light" | "dark" | "system";

interface ThemeCtx {
  theme: ThemeMode;
  resolvedTheme: "light" | "dark";
  setTheme: (mode: ThemeMode) => void;
}

const ThemeContext = createContext<ThemeCtx>({
  theme: "system",
  resolvedTheme: "light",
  setTheme: () => {},
});

export function useTheme() {
  return useContext(ThemeContext);
}

// --- Toast Context ---
type ToastKind = "success" | "error" | "info";
interface ToastItem {
  id: string;
  title: string;
  kind: ToastKind;
}

interface ToastCtx {
  toast: (title: string, kind?: ToastKind) => void;
}

const ToastContext = createContext<ToastCtx>({ toast: () => {} });

export function useToast() {
  return useContext(ToastContext);
}

// --- Auth Context ---
interface AuthCtx {
  user: User | null;
  impersonating: ImpersonationInfo | null;
  system: SystemInfo | null;
  loading: boolean;
  refreshUser: () => Promise<User | null>;
  setUser: React.Dispatch<React.SetStateAction<User | null>>;
  stopImpersonating: () => Promise<User | null>;
  logout: () => Promise<void>;
}

const AuthContext = createContext<AuthCtx>({
  user: null,
  impersonating: null,
  system: null,
  loading: true,
  refreshUser: async () => null,
  setUser: () => {},
  stopImpersonating: async () => null,
  logout: async () => {},
});

export function useAuth() {
  return useContext(AuthContext);
}

function userSnapshotsEqual(a: User | null, b: User): boolean {
  if (!a) return false;
  return (
    a.id === b.id &&
    a.email === b.email &&
    a.full_name === b.full_name &&
    a.avatar_url === b.avatar_url &&
    a.auth_provider === b.auth_provider &&
    a.role === b.role &&
    a.status === b.status &&
    a.has_password === b.has_password &&
    a.force_password_reset === b.force_password_reset &&
    a.email_verified === b.email_verified &&
    a.storage_quota_b === b.storage_quota_b &&
    JSON.stringify(a.preferences) === JSON.stringify(b.preferences)
  );
}

export function AppProviders({ children }: { children: React.ReactNode }) {
  const [theme, setThemeState] = useState<ThemeMode>("system");
  const [resolvedTheme, setResolvedTheme] = useState<"light" | "dark">("light");
  const [toasts, setToasts] = useState<ToastItem[]>([]);
  const [user, setUser] = useState<User | null>(null);
  const [impersonating, setImpersonating] = useState<ImpersonationInfo | null>(null);
  const [system, setSystem] = useState<SystemInfo | null>(null);
  const [loading, setLoading] = useState(true);

  const refreshReqIdRef = useRef(0);
  const lastForbiddenRefreshRef = useRef(0);
  const userRef = useRef<User | null>(null);
  userRef.current = user;

  const applyTheme = useCallback((mode: ThemeMode) => {
    const prefersDark =
      typeof window !== "undefined" &&
      window.matchMedia("(prefers-color-scheme: dark)").matches;
    const finalDark = mode === "dark" || (mode === "system" && prefersDark);
    document.documentElement.classList.toggle("dark", finalDark);
    setResolvedTheme(finalDark ? "dark" : "light");
  }, []);

  useEffect(() => {
    const saved = (readStorage("pdfchat_theme") as ThemeMode | null) || "system";
    setThemeState(saved);
    applyTheme(saved);

    const mq = window.matchMedia("(prefers-color-scheme: dark)");
    const listener = () => {
      const current = (readStorage("pdfchat_theme") as ThemeMode | null) || "system";
      if (current === "system") applyTheme("system");
    };
    mq.addEventListener("change", listener);
    return () => mq.removeEventListener("change", listener);
  }, [applyTheme]);

  const setTheme = useCallback(
    (mode: ThemeMode) => {
      setThemeState(mode);
      writeStorage("pdfchat_theme", mode);
      applyTheme(mode);
    },
    [applyTheme],
  );

  const toast = useCallback((title: string, kind: ToastKind = "info") => {
    const id = `${Date.now()}-${Math.random()}`;
    setToasts((prev) => [...prev.slice(-3), { id, title, kind }]);
    window.setTimeout(() => {
      setToasts((prev) => prev.filter((t) => t.id !== id));
    }, 3400);
  }, []);

  const refreshUser = useCallback(async () => {
    const reqId = ++refreshReqIdRef.current;
    try {
      const [meRes, systemInfo] = await Promise.all([
        getMeWithMeta(),
        getSystemInfo().catch(() => null),
      ]);
      if (reqId !== refreshReqIdRef.current) return null;
      const normalized = {
        ...meRes.user,
        preferences: normalizePreferences(meRes.user.preferences as unknown as Record<string, unknown>),
      };
      setActiveUserScope(normalized.id, normalized.role ?? "user");
      setImpersonating(meRes.impersonating);
      setUser((prev) => (userSnapshotsEqual(prev, normalized) ? prev : normalized));
      if (systemInfo) setSystem(systemInfo);
      if (normalized.preferences?.theme) {
        const pref = normalized.preferences.theme;
        setThemeState(pref);
        writeStorage("pdfchat_theme", pref);
        applyTheme(pref);
      }
      return normalized;
    } catch (err) {
      if (reqId !== refreshReqIdRef.current) return null;
      if (err instanceof ApiError && (err.status === 401 || err.status === 403)) {
        setActiveUserScope(null, null);
        setImpersonating(null);
        setUser(null);
      }
      return null;
    } finally {
      if (reqId === refreshReqIdRef.current) {
        setLoading(false);
      }
    }
  }, [applyTheme]);

  useEffect(() => {
    setSessionExpiredHandler(() => {
      refreshReqIdRef.current += 1;
      setActiveUserScope(null, null);
      setImpersonating(null);
      setUser(null);
      setLoading(false);
    });
    setForbiddenHandler(() => {
      const now = Date.now();
      if (now - lastForbiddenRefreshRef.current < 5000) return;
      lastForbiddenRefreshRef.current = now;
      void refreshUser();
    });
    void refreshUser();
    return () => {
      setSessionExpiredHandler(null);
      setForbiddenHandler(null);
    };
  }, [refreshUser]);

  const stopImpersonating = useCallback(async () => {
    await stopImpersonationApi();
    return refreshUser();
  }, [refreshUser]);

  const logout = useCallback(async () => {
    refreshReqIdRef.current += 1;
    const prevUserId = userRef.current?.id ?? null;
    try {
      await apiFetch("/api/v1/auth/logout", { method: "POST" });
    } catch {
      // ignore
    }
    try {
      const { firebaseSignOut } = await import("@/lib/firebase");
      await firebaseSignOut();
    } catch {
      // ignore
    }
    clearStoredQuizIds(prevUserId);
    setActiveUserScope(null, null);
    setImpersonating(null);
    setUser(null);
  }, []);

  return (
    <ThemeContext.Provider value={{ theme, resolvedTheme, setTheme }}>
      <ToastContext.Provider value={{ toast }}>
        <AuthContext.Provider
          value={{ user, impersonating, system, loading, refreshUser, setUser, stopImpersonating, logout }}
        >
          {children}
          {/* Floating iOS-style toast stack */}
          <div className="pointer-events-none fixed top-4 left-1/2 z-[100] flex -translate-x-1/2 flex-col items-center gap-2 px-4 w-full max-w-sm">
            <AnimatePresence>
              {toasts.map((item) => (
                <motion.div
                  key={item.id}
                  initial={{ opacity: 0, y: -18, scale: 0.94 }}
                  animate={{ opacity: 1, y: 0, scale: 1 }}
                  exit={{ opacity: 0, y: -12, scale: 0.94 }}
                  transition={{ type: "spring", stiffness: 420, damping: 32 }}
                  className="pointer-events-auto ios-glass-strong flex w-full items-center gap-2.5 rounded-2xl px-4 py-3 text-[13.5px] font-medium"
                >
                  {item.kind === "success" && (
                    <CheckCircle2 className="h-4.5 w-4.5 shrink-0 text-[var(--success)]" />
                  )}
                  {item.kind === "error" && (
                    <AlertCircle className="h-4.5 w-4.5 shrink-0 text-[var(--danger)]" />
                  )}
                  {item.kind === "info" && (
                    <Info className="h-4.5 w-4.5 shrink-0 text-[var(--accent)]" />
                  )}
                  <span className="flex-1 leading-snug">{item.title}</span>
                  <button
                    onClick={() => setToasts((p) => p.filter((t) => t.id !== item.id))}
                    className="rounded-full p-1 text-[var(--text-tertiary)] hover:bg-[var(--bg-secondary)]"
                    aria-label="Dismiss"
                  >
                    <X className="h-3.5 w-3.5" />
                  </button>
                </motion.div>
              ))}
            </AnimatePresence>
          </div>
        </AuthContext.Provider>
      </ToastContext.Provider>
    </ThemeContext.Provider>
  );
}
