"use client";

import React, { useEffect, useId, useRef, useState } from "react";
import { AnimatePresence, motion } from "motion/react";
import { X } from "lucide-react";
import { cn } from "@/lib/utils";

export function SegmentedControl<T extends string>({
  options,
  value,
  onChange,
  layoutId,
  className,
}: {
  options: { value: T; label: string; icon?: React.ReactNode }[];
  value: T;
  onChange: (v: T) => void;
  layoutId?: string;
  className?: string;
}) {
  const autoId = useId();
  const resolvedLayoutId = layoutId ?? `ios-segmented-${autoId}`;
  return (
    <div
      className={cn(
        "relative inline-flex items-center rounded-full bg-[var(--bg-secondary)] p-1 border border-[var(--separator)]",
        className,
      )}
      role="tablist"
    >
      {options.map((opt) => {
        const active = opt.value === value;
        return (
          <button
            key={opt.value}
            type="button"
            role="tab"
            aria-selected={active}
            onClick={() => onChange(opt.value)}
            className={cn(
              "relative z-10 inline-flex flex-1 items-center justify-center gap-1.5 rounded-full px-3.5 py-1.5 text-[13px] font-semibold transition-colors whitespace-nowrap",
              active ? "text-[var(--text-primary)]" : "text-[var(--text-secondary)] hover:text-[var(--text-primary)]",
            )}
          >
            {active && (
              <motion.span
                layoutId={resolvedLayoutId}
                transition={{ type: "spring", stiffness: 420, damping: 32 }}
                className="absolute inset-0 -z-10 rounded-full bg-[var(--bg-surface)] shadow-[0_1px_4px_rgba(0,0,0,0.10)] dark:shadow-[0_1px_6px_rgba(0,0,0,0.5)]"
              />
            )}
            {opt.icon}
            {opt.label}
          </button>
        );
      })}
    </div>
  );
}

export function StatusBadge({
  status,
  isScanned,
}: {
  status: string;
  isScanned?: boolean;
}) {
  if (status === "ready" && isScanned) {
    return (
      <span className="inline-flex items-center gap-1.5 rounded-full bg-[var(--warning-soft)] px-2.5 py-0.5 text-[11px] font-semibold text-[var(--warning)]">
        <span className="h-1.5 w-1.5 rounded-full bg-[var(--warning)]" />
        OCR Suggested
      </span>
    );
  }
  const styles: Record<string, { bg: string; fg: string; label: string }> = {
    ready: { bg: "bg-[var(--success-soft)]", fg: "text-[var(--success)]", label: "Ready" },
    queued: { bg: "bg-[var(--bg-secondary)]", fg: "text-[var(--text-secondary)]", label: "Queued" },
    parsing: { bg: "bg-[var(--accent-soft)]", fg: "text-[var(--accent)]", label: "Parsing" },
    ocr: { bg: "bg-[var(--warning-soft)]", fg: "text-[var(--warning)]", label: "OCR" },
    indexing: { bg: "bg-[var(--bg-secondary)]", fg: "text-[var(--text-secondary)]", label: "Indexing" },
    failed: { bg: "bg-[var(--danger-soft)]", fg: "text-[var(--danger)]", label: "Failed" },
  };
  const s = styles[status] || styles.queued;
  return (
    <span className={cn("inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-[11px] font-semibold", s.bg, s.fg)}>
      <span className={cn("h-1.5 w-1.5 rounded-full", status === "parsing" || status === "indexing" ? "animate-pulse" : "", "bg-current")} />
      {s.label}
    </span>
  );
}

export function ModalSheet({
  open,
  onClose,
  title,
  subtitle,
  children,
  maxWidth = "max-w-lg",
}: {
  open: boolean;
  onClose: () => void;
  title: string;
  subtitle?: string;
  children: React.ReactNode;
  maxWidth?: string;
}) {
  const titleId = useId();
  const dialogRef = useRef<HTMLDivElement>(null);
  const prevFocusRef = useRef<HTMLElement | null>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  useEffect(() => {
    if (!open) return;
    prevFocusRef.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const panel = dialogRef.current;
    const getFocusables = () =>
      panel
        ? Array.from(
            panel.querySelectorAll<HTMLElement>(
              'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
            ),
          )
        : [];
    const focusTimer = window.setTimeout(() => {
      if (panel && !panel.contains(document.activeElement)) {
        const first = getFocusables()[0];
        (first ?? panel).focus({ preventScroll: true });
      }
    }, 0);
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.stopPropagation();
        onCloseRef.current();
      } else if (e.key === "Tab" && panel) {
        const focusables = getFocusables();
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
    window.addEventListener("keydown", onKeyDown);
    return () => {
      window.clearTimeout(focusTimer);
      window.removeEventListener("keydown", onKeyDown);
      prevFocusRef.current?.focus({ preventScroll: true });
      prevFocusRef.current = null;
    };
  }, [open]);

  return (
    <AnimatePresence>
      {open && (
        <div className="fixed inset-0 z-50 flex items-end justify-center sm:items-center p-0 sm:p-4">
          <motion.div
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            transition={{ duration: 0.18 }}
            onClick={onClose}
            className="absolute inset-0 bg-black/35 backdrop-blur-[4px]"
          />
          <motion.div
            ref={dialogRef}
            role="dialog"
            aria-modal="true"
            aria-labelledby={titleId}
            tabIndex={-1}
            initial={{ opacity: 0, y: 40, scale: 0.96 }}
            animate={{ opacity: 1, y: 0, scale: 1 }}
            exit={{ opacity: 0, y: 28, scale: 0.96 }}
            transition={{ type: "spring", stiffness: 390, damping: 32 }}
            className={cn(
              "relative z-10 w-full rounded-t-[26px] sm:rounded-[26px] bg-[var(--bg-surface)] border border-[var(--separator)] shadow-[var(--shadow-float)] max-h-[90vh] flex flex-col overflow-hidden outline-none",
              maxWidth,
            )}
          >
            {/* Mobile grabber bar */}
            <div className="flex justify-center pt-2.5 sm:hidden">
              <div className="h-1 w-10 rounded-full bg-[var(--separator)]" />
            </div>
            <div className="flex items-start justify-between gap-4 border-b border-[var(--separator)] px-5 py-4">
              <div>
                <h2 id={titleId} className="text-[17px] font-semibold tracking-tight">{title}</h2>
                {subtitle && <p className="mt-0.5 text-[13px] text-[var(--text-secondary)]">{subtitle}</p>}
              </div>
              <button
                type="button"
                onClick={onClose}
                className="flex h-8 w-8 items-center justify-center rounded-full bg-[var(--bg-secondary)] text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
                aria-label="Close"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            <div className="overflow-y-auto px-5 py-4">{children}</div>
          </motion.div>
        </div>
      )}
    </AnimatePresence>
  );
}

export function PromptDialog({
  open,
  onClose,
  title,
  description,
  inputType = "text",
  placeholder,
  defaultValue = "",
  required = false,
  confirmLabel = "Confirm",
  readOnly = false,
  onSubmit,
}: {
  open: boolean;
  onClose: () => void;
  title: string;
  description?: string;
  inputType?: "text" | "password" | "email" | "url";
  placeholder?: string;
  defaultValue?: string;
  required?: boolean;
  confirmLabel?: string;
  readOnly?: boolean;
  onSubmit: (value: string) => void | Promise<void>;
}) {
  const [value, setValue] = useState(defaultValue);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (open) {
      setValue(defaultValue);
      setBusy(false);
    }
  }, [open, defaultValue]);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (readOnly) {
      onClose();
      return;
    }
    if (busy) return;
    if (required && !value.trim()) return;
    setBusy(true);
    try {
      await onSubmit(value);
    } finally {
      setBusy(false);
    }
  };

  return (
    <ModalSheet open={open} onClose={onClose} title={title} subtitle={description} maxWidth="max-w-md">
      <form onSubmit={submit} className="space-y-4">
        <input
          autoFocus
          type={inputType}
          readOnly={readOnly}
          value={value}
          onChange={(e) => setValue(e.target.value)}
          placeholder={placeholder}
          className="ios-input w-full px-3.5 py-2.5 text-[14.5px]"
        />
        <div className="flex justify-end gap-2">
          <button
            type="button"
            onClick={onClose}
            className="ios-btn-secondary rounded-full px-4 py-2 text-[13px]"
          >
            {readOnly ? "Close" : "Cancel"}
          </button>
          {!readOnly && (
            <button
              type="submit"
              disabled={busy || (required && !value.trim())}
              className="ios-btn-primary rounded-full px-4 py-2 text-[13px]"
            >
              {busy ? "Working…" : confirmLabel}
            </button>
          )}
        </div>
      </form>
    </ModalSheet>
  );
}

export function ToggleSwitch({
  checked,
  onChange,
  disabled,
  ariaLabel,
  "aria-label": ariaLabelAttr,
  "aria-labelledby": ariaLabelledBy,
}: {
  checked: boolean;
  onChange: (val: boolean) => void;
  disabled?: boolean;
  ariaLabel?: string;
  "aria-label"?: string;
  "aria-labelledby"?: string;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={ariaLabel ?? ariaLabelAttr}
      aria-labelledby={ariaLabelledBy}
      disabled={disabled}
      onClick={() => onChange(!checked)}
      className={cn(
        "relative inline-flex h-[30px] w-[50px] shrink-0 cursor-pointer items-center rounded-full p-[3px] transition-colors",
        checked ? "bg-[var(--success)]" : "bg-[var(--separator)]",
        disabled && "opacity-50 cursor-not-allowed",
      )}
    >
      <motion.span
        layout
        transition={{ type: "spring", stiffness: 500, damping: 32 }}
        className={cn(
          "h-[24px] w-[24px] rounded-full bg-white shadow-[0_2px_5px_rgba(0,0,0,0.18)]",
          checked ? "ml-auto" : "ml-0",
        )}
      />
    </button>
  );
}

export function EmptyState({
  icon,
  title,
  description,
  action,
}: {
  icon: React.ReactNode;
  title: string;
  description: string;
  action?: React.ReactNode;
}) {
  return (
    <div className="flex flex-col items-center justify-center rounded-[22px] border border-dashed border-[var(--separator)] bg-[var(--bg-surface)]/60 px-6 py-14 text-center">
      <div className="mb-3 flex h-14 w-14 items-center justify-center rounded-2xl bg-[var(--accent-soft)] text-[var(--accent)]">
        {icon}
      </div>
      <h3 className="text-[16px] font-semibold tracking-tight">{title}</h3>
      <p className="mt-1 max-w-sm text-[13.5px] leading-relaxed text-[var(--text-secondary)]">{description}</p>
      {action && <div className="mt-5">{action}</div>}
    </div>
  );
}

export function SkeletonCard({ className }: { className?: string }) {
  return (
    <div className={cn("animate-pulse rounded-[20px] bg-[var(--bg-surface)] border border-[var(--separator)] p-4", className)}>
      <div className="h-3.5 w-24 rounded-full bg-[var(--bg-secondary)]" />
      <div className="mt-3 h-7 w-16 rounded-lg bg-[var(--bg-secondary)]" />
      <div className="mt-3 h-3 w-32 rounded-full bg-[var(--bg-secondary)]" />
    </div>
  );
}
