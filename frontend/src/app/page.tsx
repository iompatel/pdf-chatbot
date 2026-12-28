"use client";

import React from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect } from "react";
import { motion } from "motion/react";
import {
  ArrowRight,
  BookOpen,
  FileText,
  Lock,
  MessageSquareText,
  Quote,
  Search,
  ShieldCheck,
} from "lucide-react";
import { useAuth } from "@/components/providers";
import { ThemeToggle } from "@/components/ui/theme-toggle";
import { COPYRIGHT_YEAR, CreditLinks } from "@/components/ui/SiteCredits";
import Loader from "@/components/kokonutui/loader";

const EASE: [number, number, number, number] = [0.23, 1, 0.32, 1];

const FEATURES = [
  {
    icon: Search,
    title: "Hybrid search",
    copy: "Semantic and keyword search are combined and reranked to find relevant passages.",
  },
  {
    icon: Quote,
    title: "Page citations",
    copy: "Answers point to the page they came from. Open the PDF beside the chat to check the source.",
  },
  {
    icon: BookOpen,
    title: "Study tools",
    copy: "Turn documents into Q&A banks, quizzes, flashcards, and study sessions.",
  },
  {
    icon: FileText,
    title: "Local-first by default",
    copy: "Index files locally without API keys. Add a provider when you want better answers.",
  },
];

const STEPS = [
  {
    step: "01",
    title: "Upload your sources.",
    copy: "Drop in PDFs, contracts, papers, slides, or notes. Text, tables, and scanned pages are extracted and indexed.",
  },
  {
    step: "02",
    title: "Ask a question.",
    copy: "Pick one document or your whole library. Answers link to the source page and include follow-up questions.",
  },
  {
    step: "03",
    title: "Study the material.",
    copy: "Compare documents, generate quizzes, review flashcards, and save notes to revisit.",
  },
];

const PRIVACY = [
  [Lock, "Secure sessions", "HttpOnly cookies, CSRF protection, and revocable devices."],
  [ShieldCheck, "Strict grounding", "Refuses to answer when the retrieved passages are not enough."],
  [FileText, "Data export", "Export your account data and download your documents."],
];

function Reveal({
  children,
  delay = 0,
  className,
}: {
  children: React.ReactNode;
  delay?: number;
  className?: string;
}) {
  return (
    <motion.div
      initial={{ opacity: 0, y: 16 }}
      whileInView={{ opacity: 1, y: 0 }}
      viewport={{ once: true, margin: "-60px" }}
      transition={{ duration: 0.55, delay, ease: EASE }}
      className={className}
    >
      {children}
    </motion.div>
  );
}

export default function HomePage() {
  const { user, loading } = useAuth();
  const router = useRouter();

  useEffect(() => {
    if (!loading && user) {
      router.replace(user.force_password_reset ? "/settings" : "/dashboard");
    }
  }, [user, loading, router]);

  if (user) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-[var(--bg-canvas)]">
        <Loader size="md" title="PDF Chatbot" subtitle="" />
      </div>
    );
  }

  return (
    <div className="min-h-screen bg-[var(--bg-canvas)] text-[var(--text-primary)]">
      <header className="sticky top-0 z-40 border-b border-[var(--separator)] bg-[var(--bg-canvas)]/85 backdrop-blur-xl">
        <div className="mx-auto flex h-14 max-w-5xl items-center justify-between px-5 sm:px-8">
          <Link href="/" className="text-[15px] font-semibold tracking-[-0.02em]">
            PDF Chatbot
          </Link>
          <nav className="hidden items-center gap-7 text-[13px] text-[var(--text-secondary)] md:flex">
            <a href="#workflow" className="transition-colors hover:text-[var(--text-primary)]">How it works</a>
            <a href="#features" className="transition-colors hover:text-[var(--text-primary)]">Features</a>
            <Link href="/privacy" className="transition-colors hover:text-[var(--text-primary)]">Privacy</Link>
          </nav>
          <div className="flex items-center gap-3 text-[13px]">
            <ThemeToggle />
            <Link href="/login" className="hidden text-[var(--text-secondary)] transition-colors hover:text-[var(--text-primary)] sm:inline">
              Sign in
            </Link>
            <Link href="/signup" className="ios-btn-primary px-4 py-1.5 text-[13px]">
              Create account
            </Link>
          </div>
        </div>
      </header>

      <main>
        <section className="relative px-5 pb-16 pt-20 sm:px-8 sm:pb-24 sm:pt-28">
          <div className="mx-auto max-w-4xl text-center">
            <motion.h1
              initial={{ opacity: 0, y: 16 }}
              animate={{ opacity: 1, y: 0 }}
              transition={{ duration: 0.6, ease: EASE }}
              className="apple-hero-title"
            >
              Ask your PDFs.
              <br />
              Get cited answers.
            </motion.h1>
            <motion.p
              initial={{ opacity: 0, y: 12 }}
              animate={{ opacity: 1, y: 0 }}
              transition={{ duration: 0.6, delay: 0.1, ease: EASE }}
              className="mx-auto mt-6 max-w-xl text-[17px] leading-relaxed text-[var(--text-secondary)] sm:text-[19px]"
            >
              Upload PDFs and other documents, ask questions, and check the page
              an answer came from. The same files can generate quizzes and
              flashcards.
            </motion.p>
            <motion.div
              initial={{ opacity: 0, y: 12 }}
              animate={{ opacity: 1, y: 0 }}
              transition={{ duration: 0.6, delay: 0.18, ease: EASE }}
              className="mt-8 flex flex-wrap items-center justify-center gap-x-7 gap-y-4"
            >
              <Link href="/signup" className="ios-btn-primary inline-flex items-center gap-2 px-6 py-2.5 text-[14.5px]">
                Create account
                <ArrowRight className="h-4 w-4" />
              </Link>
              <Link href="/login" className="inline-flex items-center gap-1.5 text-[14.5px] font-medium text-[var(--accent)] hover:underline">
                Sign in
                <ArrowRight className="h-3.5 w-3.5" />
              </Link>
            </motion.div>
          </div>

          <motion.div
            initial={{ opacity: 0, y: 24 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ duration: 0.7, delay: 0.25, ease: EASE }}
            className="mx-auto mt-16 max-w-5xl"
          >
            <div className="apple-surface overflow-hidden">
              <div className="flex items-center gap-3 border-b border-[var(--separator)] bg-[var(--bg-secondary)]/60 px-4 py-2.5">
                <div className="flex gap-1.5">
                  <span className="h-2.5 w-2.5 rounded-full bg-[var(--separator-strong)]" />
                  <span className="h-2.5 w-2.5 rounded-full bg-[var(--separator-strong)]" />
                  <span className="h-2.5 w-2.5 rounded-full bg-[var(--separator-strong)]" />
                </div>
                <span className="mx-auto rounded-full bg-[var(--bg-surface)] px-4 py-1 text-[11px] text-[var(--text-secondary)]">
                  pdfchat.app / workspace / helios-report.pdf
                </span>
              </div>
              <div className="grid gap-3 p-3 sm:grid-cols-12 sm:p-4">
                <div className="hidden rounded-[14px] bg-[var(--bg-secondary)]/60 p-3.5 sm:col-span-3 sm:block">
                  <p className="px-2 text-[12px] font-semibold">Library</p>
                  <div className="mt-3 space-y-1">
                    {["Helios Solar Report", "Q3 Budget Review", "Study Notes", "Contract v4"].map((name, i) => (
                      <div
                        key={name}
                        className={`flex items-center gap-2 rounded-lg px-2 py-1.5 text-[11.5px] ${i === 0 ? "bg-[var(--bg-surface)] font-semibold" : "text-[var(--text-secondary)]"}`}
                      >
                        <FileText className="h-3.5 w-3.5 shrink-0" />
                        <span className="truncate">{name}</span>
                      </div>
                    ))}
                  </div>
                </div>
                <div className="rounded-[14px] border border-[var(--separator)] bg-[var(--bg-surface)] p-4 sm:col-span-9 sm:p-6">
                  <div className="ml-auto w-fit max-w-[75%] rounded-[14px] rounded-br-sm bg-[var(--accent)] px-4 py-2.5 text-[13px] text-white">
                    What is the Helios solar budget and when did it launch?
                  </div>
                  <div className="mt-5 flex gap-3">
                    <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-[var(--bg-secondary)] text-[var(--text-secondary)]">
                      <MessageSquareText className="h-3.5 w-3.5" />
                    </div>
                    <div className="min-w-0 flex-1">
                      <div className="rounded-[14px] rounded-tl-sm bg-[var(--bg-secondary)]/70 px-4 py-3 text-[13px] leading-relaxed">
                        The Helios solar project has a budget of{" "}
                        <strong>$42 million</strong> and launched in{" "}
                        <strong>June 2024</strong>.
                      </div>
                      <div className="mt-3 flex flex-wrap gap-2">
                        {["Helios report · p. 12", "Budget review · p. 3"].map((source) => (
                          <span key={source} className="inline-flex items-center gap-1.5 rounded-full border border-[var(--separator)] bg-[var(--bg-surface)] px-2.5 py-1 text-[11px] text-[var(--text-secondary)]">
                            <Quote className="h-3 w-3 text-[var(--accent)]" />
                            {source}
                          </span>
                        ))}
                      </div>
                      <div className="mt-4 flex flex-wrap gap-2">
                        {["Compare with Nimbus", "Generate a quiz", "Save to bookmarks"].map((f) => (
                          <span key={f} className="rounded-full border border-[var(--separator)] px-3 py-1.5 text-[11.5px] text-[var(--text-secondary)]">
                            {f}
                          </span>
                        ))}
                      </div>
                    </div>
                  </div>
                </div>
              </div>
            </div>
          </motion.div>
        </section>

        <section id="workflow" className="mx-auto max-w-5xl px-5 py-20 sm:px-8 sm:py-28">
          <Reveal>
            <h2 className="apple-section-title">How it works</h2>
            <p className="mt-4 max-w-xl text-[16px] leading-relaxed text-[var(--text-secondary)]">
              Upload files, ask questions, and open the cited PDF page. The same
              documents feed your quizzes and flashcards.
            </p>
          </Reveal>
          <div className="mt-12 grid gap-8 border-t border-[var(--separator)] pt-8 sm:grid-cols-3">
            {STEPS.map((item, i) => (
              <Reveal key={item.step} delay={i * 0.06}>
                <p className="text-[12px] font-semibold tabular-nums text-[var(--accent)]">{item.step}</p>
                <h3 className="mt-2 text-[19px] font-semibold tracking-[-0.02em]">{item.title}</h3>
                <p className="mt-2 text-[14.5px] leading-relaxed text-[var(--text-secondary)]">{item.copy}</p>
              </Reveal>
            ))}
          </div>
        </section>

        <section id="features" className="border-y border-[var(--separator)] bg-[var(--bg-surface)]">
          <div className="mx-auto max-w-5xl px-5 py-20 sm:px-8 sm:py-28">
            <Reveal>
              <h2 className="apple-section-title">What&apos;s included</h2>
            </Reveal>
            <div className="mt-12 grid gap-x-12 gap-y-10 sm:grid-cols-2">
              {FEATURES.map((feature, i) => {
                const Icon = feature.icon;
                return (
                  <Reveal key={feature.title} delay={i * 0.05} className="flex gap-4">
                    <Icon className="mt-0.5 h-5 w-5 shrink-0 text-[var(--text-secondary)]" />
                    <div>
                      <h3 className="text-[17px] font-semibold tracking-[-0.015em]">{feature.title}</h3>
                      <p className="mt-1.5 text-[14.5px] leading-relaxed text-[var(--text-secondary)]">{feature.copy}</p>
                    </div>
                  </Reveal>
                );
              })}
            </div>
          </div>
        </section>

        <section id="privacy" className="mx-auto max-w-5xl px-5 py-20 sm:px-8 sm:py-28">
          <div className="grid gap-10 lg:grid-cols-2 lg:gap-16">
            <Reveal>
              <h2 className="apple-section-title">Your documents stay in your account.</h2>
              <p className="mt-5 max-w-md text-[16px] leading-relaxed text-[var(--text-secondary)]">
                Searches, answers, and study items are scoped to your account.
                Sessions use HttpOnly cookies, CSRF protection, and revocable
                devices. No tracking scripts run on the page.
              </p>
            </Reveal>
            <Reveal delay={0.08} className="divide-y divide-[var(--separator)] border-t border-[var(--separator)]">
              {PRIVACY.map(([Icon, title, copy]) => {
                const I = Icon as typeof Lock;
                return (
                  <div key={title as string} className="flex gap-4 py-5">
                    <I className="mt-0.5 h-4.5 w-4.5 shrink-0 text-[var(--text-secondary)]" />
                    <div>
                      <p className="text-[14.5px] font-semibold">{title as string}</p>
                      <p className="mt-1 text-[13.5px] leading-relaxed text-[var(--text-secondary)]">{copy as string}</p>
                    </div>
                  </div>
                );
              })}
            </Reveal>
          </div>
        </section>

        <section className="border-t border-[var(--separator)] px-5 py-20 text-center sm:px-8 sm:py-24">
          <Reveal className="mx-auto max-w-2xl">
            <h2 className="apple-section-title">Start with one PDF.</h2>
            <p className="mx-auto mt-4 max-w-lg text-[16px] leading-relaxed text-[var(--text-secondary)]">
              Upload a PDF, ask a question, and open the cited page to check it.
            </p>
            <div className="mt-8 flex flex-wrap items-center justify-center gap-x-7 gap-y-4">
              <Link href="/signup" className="ios-btn-primary inline-flex items-center gap-2 px-6 py-2.5 text-[14.5px]">
                Create account <ArrowRight className="h-4 w-4" />
              </Link>
              <Link href="/login" className="apple-link text-[14.5px]">
                Sign in
              </Link>
            </div>
          </Reveal>
        </section>
      </main>

      <footer className="border-t border-[var(--separator)] px-5 py-7 sm:px-8">
        <div className="mx-auto flex max-w-5xl flex-col items-center justify-between gap-4 text-[12px] text-[var(--text-tertiary)] sm:flex-row">
          <span className="font-medium text-[var(--text-secondary)]">
            © {COPYRIGHT_YEAR} PDF Chatbot · MIT License
          </span>
          <div className="flex flex-wrap items-center justify-center gap-x-6 gap-y-2">
            <Link href="/login" className="hover:text-[var(--text-primary)]">Sign in</Link>
            <Link href="/signup" className="hover:text-[var(--text-primary)]">Create account</Link>
            <Link href="/forgot-password" className="hover:text-[var(--text-primary)]">Reset password</Link>
            <Link href="/privacy" className="hover:text-[var(--text-primary)]">Privacy</Link>
            <Link href="/terms" className="hover:text-[var(--text-primary)]">Terms</Link>
          </div>
        </div>
        <div className="mx-auto mt-4 flex max-w-5xl flex-wrap items-center justify-center gap-x-2 gap-y-1 border-t border-[var(--separator)]/60 pt-4 text-[11.5px] text-[var(--text-tertiary)]">
          <span>Special thanks:</span>
          <CreditLinks showRole />
        </div>
      </footer>
    </div>
  );
}
