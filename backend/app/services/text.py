from __future__ import annotations

import re
from functools import lru_cache

_CJK_CHAR_CLASS = r"\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\u3040-\u30ff\uac00-\ud7af"
_TOKEN_CHAR = rf"[^\W_{_CJK_CHAR_CLASS}]"
_CJK_RUN = rf"[{_CJK_CHAR_CLASS}]+"
_CJK_RUN_RE = re.compile(rf"^{_CJK_RUN}$")
_WORD_RE = re.compile(rf"{_CJK_RUN}|{_TOKEN_CHAR}+(?:['’\-]{_TOKEN_CHAR}+)*")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(\[])|(?<=[.!?])\n+|\n{2,}")

STOPWORDS = {
    "a", "about", "above", "after", "again", "against", "all", "am", "an", "and", "any", "are",
    "aren't", "as", "at", "be", "because", "been", "before", "being", "below", "between", "both",
    "but", "by", "can", "can't", "cannot", "could", "couldn't", "did", "didn't", "do", "does",
    "doesn't", "doing", "don't", "down", "during", "each", "few", "for", "from", "further", "had",
    "hadn't", "has", "hasn't", "have", "haven't", "having", "he", "he'd", "he'll", "he's", "her",
    "here", "here's", "hers", "herself", "him", "himself", "his", "how", "how's", "i", "i'd",
    "i'll", "i'm", "i've", "if", "in", "into", "is", "isn't", "it", "it's", "its", "itself", "let's",
    "me", "more", "most", "mustn't", "my", "myself", "no", "nor", "not", "of", "off", "on", "once",
    "only", "or", "other", "ought", "our", "ours", "ourselves", "out", "over", "own", "same",
    "shan't", "she", "she'd", "she'll", "she's", "should", "shouldn't", "so", "some", "such",
    "than", "that", "that's", "the", "their", "theirs", "them", "themselves", "then", "there",
    "there's", "these", "they", "they'd", "they'll", "they're", "they've", "this", "those",
    "through", "to", "too", "under", "until", "up", "very", "was", "wasn't", "we", "we'd", "we'll",
    "we're", "we've", "were", "weren't", "what", "what's", "when", "when's", "where", "where's",
    "which", "while", "who", "who's", "whom", "why", "why's", "with", "won't", "would", "wouldn't",
    "you", "you'd", "you'll", "you're", "you've", "your", "yours", "yourself", "yourselves",
    "please", "tell", "give", "show", "according", "based", "document", "documents", "pdf", "pdfs",
    "paper", "papers", "file", "files", "selected", "mention", "mentioned", "say", "says", "said",
}

_INTENT_WORDS = {
    "summarize", "summary", "overview", "key", "points", "main", "idea", "ideas", "tl;dr", "brief",
    "explain", "compare", "comparison", "versus", "vs", "difference", "differences", "contrast",
    "across", "both", "similarities", "similarity", "common", "what", "which", "who", "when",
    "where", "why", "how", "list", "find", "extract", "details", "detail", "outline", "takeaways",
    "findings", "document", "documents", "selected", "these", "those", "between", "each", "give",
    "quick", "short", "general",
}


@lru_cache(maxsize=8192)
def stem(word: str) -> str:
    """A small, dependency-free stemmer good enough for search normalization."""
    w = word.lower()
    if len(w) <= 3:
        return w
    if w.endswith("'s") or w.endswith("’s"):
        w = w[:-2]
    if len(w) <= 3:
        return w
    if w.endswith("ies") and len(w) > 4:
        w = w[:-3] + "y"
    elif w.endswith("sses"):
        w = w[:-2]
    elif w.endswith("ing") and len(w) > 5:
        base = w[:-3]
        if len(base) >= 3 and base[-1] == base[-2] and base[-1] not in "lsz":
            base = base[:-1]
        w = base
    elif w.endswith("ed") and len(w) > 4:
        base = w[:-2]
        if len(base) >= 3 and base[-1] == base[-2] and base[-1] not in "lsz":
            base = base[:-1]
        w = base
    elif w.endswith("es") and len(w) > 4 and w[-3] in "sxz":
        w = w[:-2]
    elif w.endswith("s") and not w.endswith(("ss", "us", "is")) and len(w) > 3:
        w = w[:-1]
    # Fold a trailing silent "e" so price / pricing / priced converge to the same stem.
    if len(w) >= 4 and w.endswith("e") and not w.endswith(("ee", "ie", "oe", "ye")):
        w = w[:-1]
    return w


def tokenize(text: str, *, keep_stopwords: bool = False, do_stem: bool = True) -> list[str]:
    tokens: list[str] = []
    for match in _WORD_RE.finditer(text or ""):
        word = match.group(0).lower()
        if "’" in word:
            word = word.replace("’", "'")
        if _CJK_RUN_RE.match(word):
            # Emit overlapping bigrams for CJK runs (unigram for single-character tokens).
            if len(word) == 1:
                tokens.append(word)
            else:
                tokens.extend(word[i : i + 2] for i in range(len(word) - 1))
            continue
        if not keep_stopwords and word in STOPWORDS:
            continue
        if len(word) == 1 and not word.isdigit() and word not in {"a", "i"}:
            continue
        tokens.append(stem(word) if do_stem else word)
    return tokens


_QUARTER_ALIASES = {"q1": "first", "q2": "second", "q3": "third", "q4": "fourth"}


def _expand_quarters(tokens: set[str]) -> set[str]:
    """Let "Q3" match prose that says "third quarter" (and vice versa for Q4, etc.)."""
    expanded = set(tokens)
    for token in tokens:
        alias = _QUARTER_ALIASES.get(token)
        if alias:
            expanded.add(alias)
    return expanded


def content_terms(text: str) -> set[str]:
    """Normalized content terms used for overlap/evidence checks."""
    return _expand_quarters(set(tokenize(text)))


_INTENT_STEMS = {stem(w) for w in _INTENT_WORDS} | _INTENT_WORDS

_QUESTION_OPENERS = {
    "what", "how", "why", "when", "where", "who", "which", "whose", "whom", "can", "could",
    "does", "do", "did", "is", "are", "was", "were", "will", "would", "should", "shall", "has",
    "have", "had", "tell", "give", "show", "list", "find", "explain", "summarize", "summarise",
    "compare", "contrast", "describe", "provide", "please", "according", "based", "in", "on",
}


def query_terms(query: str) -> set[str]:
    """Content terms for a query, excluding intent words and stopwords.

    An empty set means the query is purely a meta-instruction (e.g. "Summarize the selected
    documents"), which retrieval handles with document-coverage sampling.
    """
    raw_tokens = tokenize(query, do_stem=False)
    terms: set[str] = set()
    for raw in raw_tokens:
        if raw in STOPWORDS or raw in _INTENT_WORDS:
            continue
        stemmed = stem(raw)
        if stemmed in _INTENT_STEMS:
            continue
        terms.add(stemmed)
    return _expand_quarters(terms)


def proper_query_terms(query: str) -> set[str]:
    """Query words that look like names or codes because they are capitalized mid-sentence.

    Sentence-initial capitalization is ignored when the first word is a typical question
    opener ("What", "Compare", …). These terms help the local composer avoid treating an
    incidental mention of a company or product name as a full answer.
    """
    raw = (query or "").strip()
    if not raw:
        return set()
    proper: set[str] = set()
    for index, match in enumerate(_WORD_RE.finditer(raw)):
        word = match.group(0)
        if not word[0].isupper():
            continue
        if index == 0 and word.lower() in _QUESTION_OPENERS:
            continue
        proper.update(tokenize(word))
    return _expand_quarters(proper)


def split_sentences(text: str) -> list[str]:
    cleaned = re.sub(r"[ \t]+", " ", text or "").strip()
    if not cleaned:
        return []
    parts = [p.strip() for p in _SENTENCE_SPLIT_RE.split(cleaned) if p and p.strip()]
    result: list[str] = []
    for part in parts:
        # Split very long "sentences" (e.g. OCR lines without punctuation) at ~320 chars.
        if len(part) <= 420:
            result.append(part)
            continue
        chunk = []
        length = 0
        for word in part.split():
            chunk.append(word)
            length += len(word) + 1
            if length >= 300:
                result.append(" ".join(chunk))
                chunk, length = [], 0
        if chunk:
            result.append(" ".join(chunk))
    return result


def truncate(text: str, limit: int = 260) -> str:
    text = " ".join((text or "").split())
    if len(text) <= limit:
        return text
    cut = text[:limit]
    last_space = cut.rfind(" ")
    if last_space > limit * 0.6:
        cut = cut[:last_space]
    return cut.rstrip(" ,;:-") + "…"


def count_tokens(text: str) -> int:
    # Approximate token count (~4 chars per token) without a tokenizer dependency.
    return max(1, int(len(text or "") / 4) + len((text or "").split()) // 6)
