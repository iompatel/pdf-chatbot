"use client";

import React from "react";
import Link from "next/link";
import { motion } from "motion/react";
import { ThemeToggle } from "@/components/ui/theme-toggle";
import { CompactCreditsFooter } from "@/components/ui/SiteCredits";

const EASE: [number, number, number, number] = [0.23, 1, 0.32, 1];

export function AuthShell({
  subtitle,
  children,
}: {
  subtitle: string;
  children: React.ReactNode;
}) {
  return (
    <div className="flex min-h-screen flex-col bg-[var(--bg-canvas)]">
      <header className="flex h-14 shrink-0 items-center justify-between px-5 sm:px-8">
        <Link href="/" className="text-[15px] font-semibold tracking-[-0.02em]">
          PDF Chatbot
        </Link>
        <ThemeToggle />
      </header>
      <main className="flex flex-1 items-center justify-center px-5 pb-16 pt-4 sm:px-8">
        <motion.div
          initial={{ opacity: 0, y: 12 }}
          animate={{ opacity: 1, y: 0 }}
          transition={{ duration: 0.45, ease: EASE }}
          className="w-full max-w-[400px]"
        >
          <h1 className="text-center text-[30px] font-semibold leading-tight tracking-[-0.03em] sm:text-[34px]">
            {subtitle}
          </h1>
          <div className="mt-8">{children}</div>
        </motion.div>
      </main>
      <footer className="px-5 pb-6 text-center text-[11.5px] text-[var(--text-tertiary)]">
        <div className="mb-2">
          <Link href="/privacy" className="mx-2 hover:text-[var(--text-primary)]">Privacy</Link>
          <Link href="/terms" className="mx-2 hover:text-[var(--text-primary)]">Terms</Link>
        </div>
        <CompactCreditsFooter />
      </footer>
    </div>
  );
}
