"use client";

import React, { createContext, useCallback, useContext, useEffect, useRef, useState } from "react";
import { AlertCircle, CheckCircle2, Info, X } from "lucide-react";
import {
  ApiError,
  clearAdminCache,
  getAdminCsrfToken,
  setForbiddenHandler,
  setSessionExpiredHandler,
} from "@/lib/admin-api";
import { adminLogout, getAdminMe, setActiveAdminRole } from "@/lib/admin-backend";
import type { User } from "@/lib/types";

type ThemeMode = "light" | "dark" | "system";
type ToastKind = "success" | "error" | "info";
interface ToastItem {
  id: string;
  title: string;
  kind: ToastKind;
}

const ThemeContext = createContext<{
  theme: ThemeMode;
  resolvedTheme: "light" | "dark";
  setTheme: (mode: ThemeMode) => void;
}>({ theme: "system", resolvedTheme: "light", setTheme: () => {} });

const ToastContext = createContext<{ toast: (title: string, kind?: ToastKind) => void }>({
  toast: () => {},
});

const AuthContext = createContext<{
  user: User | null;
  mfaEnabled: boolean;
  loading: boolean;
  refreshUser: () => Promise<User | null>;
  completeLogin: (user: User, mfaEnabled?: boolean) => void;
  setUser: React.Dispatch<React.SetStateAction<User | null>>;
  logout: () => Promise<void>;
}>({
  user: null,
  mfaEnabled: false,
  loading: true,
  refreshUser: async () => null,
  completeLogin: () => {},
  setUser: () => {},
  logout: async () => {},
});

export function useTheme() {
  return useContext(ThemeContext);
}

export function useToast() {
  return useContext(ToastContext);
}

export function useAuth() {
  return useContext(AuthContext);
}

export function AdminProviders({ children }: { children: React.ReactNode }) {
  const [theme, setThemeState] = useState<ThemeMode>("system");
  const [resolvedTheme, setResolvedTheme] = useState<"light" | "dark">("light");
  const [toasts, setToasts] = useState<ToastItem[]>([]);
  const [user, setUser] = useState<User | null>(null);
  const [mfaEnabled, setMfaEnabled] = useState(false);
  const [loading, setLoading] = useState(true);
  const reqIdRef = useRef(0);
  const lastForbiddenRef = useRef(0);

  const applyTheme = useCallback((mode: ThemeMode) => {
    const prefersDark =
      typeof window !== "undefined" && window.matchMedia("(prefers-color-scheme: dark)").matches;
    const isDark = mode === "dark" || (mode === "system" && prefersDark);
    document.documentElement.classList.toggle("dark", isDark);
    setResolvedTheme(isDark ? "dark" : "light");
  }, []);

  useEffect(() => {
    const saved =
      ((typeof window !== "undefined" ? localStorage.getItem("pdfchat_admin_theme") : null) as ThemeMode | null) ||
      "system";
    setThemeState(saved);
    applyTheme(saved);
  }, [applyTheme]);

  const setTheme = useCallback(
    (mode: ThemeMode) => {
      setThemeState(mode);
      try {
        localStorage.setItem("pdfchat_admin_theme", mode);
      } catch {
        // ignore
      }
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

  const completeLogin = useCallback((signedIn: User, mfa = true) => {
    reqIdRef.current += 1;
    clearAdminCache();
    setActiveAdminRole(signedIn.role ?? null);
    setUser(signedIn);
    setMfaEnabled(mfa);
    setLoading(false);
  }, []);

  const refreshUser = useCallback(async () => {
    const id = ++reqIdRef.current;
    // Skip the network round-trip entirely when no admin CSRF cookie exists (cold unauthenticated visit).
    if (!getAdminCsrfToken()) {
      clearAdminCache();
      setActiveAdminRole(null);
      setUser(null);
      setMfaEnabled(false);
      setLoading(false);
      return null;
    }
    try {
      const me = await getAdminMe();
      if (id !== reqIdRef.current) return null;
      setActiveAdminRole(me.user.role ?? null);
      setUser(me.user);
      setMfaEnabled(me.mfa_enabled);
      return me.user;
    } catch (err) {
      if (id !== reqIdRef.current) return null;
      if (err instanceof ApiError && (err.status === 401 || err.status === 403)) {
        clearAdminCache();
        setActiveAdminRole(null);
        setUser(null);
        setMfaEnabled(false);
      }
      return null;
    } finally {
      if (id === reqIdRef.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    setSessionExpiredHandler(() => {
      reqIdRef.current += 1;
      clearAdminCache();
      setActiveAdminRole(null);
      setUser(null);
      setMfaEnabled(false);
      setLoading(false);
    });
    setForbiddenHandler(() => {
      const now = Date.now();
      if (now - lastForbiddenRef.current < 5000) return;
      lastForbiddenRef.current = now;
      void refreshUser();
    });
    void refreshUser();
    return () => {
      setSessionExpiredHandler(null);
      setForbiddenHandler(null);
    };
  }, [refreshUser]);

  const logout = useCallback(async () => {
    reqIdRef.current += 1;
    try {
      await adminLogout();
    } catch {
      // ignore
    }
    clearAdminCache();
    setActiveAdminRole(null);
    setUser(null);
    setMfaEnabled(false);
  }, []);

  return (
    <ThemeContext.Provider value={{ theme, resolvedTheme, setTheme }}>
      <ToastContext.Provider value={{ toast }}>
        <AuthContext.Provider
          value={{ user, mfaEnabled, loading, refreshUser, completeLogin, setUser, logout }}
        >
          {children}
          {toasts.length > 0 && (
            <div className="pointer-events-none fixed bottom-5 right-5 z-[100] flex flex-col gap-2">
              {toasts.map((t) => (
                <div
                  key={t.id}
                  className="pointer-events-auto flex items-center gap-2.5 rounded-2xl border border-[var(--separator)] bg-[var(--bg-surface)]/95 px-4 py-2.5 text-[13px] font-medium shadow-lg backdrop-blur-xl transition-all duration-150"
                >
                  {t.kind === "success" ? (
                    <CheckCircle2 className="h-4 w-4 text-[var(--success)]" />
                  ) : t.kind === "error" ? (
                    <AlertCircle className="h-4 w-4 text-[var(--danger)]" />
                  ) : (
                    <Info className="h-4 w-4 text-[var(--accent)]" />
                  )}
                  <span>{t.title}</span>
                  <button
                    type="button"
                    aria-label="Dismiss"
                    onClick={() => setToasts((prev) => prev.filter((item) => item.id !== t.id))}
                    className="ml-1 text-[var(--text-tertiary)] hover:text-[var(--text-primary)]"
                  >
                    <X className="h-3.5 w-3.5" />
                  </button>
                </div>
              ))}
            </div>
          )}
        </AuthContext.Provider>
      </ToastContext.Provider>
    </ThemeContext.Provider>
  );
}
