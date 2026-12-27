"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import { BookOpenCheck, Plus, Trash2 } from "lucide-react";
import { useToast } from "@/components/providers";
import { EmptyState } from "@/components/ui/primitives";
import {
  createFlashcardDeck,
  deleteFlashcardDeck,
  downloadFlashcardExport,
  generateFlashcards,
  listDocuments,
  listFlashcardDecks,
  listFlashcards,
  reviewFlashcard,
} from "@/lib/backend";
import type { PdfDocument } from "@/lib/types";
import { cn } from "@/lib/utils";

export default function FlashcardsPage() {
  const { toast } = useToast();
  const [decks, setDecks] = useState<Array<Record<string, unknown>>>([]);
  const [docs, setDocs] = useState<PdfDocument[]>([]);
  const [deckId, setDeckId] = useState<string>("");
  const [cards, setCards] = useState<Array<Record<string, unknown>>>([]);
  const [title, setTitle] = useState("");
  const [sourceDoc, setSourceDoc] = useState("");
  const [showBack, setShowBack] = useState<Record<string, boolean>>({});
  const [creatingDeck, setCreatingDeck] = useState(false);
  const [generating, setGenerating] = useState(false);
  const [reviewingCardId, setReviewingCardId] = useState<string | null>(null);
  const [removingDeckId, setRemovingDeckId] = useState<string | null>(null);
  const [exportingDeckId, setExportingDeckId] = useState<string | null>(null);
  const deckIdRef = useRef(deckId);
  const cardsReqIdRef = useRef(0);
  deckIdRef.current = deckId;

  const loadDecks = useCallback(async () => {
    try {
      const res = await listFlashcardDecks();
      const list = res.decks || [];
      setDecks(list);
      setDeckId((prev) => {
        if (prev && list.some((deck) => String(deck.id) === prev)) return prev;
        return list[0] ? String(list[0].id) : "";
      });
    } catch (err) {
      toast((err as Error).message, "error");
    }
  }, [toast]);

  const loadCards = useCallback(async (id: string) => {
    const reqId = ++cardsReqIdRef.current;
    if (!id) {
      setCards([]);
      return;
    }
    try {
      const res = await listFlashcards(id);
      if (reqId !== cardsReqIdRef.current || deckIdRef.current !== id) return;
      setCards(res.cards || []);
    } catch (err) {
      if (reqId !== cardsReqIdRef.current) return;
      toast((err as Error).message, "error");
    }
  }, [toast]);

  useEffect(() => {
    let cancelled = false;
    void loadDecks();
    listDocuments({ status: "ready" })
      .then((res) => {
        if (cancelled) return;
        setDocs(res.documents);
        if (res.documents[0]) setSourceDoc(res.documents[0].id);
      })
      .catch((err) => {
        if (!cancelled) toast((err as Error).message || "Failed to load documents", "error");
      });
    return () => {
      cancelled = true;
    };
  }, [loadDecks, toast]);

  useEffect(() => {
    setShowBack({});
    setCards([]);
    if (deckId) void loadCards(deckId);
  }, [deckId, loadCards]);

  const createDeck = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!title.trim() || creatingDeck) return;
    setCreatingDeck(true);
    try {
      const res = await createFlashcardDeck({ title: title.trim() });
      setTitle("");
      await loadDecks();
      setDeckId(String(res.deck.id));
      toast("Deck created", "success");
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      setCreatingDeck(false);
    }
  };

  const generate = async () => {
    if (!deckId || !sourceDoc || generating) return;
    const targetDeckId = deckId;
    setGenerating(true);
    try {
      const res = await generateFlashcards(targetDeckId, "document", sourceDoc, 12);
      toast(`Generated ${res.created} flashcards`, "success");
      await loadDecks();
      if (deckIdRef.current === targetDeckId) {
        await loadCards(targetDeckId);
      }
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      setGenerating(false);
    }
  };

  const review = async (cardId: string, quality: number) => {
    if (reviewingCardId) return;
    const targetDeckId = deckIdRef.current;
    setReviewingCardId(cardId);
    try {
      await reviewFlashcard(cardId, quality);
      setShowBack((prev) => ({ ...prev, [cardId]: false }));
      await Promise.all([loadCards(targetDeckId), loadDecks()]);
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      setReviewingCardId(null);
    }
  };

  const removeDeck = async (id: string) => {
    if (removingDeckId || !window.confirm("Delete this flashcard deck?")) return;
    setRemovingDeckId(id);
    try {
      await deleteFlashcardDeck(id);
      if (deckIdRef.current === id) {
        setDeckId("");
        setCards([]);
      }
      await loadDecks();
      toast("Deck deleted", "info");
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      setRemovingDeckId(null);
    }
  };

  return (
    <div className="mx-auto w-full max-w-5xl px-4 py-6 sm:px-7 lg:px-8 space-y-5">
      <div>
        <h1 className="apple-title text-[34px] sm:text-[44px]">Flashcards</h1>
        <p className="mt-0.5 text-[14px] text-[var(--text-secondary)]">
          Spaced-repetition decks generated from your PDFs.
        </p>
      </div>
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-5">
        <aside className="lg:col-span-4 space-y-3">
          <form onSubmit={createDeck} className="ios-card p-3 flex gap-2">
            <input value={title} onChange={(e) => setTitle(e.target.value)} placeholder="New deck title" className="ios-input flex-1 min-w-0 px-3 py-2 text-[13px]" />
            <button type="submit" disabled={creatingDeck || !title.trim()} aria-label="Create deck" className="ios-btn-primary rounded-full px-3 py-2 text-[12.5px] disabled:opacity-50"><Plus className="h-3.5 w-3.5" /></button>
          </form>
          <div className="ios-card overflow-hidden divide-y divide-[var(--separator)]">
            {decks.map((deck) => {
              const id = String(deck.id);
              const deckTitle = String(deck.title || "flashcards");
              return (
              <div key={id} className={cn("flex items-center gap-2 px-3.5 py-3", deckId === id && "bg-[var(--accent-soft)]")}>
                <button onClick={() => setDeckId(id)} className="min-w-0 flex-1 text-left">
                  <p className="truncate text-[13.5px] font-semibold">{deckTitle}</p>
                  <p className="text-[11.5px] text-[var(--text-tertiary)]">{String(deck.card_count ?? 0)} cards · {String(deck.due_count ?? 0)} due</p>
                </button>
                <button
                  disabled={exportingDeckId === id}
                  onClick={async () => {
                    setExportingDeckId(id);
                    try {
                      await downloadFlashcardExport(id, deckTitle);
                    } catch (err) {
                      toast((err as Error).message, "error");
                    } finally {
                      setExportingDeckId(null);
                    }
                  }}
                  className="text-[11px] font-semibold text-[var(--accent)] hover:underline disabled:opacity-40"
                >
                  Export CSV
                </button>
                <button
                  disabled={removingDeckId === id}
                  onClick={() => void removeDeck(id)}
                  aria-label={`Delete deck ${deckTitle}`}
                  className="text-[var(--text-tertiary)] hover:text-[var(--danger)] disabled:opacity-40"
                >
                  <Trash2 className="h-4 w-4" />
                </button>
              </div>
              );
            })}
            {decks.length === 0 ? <p className="px-4 py-6 text-center text-[12.5px] text-[var(--text-tertiary)]">No decks yet.</p> : null}
          </div>
        </aside>
        <section className="lg:col-span-8 space-y-3">
          <div className="ios-card flex flex-wrap items-center gap-2 p-3">
            <select value={sourceDoc} onChange={(e) => setSourceDoc(e.target.value)} disabled={docs.length === 0} aria-label="Select source PDF" className="rounded-full bg-[var(--bg-secondary)] px-3 py-1.5 text-[12.5px] font-semibold outline-none disabled:opacity-60">
              {docs.length === 0 ? <option value="">No ready PDFs</option> : docs.map((doc) => <option key={doc.id} value={doc.id}>{doc.title}</option>)}
            </select>
            <button onClick={() => void generate()} disabled={!deckId || !sourceDoc || generating} className="ios-btn-secondary rounded-full px-4 py-1.5 text-[12.5px] font-semibold disabled:opacity-40">
              {generating ? "Generating…" : "Generate cards"}
            </button>
          </div>
          {cards.length === 0 ? (
            <EmptyState icon={<BookOpenCheck className="h-6 w-6" />} title="No cards" description="Create a deck, pick a PDF, and generate cards." />
          ) : (
            <div className="space-y-3">
              {cards.map((card) => {
                const cid = String(card.id);
                const open = showBack[cid];
                return (
                  <div key={cid} className="ios-card p-4 space-y-3">
                    <button onClick={() => setShowBack((p) => ({ ...p, [cid]: !open }))} className="w-full text-left">
                      <p className="text-[14.5px] font-semibold">{String(card.front || "")}</p>
                      {open ? <p className="mt-2 whitespace-pre-wrap text-[13.5px] text-[var(--text-secondary)]">{String(card.back || "")}</p> : <p className="mt-1 text-[12px] text-[var(--accent)]">Show answer</p>}
                    </button>
                    {open ? (
                      <div className="flex flex-wrap gap-1.5 border-t border-[var(--separator)] pt-3">
                        {[0, 1, 2, 3, 4, 5].map((q) => (
                          <button key={q} disabled={reviewingCardId === cid} onClick={() => void review(cid, q)} className="rounded-full bg-[var(--bg-secondary)] px-2.5 py-1 text-[11.5px] font-semibold hover:bg-[var(--accent-soft)] disabled:opacity-40">
                            {q} {q < 3 ? "Again" : q < 5 ? "Good" : "Easy"}
                          </button>
                        ))}
                      </div>
                    ) : null}
                  </div>
                );
              })}
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
