import React from "react";
import Link from "next/link";
import { CompactCreditsFooter } from "@/components/ui/SiteCredits";

export const metadata = {
  title: "Terms — PDF Chatbot",
};

export default function TermsPage() {
  return (
    <div className="mx-auto max-w-3xl px-5 py-12 text-[14px] leading-relaxed text-[var(--text-secondary)]">
      <Link href="/" className="text-[13px] font-semibold text-[var(--accent)] hover:underline">
        ← Back home
      </Link>
      <h1 className="mt-6 text-[30px] font-bold tracking-tight text-[var(--text-primary)]">Terms of use</h1>
      <p className="mt-2 text-[13px] text-[var(--text-tertiary)]">
        This is a template for a self-hosted PDF Chatbot deployment. The operator should adapt it before public
        launch.
      </p>

      <h2 className="mt-8 text-[18px] font-semibold text-[var(--text-primary)]">Service</h2>
      <p className="mt-2">
        PDF Chatbot provides document upload, retrieval, question answering, Q&amp;A extraction, quizzes,
        flashcards, and collaboration features. AI-generated answers can be inaccurate or incomplete; verify
        critical information against the cited source documents.
      </p>

      <h2 className="mt-8 text-[18px] font-semibold text-[var(--text-primary)]">Acceptable use</h2>
      <p className="mt-2">
        Do not upload content you are not authorized to process, attempt to access other users&apos; data, disrupt
        the service, or use the service to violate applicable law.
      </p>

      <h2 className="mt-8 text-[18px] font-semibold text-[var(--text-primary)]">Accounts and data</h2>
      <p className="mt-2">
        You are responsible for your account credentials. You can export or delete your account data in Settings.
        The operator may suspend accounts or content that violate these terms or endanger the service.
      </p>

      <h2 className="mt-8 text-[18px] font-semibold text-[var(--text-primary)]">Availability</h2>
      <p className="mt-2">
        The service is provided as-is without warranties. The operator may change, suspend, or discontinue features
        and should publish a contact and governing-law section before production use.
      </p>
      <div className="mt-8 border-t border-[var(--separator)] pt-6">
        <CompactCreditsFooter />
      </div>
    </div>
  );
}
