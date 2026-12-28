from __future__ import annotations

import re
from collections import Counter
from typing import Any

_MONEY_RE = re.compile(r"\$\s?\d[\d,]*(?:\.\d+)?(?:\s*(?:million|billion|thousand))?", re.I)
_PERCENT_RE = re.compile(r"\b\d+(?:\.\d+)?\s?%")
_DATE_RE = re.compile(
    r"\b(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2},\s+\d{4}\b"
    r"|\b(?:19|20)\d{2}\b",
)
_ENTITY_RE = re.compile(r"\b([A-Z][A-Za-z0-9&.-]+(?:\s+[A-Z][A-Za-z0-9&.-]+){0,3})\b")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")


def _sentences(text: str) -> list[str]:
    out: list[str] = []
    for block in re.split(r"\n{2,}", text or ""):
        cleaned = " ".join(block.split())
        if not cleaned:
            continue
        for sentence in _SENTENCE_SPLIT_RE.split(cleaned):
            sentence = sentence.strip()
            if len(sentence) >= 30:
                out.append(sentence)
    return out


_MAX_SCAN_CHARS = 200_000
_MAX_SUMMARY_SCAN_CHARS = 6_000


def build_insights(chunks: list[Any], *, title: str = "Document") -> dict[str, Any]:
    """Extractive summary, key numbers/dates/entities, and starter questions."""
    parts: list[str] = []
    total_chars = 0
    for chunk in chunks:
        content = getattr(chunk, "content", "") or ""
        if not content:
            continue
        remaining = _MAX_SCAN_CHARS - total_chars
        if remaining <= 0:
            break
        if len(content) > remaining:
            parts.append(content[:remaining])
            break
        parts.append(content)
        total_chars += len(content) + 2
    all_text = "\n\n".join(parts)
    sentences = _sentences(all_text[:_MAX_SUMMARY_SCAN_CHARS])
    if not sentences:
        summary = " ".join(all_text.split())[:600]
    else:
        summary_parts: list[str] = []
        total = 0
        for sentence in sentences:
            if len(sentence) > 320:
                sentence = sentence[:317].rstrip() + "…"
            summary_parts.append(sentence)
            total += len(sentence)
            if total >= 520 or len(summary_parts) >= 4:
                break
        summary = " ".join(summary_parts)
    money = list(dict.fromkeys(m.group(0) for m in _MONEY_RE.finditer(all_text)))[:12]
    percents = list(dict.fromkeys(m.group(0) for m in _PERCENT_RE.finditer(all_text)))[:12]
    dates = list(dict.fromkeys(m.group(0) for m in _DATE_RE.finditer(all_text)))[:15]
    entity_counts: Counter[str] = Counter()
    for match in _ENTITY_RE.finditer(all_text):
        phrase = match.group(1).strip()
        if len(phrase) < 3 or phrase.lower() in {"the", "this", "that", "these"}:
            continue
        entity_counts[phrase] += 1
    entities = [name for name, count in entity_counts.most_common(20) if count >= 2][:12]
    if not entities:
        entities = [name for name, _ in entity_counts.most_common(8)]

    section_titles: list[str] = []
    for chunk in chunks:
        section = getattr(chunk, "section_title", None)
        if section and section not in section_titles and len(section) <= 80:
            section_titles.append(section)
    questions: list[str] = []
    for section in section_titles[:4]:
        questions.append(f"What does the document say about {section}?")
    if money or percents:
        questions.append(f"What key figures are reported in {title}?")
    if dates:
        questions.append(f"What important dates and deadlines appear in {title}?")
    if len(questions) < 3:
        questions.append(f"Summarize the key points of {title}.")
        questions.append(f"What are the main takeaways from {title}?")
    return {
        "summary_text": summary.strip(),
        "insights_json": {
            "key_numbers": [*money, *percents],
            "dates": dates,
            "entities": entities,
        },
        "starter_questions": list(dict.fromkeys(questions))[:6],
    }
