import React from "react";
import Link from "next/link";
import { CompactCreditsFooter } from "@/components/ui/SiteCredits";

export const metadata = {
  title: "Privacy — PDF Chatbot",
};

export default function PrivacyPage() {
  return (
    <div className="mx-auto max-w-3xl px-5 py-12 text-[14px] leading-relaxed text-[var(--text-secondary)]">
      <Link href="/" className="text-[13px] font-semibold text-[var(--accent)] hover:underline">
        ← Back home
      </Link>
      <h1 className="mt-6 text-[30px] font-bold tracking-tight text-[var(--text-primary)]">Privacy</h1>
      <p className="mt-2 text-[13px] text-[var(--text-tertiary)]">
        This page describes how this self-hosted PDF Chatbot deployment handles data. The operator of this
        deployment may adapt it to their own policies and jurisdiction.
      </p>

      <h2 className="mt-8 text-[18px] font-semibold text-[var(--text-primary)]">Data stored</h2>
      <ul className="mt-2 list-disc space-y-1 pl-5">
        <li>Account details (email, display name, hashed password or OAuth provider identity, preferences).</li>
        <li>Uploaded documents, extracted text, vector embeddings, citations, chats, notes, quizzes, and study data.</li>
        <li>Operational logs and audit records needed to run and secure the service.</li>
      </ul>

      <h2 className="mt-8 text-[18px] font-semibold text-[var(--text-primary)]">AI providers</h2>
      <p className="mt-2">
        If an AI provider (for example NVIDIA NIM or another OpenAI-compatible endpoint) is configured, relevant
        document passages, questions, and prompts are sent to that provider to generate answers, embeddings, or
        document intelligence. Without configured providers, local hash embeddings and extractive generation run
        on the server. The operator chooses which providers are enabled.
      </p>

      <h2 className="mt-8 text-[18px] font-semibold text-[var(--text-primary)]">Cookies</h2>
      <p className="mt-2">
        The app uses essential cookies for authentication, session refresh, and CSRF protection. It does not sell
        personal data or run advertising trackers.
      </p>

      <h2 className="mt-8 text-[18px] font-semibold text-[var(--text-primary)]">Your choices</h2>
      <p className="mt-2">
        In Settings you can export your account data or permanently delete your account and stored documents.
        Share links can be revoked from Settings. Contact the operator of this deployment for other privacy
        requests.
      </p>

      <p className="mt-10 text-[12px] text-[var(--text-tertiary)]">
        This is a template description; have the deployment operator review it before public launch.
      </p>
      <div className="mt-8 border-t border-[var(--separator)] pt-6">
        <CompactCreditsFooter />
      </div>
    </div>
  );
}
