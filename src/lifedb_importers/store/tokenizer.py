"""Zero-dependency bilingual (CJK + Latin/ASCII) tokenizer for SQLite FTS5.

Why this exists:
- SQLite FTS5's default `unicode61` tokenizer treats contiguous Chinese text
  without whitespace as a single giant token, yielding near-zero recall on
  Chinese substring/phrase queries.
- SQLite FTS5's `trigram` tokenizer cannot match 2-character Chinese terms
  (e.g. "咖啡", "房租", "体检") because trigrams require >= 3 characters.
- Emitting native ASCII/alphanumeric words alongside CJK overlapping bigrams
  (and single CJK characters for 1-char runs) lets FTS5 `unicode61` + BM25
  handle English, numbers, 2-char Chinese words, and long Chinese phrases with
  zero external dependencies.
"""

from __future__ import annotations

import re

_TOKEN_RE = re.compile(
    r"[A-Za-z0-9][A-Za-z0-9_.\-/]*|[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+"
)
_CJK_RE = re.compile(r"^[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+$")


def tokenize_for_fts(text: str) -> str:
    """Convert raw text into a whitespace-delimited token string for FTS5."""
    if not text:
        return ""
    tokens: list[str] = []
    for match in _TOKEN_RE.finditer(text):
        chunk = match.group(0)
        if _CJK_RE.match(chunk):
            n = len(chunk)
            if n == 1:
                tokens.append(chunk)
            else:
                # Overlapping CJK bigrams match 2-char words and longer phrases
                # while keeping index size compact and precision high.
                for i in range(n - 1):
                    tokens.append(chunk[i : i + 2])
        else:
            tokens.append(chunk.lower())
    return " ".join(tokens)


def build_fts_query(query: str, *, mode: str = "and") -> str:
    """Build a safe FTS5 MATCH expression from an arbitrary user query.

    Every token is double-quoted so punctuation (e.g. `-`, `:`, `/`, `.`) never
    triggers FTS5 syntax errors or column-filter injection.
    """
    raw_tokens = tokenize_for_fts(query).split()
    if not raw_tokens:
        return ""
    # Deduplicate while preserving order to keep MATCH queries compact
    deduped = list(dict.fromkeys(raw_tokens))
    quoted = ['"' + tok.replace('"', '""') + '"' for tok in deduped]
    joiner = " AND " if mode == "and" else " OR "
    return joiner.join(quoted)
