"""LifeDB local-first SQLite + FTS5 storage and read-only retrieval layer."""

from .db import (
    DEFAULT_WORKLOG_PLATFORMS,
    IndexReport,
    fetch_raw_evidence,
    index_workspace,
    init_db,
    lookup_person,
    open_readonly,
    query_structured_facts,
    search_memories,
    verify_integrity,
)
from .tokenizer import build_fts_query, tokenize_for_fts

__all__ = [
    "DEFAULT_WORKLOG_PLATFORMS",
    "IndexReport",
    "build_fts_query",
    "fetch_raw_evidence",
    "index_workspace",
    "init_db",
    "lookup_person",
    "open_readonly",
    "query_structured_facts",
    "search_memories",
    "tokenize_for_fts",
    "verify_integrity",
]
