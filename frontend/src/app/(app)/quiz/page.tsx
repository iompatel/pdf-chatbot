"use client";

import React, { Suspense, useCallback, useEffect, useRef, useState } from "react";
import { useSearchParams } from "next/navigation";
import { CheckCircle2, Clock, ListChecks, Loader2, Plus, RotateCcw } from "lucide-react";
import { useToast } from "@/components/providers";
import { SegmentedControl } from "@/components/ui/primitives";
import {
  createSavedNote,
  deleteQuiz,
  generateQuiz,
  generateWeakAreasQuiz,
  getQuizAttempt,
  listDocuments,
  listQuizAttempts,
  listQuizSummaries,
  submitQuiz,
} from "@/lib/backend";
import type { PdfDocument, QuizAttempt, QuizSummary } from "@/lib/types";
import { cn } from "@/lib/utils";

function ScoreRing({ pct }: { pct: number }) {
  const size = 148;
  const stroke = 12;
  const r = (size - stroke) / 2;
  const circ = 2 * Math.PI * r;
  const offset = circ - (pct / 100) * circ;
  return (
    <div className="relative flex items-center justify-center" style={{ width: size, height: size }}>
      <svg width={size} height={size} className="-rotate-90">
        <circle cx={size / 2} cy={size / 2} r={r} fill="none" stroke="var(--bg-secondary)" strokeWidth={stroke} />
        <circle
          cx={size / 2}
          cy={size / 2}
          r={r}
          fill="none"
          stroke={pct >= 70 ? "var(--accent)" : "var(--warning)"}
          strokeWidth={stroke}
          strokeDasharray={circ}
          strokeDashoffset={offset}
          strokeLinecap="round"
        />
      </svg>
      <div className="absolute text-center">
        <p className="text-[32px] font-bold tracking-tight tabular-nums leading-none">{pct}%</p>
        <p className="mt-1 text-[12px] text-[var(--text-tertiary)]">Score</p>
      </div>
    </div>
  );
}

function QuizInner() {
  const params = useSearchParams();
  const { toast } = useToast();

  const [docs, setDocs] = useState<PdfDocument[]>([]);
  const [quizzes, setQuizzes] = useState<QuizSummary[]>([]);
  const [latestAttempt, setLatestAttempt] = useState<QuizAttempt | null>(null);
  const [activeQuiz, setActiveQuiz] = useState<QuizSummary | null>(null);

  const [qIdx, setQIdx] = useState(0);
  const [answers, setAnswers] = useState<Record<string, string | number>>({});
  const [checked, setChecked] = useState<boolean>(false);
  const [secondsLeft, setSecondsLeft] = useState(600);

  const [selectedDocId, setSelectedDocId] = useState("all");
  const [difficulty, setDifficulty] = useState<"easy" | "medium" | "hard" | "mixed">("mixed");
  const [quizType, setQuizType] = useState<"mcq" | "tf" | "mixed">("mcq");
  const [count, setCount] = useState(6);
  const [creating, setCreating] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [retaking, setRetaking] = useState(false);
  const [savingMistakes, setSavingMistakes] = useState(false);
  const [deletingQuizId, setDeletingQuizId] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const quizReqIdRef = useRef(0);
  const actionRef = useRef(false);
  const deleteRef = useRef(false);
  const deadlineRef = useRef<number | null>(null);
  const secondsLeftRef = useRef(secondsLeft);
  secondsLeftRef.current = secondsLeft;

  const reqQuiz = params.get("quizId");

  const applyQuizLoaded = useCallback((quiz: QuizSummary, attempt: QuizAttempt | null) => {
    setActiveQuiz(quiz);
    setLatestAttempt(attempt);
    setQIdx(0);
    setAnswers({});
    setChecked(false);
    const secs = quiz.time_limit_sec || 0;
    setSecondsLeft(secs);
    deadlineRef.current = secs > 0 ? Date.now() + secs * 1000 : null;
  }, []);

  const loadQuiz = useCallback(async (quizId: string) => {
    const reqId = ++quizReqIdRef.current;
    try {
      const res = await getQuizAttempt(quizId);
      if (reqId !== quizReqIdRef.current) return;
      applyQuizLoaded(res.quiz, res.attempt ?? null);
    } catch (err) {
      if (reqId !== quizReqIdRef.current) return;
      toast((err as Error).message, "error");
    }
  }, [applyQuizLoaded, toast]);

  const loadInitial = useCallback(async () => {
    setLoading(true);
    setLoadError(null);
    try {
      if (reqQuiz) {
        const [dRes, qRes, activeRes] = await Promise.all([
          listDocuments({ status: "ready" }),
          listQuizSummaries(),
          getQuizAttempt(reqQuiz).catch(() => null),
        ]);
        setDocs(dRes.documents);
        setQuizzes(qRes);
        if (activeRes) {
          applyQuizLoaded(activeRes.quiz, activeRes.attempt ?? null);
        } else if (qRes[0]) {
          await loadQuiz(qRes[0].id);
        }
      } else {
        const [dRes, quizBranch] = await Promise.all([
          listDocuments({ status: "ready" }),
          listQuizSummaries().then(async (qRes) => {
            if (qRes[0]) {
              const activeRes = await getQuizAttempt(qRes[0].id).catch(() => null);
              return { qRes, activeRes, latestAttempt: null as QuizAttempt | null };
            }
            const aRes = await listQuizAttempts().catch(() => ({ attempts: [] as QuizAttempt[] }));
            return { qRes, activeRes: null, latestAttempt: aRes.attempts[0] ?? null };
          }),
        ]);
        setDocs(dRes.documents);
        setQuizzes(quizBranch.qRes);
        if (quizBranch.activeRes) {
          applyQuizLoaded(quizBranch.activeRes.quiz, quizBranch.activeRes.attempt ?? null);
        } else if (quizBranch.latestAttempt) {
          setLatestAttempt(quizBranch.latestAttempt);
        }
      }
    } catch (err) {
      const msg = (err as Error).message || "Failed to load quizzes";
      setLoadError(msg);
      toast(msg, "error");
    } finally {
      setLoading(false);
    }
  }, [reqQuiz, applyQuizLoaded, loadQuiz, toast]);

  useEffect(() => {
    void loadInitial();
  }, [loadInitial]);

  const isQuizTimed = Boolean(
    activeQuiz &&
      activeQuiz.status === "in_progress" &&
      (activeQuiz as QuizSummary & { include_timer?: boolean }).include_timer &&
      activeQuiz.time_limit_sec > 0,
  );

  useEffect(() => {
    if (!isQuizTimed) return;
    if (deadlineRef.current === null) {
      deadlineRef.current = Date.now() + secondsLeftRef.current * 1000;
    }
    let timerId: number | null = null;

    const syncRemaining = () => {
      if (deadlineRef.current === null) return;
      const next = Math.max(0, Math.ceil((deadlineRef.current - Date.now()) / 1000));
      setSecondsLeft(next);
    };

    const stopTimer = () => {
      if (timerId !== null) {
        window.clearInterval(timerId);
        timerId = null;
      }
    };

    const startTimer = () => {
      stopTimer();
      if (document.visibilityState !== "visible") return;
      syncRemaining();
      timerId = window.setInterval(syncRemaining, 1000);
    };

    const handleVisibility = () => {
      if (document.visibilityState !== "visible") {
        stopTimer();
      } else {
        startTimer();
      }
    };

    document.addEventListener("visibilitychange", handleVisibility);
    startTimer();
    return () => {
      stopTimer();
      document.removeEventListener("visibilitychange", handleVisibility);
    };
  }, [isQuizTimed]);

  const handleGenerate = async () => {
    if (actionRef.current) return;
    const docIds = selectedDocId === "all" ? docs.map((d) => d.id) : [selectedDocId];
    if (docIds.length === 0) {
      toast("Upload and index a PDF before generating a quiz.", "info");
      return;
    }
    actionRef.current = true;
    setCreating(true);
    try {
      const res = await generateQuiz({
        document_ids: docIds,
        count,
        difficulty,
        quiz_type: quizType,
      });
      setQuizzes((p) => [res.quiz, ...p.filter((q) => q.id !== res.quiz.id)]);
      applyQuizLoaded(res.quiz, null);
      toast(`Quiz ready (${res.quiz.question_count} questions)`, "success");
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      actionRef.current = false;
      setCreating(false);
    }
  };

  const handleSubmit = async () => {
    if (!activeQuiz || actionRef.current) return;
    actionRef.current = true;
    setSubmitting(true);
    try {
      const res = await submitQuiz(activeQuiz.id, answers, activeQuiz);
      setLatestAttempt(res.attempt);
      setActiveQuiz((prev) =>
        prev && prev.id === activeQuiz.id
          ? {
              ...prev,
              status: "completed",
              latest_score: res.attempt.score_pct,
              latest_passed: res.attempt.passed,
              attempt_count: (prev.attempt_count || 0) + 1,
            }
          : prev,
      );
      setQuizzes((prev) =>
        prev.map((quiz) =>
          quiz.id === activeQuiz.id
            ? {
                ...quiz,
                status: "completed",
                latest_score: res.attempt.score_pct,
                latest_passed: res.attempt.passed,
                attempt_count: (quiz.attempt_count || 0) + 1,
              }
            : quiz,
        ),
      );
      toast(`Scored ${res.attempt.score_pct}%!`, res.attempt.passed ? "success" : "info");
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      actionRef.current = false;
      setSubmitting(false);
    }
  };

  const handleRetakeWrong = async () => {
    if (!latestAttempt || actionRef.current || latestAttempt.score_pct >= 100 || latestAttempt.correct_count >= latestAttempt.total_count) return;
    actionRef.current = true;
    setRetaking(true);
    try {
      const res = await generateWeakAreasQuiz();
      setQuizzes((p) => [res.quiz, ...p.filter((q) => q.id !== res.quiz.id)]);
      applyQuizLoaded(res.quiz, null);
      toast("Loaded a practice quiz for your weak areas!", "success");
    } catch (err) {
      toast((err as Error).message, "info");
    } finally {
      actionRef.current = false;
      setRetaking(false);
    }
  };

  const handleSaveMistakes = async () => {
    if (!latestAttempt || actionRef.current) return;
    const mistakes = (latestAttempt.review_details || []).filter((item) => !item.is_correct);
    const lines = [
      `Scored **${latestAttempt.score_pct}%** (${latestAttempt.correct_count}/${latestAttempt.total_count} correct).`,
    ];
    if (mistakes.length > 0) {
      lines.push("", "### Questions to Review");
      mistakes.forEach((item, idx) => {
        lines.push(
          `\n**${idx + 1}. ${item.question}**`,
          `- Your answer: ${item.selected_answer || "No answer submitted"}`,
          `- Correct answer: ${item.correct_answer || "—"}`,
        );
        if (item.explanation) lines.push(`- Explanation: ${item.explanation}`);
        if (item.source_page) lines.push(`- Source: ${item.source_document || "Document"}, p.${item.source_page}`);
      });
    } else {
      lines.push("", "No mistakes recorded — every graded question was answered correctly.");
    }
    actionRef.current = true;
    setSavingMistakes(true);
    try {
      await createSavedNote({
        title: `Quiz ${mistakes.length > 0 ? "Mistakes" : "Summary"} — ${latestAttempt.quiz_title}`,
        content: lines.join("\n"),
        tags: ["Quiz", ...(mistakes.length > 0 ? ["Mistakes"] : [])],
      });
      toast(mistakes.length > 0 ? `Saved ${mistakes.length} mistake(s) to Bookmarks` : "Saved quiz summary to Bookmarks", "success");
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      actionRef.current = false;
      setSavingMistakes(false);
    }
  };

  const currentQ = activeQuiz?.questions?.[qIdx];
  const chosenValue = currentQ ? answers[currentQ.id] : undefined;
  const chosenIdx = typeof chosenValue === "number" ? chosenValue : undefined;
  const totalQs = activeQuiz?.questions?.length || 1;
  const mm = String(Math.floor(secondsLeft / 60)).padStart(2, "0");
  const ss = String(secondsLeft % 60).padStart(2, "0");

  return (
    <div className="mx-auto w-full max-w-6xl px-4 py-6 sm:px-7 lg:px-8 space-y-5">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="apple-title text-[34px] sm:text-[44px]">
            Quiz
          </h1>
          <p className="mt-0.5 text-[14px] text-[var(--text-secondary)]">
            Multiple choice and true/false questions with page references.
          </p>
        </div>
      </div>

      {/* Quick Generator Bar */}
      <div className="ios-card flex flex-wrap items-center gap-2.5 p-3.5">
        <select value={selectedDocId} onChange={(e) => setSelectedDocId(e.target.value)} className="rounded-full bg-[var(--bg-secondary)] px-3 py-1.5 text-[12.5px] font-semibold outline-none">
          <option value="all">Source: All PDFs</option>
          {docs.map((d) => <option key={d.id} value={d.id}>{d.title}</option>)}
        </select>
        <select value={count} onChange={(e) => setCount(Number(e.target.value))} className="rounded-full bg-[var(--bg-secondary)] px-3 py-1.5 text-[12.5px] font-semibold outline-none">
          {[5, 6, 10, 15, 20].map((n) => <option key={n} value={n}>{n} Questions</option>)}
        </select>
        <select value={difficulty} onChange={(e) => setDifficulty(e.target.value as typeof difficulty)} className="rounded-full bg-[var(--bg-secondary)] px-3 py-1.5 text-[12.5px] font-semibold outline-none">
          <option value="mixed">Mixed</option>
          <option value="easy">Easy</option>
          <option value="medium">Medium</option>
          <option value="hard">Hard</option>
        </select>
        <SegmentedControl
          layoutId="quiz-type-seg"
          value={quizType}
          onChange={setQuizType}
          options={[
            { value: "mcq", label: "MCQ" },
            { value: "tf", label: "True/False" },
            { value: "mixed", label: "Mixed" },
          ]}
        />
        <button
          disabled={creating || docs.length === 0}
          onClick={handleGenerate}
          className="ios-btn-primary ml-auto inline-flex items-center gap-1.5 rounded-full px-4 py-1.5 text-[13px]"
        >
          {creating ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Plus className="h-3.5 w-3.5" />}
          New Quiz
        </button>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-12 gap-5">
        {/* Live Quiz Card */}
        <div className="lg:col-span-6 ios-card p-6 flex flex-col justify-between space-y-5">
          {loading ? (
            <div className="h-56 animate-pulse rounded-2xl bg-[var(--bg-secondary)]" />
          ) : loadError && !activeQuiz ? (
            <div className="py-12 text-center space-y-3">
              <p className="text-[14px] font-semibold text-[var(--danger)]">{loadError}</p>
              <button
                type="button"
                onClick={() => void loadInitial()}
                className="ios-btn-secondary rounded-full px-4 py-1.5 text-[12.5px] font-semibold"
              >
                Retry
              </button>
            </div>
          ) : !currentQ || !activeQuiz ? (
            <div className="py-16 text-center space-y-2">
              <ListChecks className="mx-auto h-10 w-10 text-[var(--accent)]" />
              <p className="font-semibold">Click New Quiz to start practicing</p>
            </div>
          ) : (
            <>
              <div className="space-y-3">
                <div className="flex items-center justify-between">
                  <div>
                    <p className="text-[10.5px] font-semibold uppercase tracking-wider text-[var(--text-tertiary)]">
                      Live Quiz
                    </p>
                    <h2 className="text-[18px] font-bold tracking-tight tabular-nums">
                      Question {qIdx + 1} of {totalQs}
                    </h2>
                  </div>
                  <span className="inline-flex items-center gap-1 rounded-full bg-[var(--bg-secondary)] px-3 py-1 text-[12.5px] font-semibold tabular-nums">
                    <Clock className="h-3.5 w-3.5 text-[var(--text-secondary)]" />
                    {isQuizTimed ? `${mm}:${ss}` : "Untimed"}
                  </span>
                </div>

                <div className="h-1.5 w-full overflow-hidden rounded-full bg-[var(--bg-secondary)]">
                  <div
                    className="h-full rounded-full bg-[var(--accent)] transition-all"
                    style={{ width: `${Math.round(((qIdx + 1) / totalQs) * 100)}%` }}
                  />
                </div>

                <p className="pt-2 text-[17px] font-semibold leading-snug tracking-tight">
                  {currentQ.prompt}
                </p>

                {currentQ.question_type === "short" ? (
                  <div className="space-y-2 pt-1">
                    <textarea
                      rows={3}
                      value={typeof chosenValue === "string" ? chosenValue : ""}
                      onChange={(e) => setAnswers((p) => ({ ...p, [currentQ.id]: e.target.value.slice(0, 400) }))}
                      placeholder="Type your answer…"
                      className="ios-input w-full px-3.5 py-3 text-[14px]"
                    />
                  </div>
                ) : (
                  <div className="space-y-2.5 pt-1">
                    {currentQ.options.map((opt, idx) => {
                      const selected = chosenIdx === idx;
                      const letter = currentQ.question_type === "tf" ? (idx === 0 ? "T" : "F") : String.fromCharCode(65 + idx);
                      return (
                        <button
                          key={idx}
                          type="button"
                          onClick={() => {
                            setAnswers((p) => ({ ...p, [currentQ.id]: idx }));
                            setChecked(true);
                          }}
                          className={cn(
                            "flex w-full items-center gap-3 rounded-2xl px-4 py-3 text-left text-[13.5px] font-medium transition border",
                            selected
                              ? "bg-[var(--accent)] text-white border-transparent"
                              : "bg-[var(--bg-secondary)] text-[var(--text-primary)] border-transparent hover:border-[var(--accent)]/40",
                          )}
                        >
                          <span className={cn("font-bold", selected ? "text-white" : "text-[var(--text-tertiary)]")}>
                            {letter}
                          </span>
                          <span className="flex-1 leading-snug">{opt}</span>
                        </button>
                      );
                    })}
                  </div>
                )}

                {checked && chosenIdx !== undefined && currentQ.correct_index >= 0 && currentQ.question_type !== "short" && (
                  <div
                    className={cn(
                      "rounded-2xl px-4 py-3 text-[13px] leading-relaxed",
                      chosenIdx === currentQ.correct_index
                        ? "bg-[var(--success-soft)] text-[var(--text-primary)]"
                        : "bg-[var(--danger-soft)] text-[var(--text-primary)]",
                    )}
                  >
                    <p className={cn("font-semibold", chosenIdx === currentQ.correct_index ? "text-[var(--success)]" : "text-[var(--danger)]")}>
                      {chosenIdx === currentQ.correct_index ? "Correct!" : "Review source"}
                    </p>
                    <p className="mt-0.5 text-[12.5px] text-[var(--text-secondary)]">{currentQ.explanation}</p>
                    {currentQ.document_name ? (
                      <p className="mt-1 text-[11.5px] text-[var(--text-tertiary)]">
                        Source: {currentQ.document_name}, p.{currentQ.page_number}
                      </p>
                    ) : null}
                  </div>
                )}
              </div>

              <div className="flex items-center justify-between gap-2 pt-2">
                <button
                  disabled={qIdx === 0}
                  onClick={() => { setQIdx((i) => Math.max(0, i - 1)); setChecked(false); }}
                  className="ios-btn-secondary rounded-full px-4 py-2 text-[13px] disabled:opacity-40"
                >
                  Previous
                </button>
                {qIdx + 1 < totalQs ? (
                  <button
                    onClick={() => { setQIdx((i) => i + 1); setChecked(false); }}
                    className="ios-btn-primary rounded-full px-6 py-2 text-[13px]"
                  >
                    Next question
                  </button>
                ) : activeQuiz.status === "completed" ? (
                  <span className="rounded-full bg-[var(--success-soft)] px-4 py-2 text-[12.5px] font-semibold text-[var(--success)]">
                    Already submitted
                  </span>
                ) : (
                  <button
                    disabled={submitting}
                    onClick={() => void handleSubmit()}
                    className="ios-btn-primary inline-flex items-center gap-1.5 rounded-full px-6 py-2 text-[13px] disabled:opacity-50"
                  >
                    {submitting ? <Loader2 className="h-4 w-4 animate-spin" /> : <CheckCircle2 className="h-4 w-4" />}
                    {submitting ? "Submitting…" : "Submit Quiz"}
                  </button>
                )}
              </div>
            </>
          )}
        </div>

        <div className="lg:col-span-6 ios-card p-6 flex flex-col justify-between space-y-5">
          {!latestAttempt ? (
            <div className="py-16 text-center space-y-2">
              <p className="text-[16px] font-semibold">Your score ring appears here</p>
              <p className="text-[13px] text-[var(--text-secondary)]">Complete and submit a quiz to view page-wise accuracy.</p>
            </div>
          ) : (
            <>
              <div>
                <p className="text-[10.5px] font-semibold uppercase tracking-wider text-[var(--text-tertiary)]">
                  Results
                </p>
                <h2 className="text-[20px] font-bold tracking-tight">Quiz Results</h2>

                <div className="mt-5 flex flex-col sm:flex-row items-center gap-6">
                  <ScoreRing pct={latestAttempt.score_pct} />
                  <div className="space-y-1.5 text-center sm:text-left">
                    <span
                      className={cn(
                        "inline-block rounded-full px-3 py-0.5 text-[12px] font-semibold",
                        latestAttempt.passed ? "bg-[var(--success)] text-white" : "bg-[var(--warning-soft)] text-[var(--warning)]",
                      )}
                    >
                      {latestAttempt.passed ? "Passed" : "Needs Review"}
                    </span>
                    <p className="text-[14px] font-semibold tabular-nums">
                      {latestAttempt.correct_count} of {latestAttempt.total_count} correct · Pass mark 70%
                    </p>
                    <p className="text-[12.5px] text-[var(--text-tertiary)] tabular-nums">
                      Time taken: {Math.floor(latestAttempt.time_taken_sec / 60)}m {latestAttempt.time_taken_sec % 60}s
                    </p>
                  </div>
                </div>

                {/* Accuracy by page horizontal blue bars */}
                <div className="mt-6 space-y-3">
                  <h3 className="text-[13.5px] font-bold">Accuracy by page</h3>
                  {(latestAttempt.page_breakdown || []).map((b) => (
                    <div key={b.label} className="flex items-center gap-3 text-[12.5px]">
                      <span className="w-16 shrink-0 text-[var(--text-secondary)]">{b.label}</span>
                      <div className="h-2 flex-1 overflow-hidden rounded-full bg-[var(--bg-secondary)]">
                        <div className="h-full rounded-full bg-[var(--accent)]" style={{ width: `${b.accuracy_pct}%` }} />
                      </div>
                      <span className="w-10 shrink-0 text-right font-bold tabular-nums">{b.accuracy_pct}%</span>
                    </div>
                  ))}
                </div>

                {(latestAttempt.review_details || []).length > 0 ? (
                  <div className="mt-6 space-y-2">
                    <h3 className="text-[13.5px] font-bold">Answer review</h3>
                    <div className="max-h-64 space-y-2 overflow-y-auto pr-1">
                      {(latestAttempt.review_details || []).map((item, idx) => (
                        <details key={item.id || idx} className="rounded-2xl bg-[var(--bg-secondary)] px-3.5 py-2.5 text-[12.5px]">
                          <summary className="flex cursor-pointer list-none items-center justify-between gap-2 font-semibold">
                            <span className="truncate">{idx + 1}. {item.question}</span>
                            <span className={item.is_correct ? "text-[var(--success)]" : "text-[var(--danger)]"}>{item.is_correct ? "Correct" : "Wrong"}</span>
                          </summary>
                          <div className="mt-1.5 space-y-1 text-[var(--text-secondary)]">
                            {item.selected_answer ? <p>Your answer: {item.selected_answer}</p> : <p>No answer submitted</p>}
                            <p>Correct answer: {item.correct_answer}</p>
                            {item.explanation ? <p>{item.explanation}</p> : null}
                            {item.source_page ? <p className="text-[11.5px] text-[var(--text-tertiary)]">Source: {item.source_document || "Document"}, p.{item.source_page}</p> : null}
                          </div>
                        </details>
                      ))}
                    </div>
                  </div>
                ) : null}
              </div>

              <div className="flex flex-wrap gap-2.5 pt-2">
                <button
                  disabled={retaking || latestAttempt.score_pct >= 100 || latestAttempt.correct_count >= latestAttempt.total_count}
                  onClick={() => void handleRetakeWrong()}
                  className="ios-btn-primary inline-flex flex-1 items-center justify-center gap-1.5 rounded-full px-4 py-2.5 text-[13px] disabled:opacity-40"
                >
                  <RotateCcw className="h-3.5 w-3.5" />
                  {retaking ? "Loading…" : "Retake Wrong Questions"}
                </button>
                <button
                  disabled={savingMistakes}
                  onClick={() => void handleSaveMistakes()}
                  className="ios-btn-secondary rounded-full px-4 py-2.5 text-[13px] font-semibold disabled:opacity-50"
                >
                  {savingMistakes ? "Saving…" : "Save Mistakes"}
                </button>
              </div>
            </>
          )}
        </div>
      </div>

      {/* Saved Quizzes Quick Selector */}
      {quizzes.length > 0 && (
        <div className="flex items-center gap-2 overflow-x-auto pb-1">
          {quizzes.map((q) => (
            <div key={q.id} className="flex shrink-0 items-center gap-1 rounded-full border border-[var(--separator)] bg-[var(--bg-surface)] pr-1">
              <button
                onClick={() => void loadQuiz(q.id)}
                className={cn(
                  "rounded-full px-3.5 py-1.5 text-[12px] font-semibold transition",
                  activeQuiz?.id === q.id ? "bg-[var(--accent)] text-white" : "text-[var(--text-secondary)]",
                )}
              >
                {q.title} {q.latest_score != null ? `· ${q.latest_score}%` : ""}
              </button>
              <button
                disabled={deletingQuizId === q.id}
                onClick={async () => {
                  if (deleteRef.current || !window.confirm(`Delete quiz “${q.title}”?`)) return;
                  deleteRef.current = true;
                  setDeletingQuizId(q.id);
                  try {
                    await deleteQuiz(q.id);
                    const remaining = quizzes.filter((item) => item.id !== q.id);
                    setQuizzes(remaining);
                    if (activeQuiz?.id === q.id) {
                      setActiveQuiz(null);
                      setLatestAttempt(null);
                    }
                    toast("Quiz deleted", "info");
                  } catch (err) {
                    toast((err as Error).message, "error");
                  } finally {
                    deleteRef.current = false;
                    setDeletingQuizId(null);
                  }
                }}
                className="rounded-full px-1.5 py-1 text-[11px] text-[var(--text-tertiary)] hover:text-[var(--danger)] disabled:opacity-40"
                title="Delete quiz"
                aria-label={`Delete quiz ${q.title}`}
              >
                ×
              </button>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

export default function QuizPage() {
  return (
    <Suspense fallback={<div className="p-8 text-[14px] text-[var(--text-tertiary)]">Loading Quiz...</div>}>
      <QuizInner />
    </Suspense>
  );
}
