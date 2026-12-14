"""Sanitized LifeDB v2 SQLite + FTS5 storage and read-only query engine.

Architecture:
- Four-table physical separation:
    1. records_life         : personal conversations, social exports, searchable summaries
    2. records_worklog      : coding/work agent logs isolated from personal life records
    3. metrics_health_daily : daily numeric health aggregates (steps, sleep, HR)
    4. finance_ledger       : structured personal payment transactions (amount in cents)
- Audit table:
    - ingestion_runs        : immutable log of importer + index reconciliation checks
- Full-text index:
    - records_life_fts      : FTS5 (unicode61 + BM25) over bilingual CJK-bigram + Latin tokens
- Strict read-only agent boundary:
    - open_readonly() opens SQLite via `file:<path>?mode=ro` URI AND sets
      `PRAGMA query_only = ON`. Agents can inspect and cite raw evidence,
      never mutate or delete personal history.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .tokenizer import build_fts_query, tokenize_for_fts

DEFAULT_WORKLOG_PLATFORMS: frozenset[str] = frozenset(
    {"worklog", "codex", "claude-code", "agent-log"}
)

_PSEUDO_PREFIX_RE = re.compile(
    r"^(?:user|assistant|human|ai|system)\s*[:：]\s*", re.IGNORECASE
)


@dataclass
class IndexReport:
    db_path: str
    shards_scanned: int
    rows_read: int
    records_life: int
    records_worklog: int
    metrics_health_daily: int
    finance_ledger: int
    fts_rows: int
    elapsed_ms: float
    checks: dict[str, bool]
    ok: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "db_path": self.db_path,
            "shards_scanned": self.shards_scanned,
            "rows_read": self.rows_read,
            "records_life": self.records_life,
            "records_worklog": self.records_worklog,
            "metrics_health_daily": self.metrics_health_daily,
            "finance_ledger": self.finance_ledger,
            "fts_rows": self.fts_rows,
            "elapsed_ms": round(self.elapsed_ms, 2),
            "checks": self.checks,
            "ok": self.ok,
        }


def clean_text(raw: str) -> str:
    if not raw:
        return ""
    return _PSEUDO_PREFIX_RE.sub("", raw.strip(), count=1).strip()


def _epoch_from_iso(ts_iso: str | None) -> int:
    if not ts_iso:
        return 0
    try:
        dt = datetime.fromisoformat(ts_iso.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp())
    except ValueError:
        return 0


def init_db(con: sqlite3.Connection) -> None:
    """Create the four-table LifeDB schema and FTS5 virtual table."""
    con.executescript(
        """
        PRAGMA journal_mode=WAL;
        PRAGMA synchronous=NORMAL;
        PRAGMA temp_store=MEMORY;

        CREATE TABLE IF NOT EXISTS ingestion_runs (
            run_id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_name TEXT NOT NULL,
            platform TEXT NOT NULL,
            source_path TEXT NOT NULL,
            run_ts TEXT NOT NULL,
            source_units INTEGER NOT NULL,
            units_seen INTEGER NOT NULL,
            items_seen INTEGER NOT NULL,
            items_skipped INTEGER NOT NULL,
            records_written INTEGER NOT NULL,
            ok INTEGER NOT NULL,
            report_json TEXT
        );

        CREATE TABLE IF NOT EXISTS records_life (
            stable_id TEXT PRIMARY KEY,
            platform TEXT NOT NULL,
            source TEXT NOT NULL,
            chat_id TEXT,
            chat_name TEXT,
            message_id TEXT,
            role TEXT,
            ts_epoch INTEGER NOT NULL DEFAULT 0,
            ts_iso TEXT,
            month TEXT,
            branch TEXT,
            raw_text TEXT NOT NULL,
            clean_text TEXT NOT NULL,
            is_empty INTEGER NOT NULL DEFAULT 0,
            meta_json TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_life_platform_ts
            ON records_life(platform, ts_epoch);
        CREATE INDEX IF NOT EXISTS idx_life_chat
            ON records_life(chat_name, ts_epoch);
        CREATE INDEX IF NOT EXISTS idx_life_month
            ON records_life(month);

        CREATE TABLE IF NOT EXISTS records_worklog (
            stable_id TEXT PRIMARY KEY,
            platform TEXT NOT NULL,
            source TEXT NOT NULL,
            session_id TEXT,
            session_title TEXT,
            role TEXT,
            ts_epoch INTEGER NOT NULL DEFAULT 0,
            ts_iso TEXT,
            month TEXT,
            clean_text TEXT NOT NULL,
            meta_json TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_work_platform_ts
            ON records_worklog(platform, ts_epoch);

        CREATE TABLE IF NOT EXISTS metrics_health_daily (
            date TEXT PRIMARY KEY,
            platform TEXT NOT NULL,
            steps INTEGER,
            calories REAL,
            distance_m REAL,
            sleep_min INTEGER,
            hr_avg REAL,
            hr_min REAL,
            hr_max REAL,
            samples_count INTEGER NOT NULL DEFAULT 1,
            meta_json TEXT
        );

        CREATE TABLE IF NOT EXISTS finance_ledger (
            stable_id TEXT PRIMARY KEY,
            platform TEXT NOT NULL,
            ts_epoch INTEGER NOT NULL DEFAULT 0,
            ts_iso TEXT,
            month TEXT,
            direction TEXT NOT NULL,
            amount_cents INTEGER NOT NULL,
            currency TEXT NOT NULL DEFAULT 'CNY',
            counterparty TEXT,
            category TEXT,
            status TEXT,
            note TEXT,
            meta_json TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_finance_month
            ON finance_ledger(month, ts_epoch);
        CREATE INDEX IF NOT EXISTS idx_finance_counterparty
            ON finance_ledger(counterparty);

        CREATE VIRTUAL TABLE IF NOT EXISTS records_life_fts USING fts5(
            stable_id UNINDEXED,
            platform UNINDEXED,
            chat_name_tok,
            body_tok,
            tokenize='unicode61'
        );
        """
    )
    con.commit()


def open_readonly(db_path: Path | str) -> sqlite3.Connection:
    """Open a LifeDB SQLite file with hard read-only guarantees."""
    resolved = Path(db_path).resolve()
    if not resolved.exists():
        raise FileNotFoundError(f"LifeDB database not found: {resolved}")
    uri = f"{resolved.as_uri()}?mode=ro"
    con = sqlite3.connect(uri, uri=True)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA query_only = ON")
    return con


def index_workspace(
    out_root: Path | str,
    db_path: Path | str | None = None,
    *,
    worklog_platforms: frozenset[str] = DEFAULT_WORKLOG_PLATFORMS,
    rebuild: bool = True,
) -> IndexReport:
    """Build or update SQLite + FTS5 index from canonical JSONL shards.

    Reads `<out_root>/data/<platform>/*.jsonl` and `<out_root>/reports/*.json`.
    Enforces count reconciliation between unique JSONL records read and rows
    persisted across `records_life` + `records_worklog`.
    """
    t0 = time.perf_counter()
    root = Path(out_root)
    data_dir = root / "data"
    reports_dir = root / "reports"
    target = Path(db_path) if db_path else (root / "life.db")
    target.parent.mkdir(parents=True, exist_ok=True)

    tmp_path = target.with_name(target.name + ".building")
    if rebuild:
        for p in (tmp_path, Path(str(tmp_path) + "-wal"), Path(str(tmp_path) + "-shm")):
            if p.exists():
                p.unlink()
        work_db = tmp_path
    else:
        work_db = target

    con = sqlite3.connect(work_db)
    init_db(con)

    shards = sorted(data_dir.rglob("*.jsonl")) if data_dir.exists() else []
    rows_read = 0
    seen_ids: set[str] = set()
    life_batch: list[tuple] = []
    work_batch: list[tuple] = []
    health_batch: list[tuple] = []
    finance_batch: list[tuple] = []

    for shard in shards:
        with shard.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                rec = json.loads(line)
                rows_read += 1
                sid = str(rec["id"])
                seen_ids.add(sid)
                platform = str(rec.get("platform") or "")
                source = str(rec.get("source") or "")
                conv_id = str(rec.get("conversation_id") or "")
                conv_title = rec.get("conversation_title")
                msg_id = str(rec.get("message_id") or "")
                role = str(rec.get("role") or "unknown")
                raw_text = str(rec.get("text") or "")
                cleaned = clean_text(raw_text)
                ts_iso = rec.get("created_at")
                ts_epoch = _epoch_from_iso(ts_iso)
                month = str(rec.get("month") or "unknown")
                branch = rec.get("branch")
                meta = rec.get("meta")
                meta_json = json.dumps(meta, ensure_ascii=False, sort_keys=True) if meta is not None else None

                if platform in worklog_platforms:
                    work_batch.append(
                        (
                            sid,
                            platform,
                            source,
                            conv_id,
                            conv_title,
                            role,
                            ts_epoch,
                            ts_iso,
                            month,
                            cleaned,
                            meta_json,
                        )
                    )
                    continue

                life_batch.append(
                    (
                        sid,
                        platform,
                        source,
                        conv_id,
                        conv_title,
                        msg_id,
                        role,
                        ts_epoch,
                        ts_iso,
                        month,
                        branch,
                        raw_text,
                        cleaned,
                        1 if not cleaned else 0,
                        meta_json,
                    )
                )

                if isinstance(meta, dict) and meta.get("record_type") == "health_daily":
                    health_batch.append(
                        (
                            str(meta.get("date") or (ts_iso or "")[:10]),
                            platform,
                            meta.get("steps"),
                            meta.get("calories"),
                            meta.get("distance_m"),
                            meta.get("sleep_min"),
                            meta.get("hr_avg"),
                            meta.get("hr_min"),
                            meta.get("hr_max"),
                            int(meta.get("samples_count") or 1),
                            meta_json,
                        )
                    )
                elif isinstance(meta, dict) and meta.get("record_type") == "finance_tx":
                    finance_batch.append(
                        (
                            sid,
                            platform,
                            ts_epoch,
                            ts_iso,
                            month,
                            str(meta.get("direction") or "expense"),
                            int(meta.get("amount_cents") or 0),
                            str(meta.get("currency") or "CNY"),
                            meta.get("counterparty"),
                            meta.get("category"),
                            meta.get("status"),
                            meta.get("note"),
                            meta_json,
                        )
                    )

    if life_batch:
        con.executemany(
            """INSERT OR REPLACE INTO records_life
               (stable_id, platform, source, chat_id, chat_name, message_id,
                role, ts_epoch, ts_iso, month, branch, raw_text, clean_text,
                is_empty, meta_json)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            life_batch,
        )
    if work_batch:
        con.executemany(
            """INSERT OR REPLACE INTO records_worklog
               (stable_id, platform, source, session_id, session_title, role,
                ts_epoch, ts_iso, month, clean_text, meta_json)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            work_batch,
        )
    if health_batch:
        con.executemany(
            """INSERT OR REPLACE INTO metrics_health_daily
               (date, platform, steps, calories, distance_m, sleep_min,
                hr_avg, hr_min, hr_max, samples_count, meta_json)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            health_batch,
        )
    if finance_batch:
        con.executemany(
            """INSERT OR REPLACE INTO finance_ledger
               (stable_id, platform, ts_epoch, ts_iso, month, direction,
                amount_cents, currency, counterparty, category, status,
                note, meta_json)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            finance_batch,
        )

    # Rebuild FTS5 table cleanly over bilingual tokenized text
    con.execute("DELETE FROM records_life_fts")
    fts_rows_data = [
        (
            r[0],
            r[1],
            tokenize_for_fts(r[2] or ""),
            tokenize_for_fts(r[3] or ""),
        )
        for r in con.execute(
            "SELECT stable_id, platform, chat_name, clean_text "
            "FROM records_life WHERE is_empty = 0"
        ).fetchall()
    ]
    if fts_rows_data:
        con.executemany(
            "INSERT INTO records_life_fts (stable_id, platform, chat_name_tok, body_tok) "
            "VALUES (?,?,?,?)",
            fts_rows_data,
        )

    # Record importer reports into ingestion_runs audit log
    run_ts = datetime.now(timezone.utc).isoformat(timespec="seconds")
    reports_all_ok = True
    if reports_dir.exists():
        for rp in sorted(reports_dir.glob("*.json")):
            if rp.name == "index.json":
                continue
            try:
                rep = json.loads(rp.read_text(encoding="utf-8"))
            except Exception:
                reports_all_ok = False
                continue
            if not isinstance(rep, dict) or "ok" not in rep:
                continue
            if not rep.get("ok"):
                reports_all_ok = False
            con.execute(
                """INSERT INTO ingestion_runs
                   (source_name, platform, source_path, run_ts, source_units,
                    units_seen, items_seen, items_skipped, records_written,
                    ok, report_json)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    str(rep.get("importer") or rp.stem),
                    str(rep.get("platform") or ""),
                    str(rp),
                    run_ts,
                    int(rep.get("source_units") or 0),
                    int(rep.get("units_seen") or 0),
                    int(rep.get("items_seen") or 0),
                    int(rep.get("items_skipped") or 0),
                    int(rep.get("records_written") or 0),
                    1 if rep.get("ok") else 0,
                    json.dumps(rep, ensure_ascii=False),
                ),
            )

    n_life = con.execute("SELECT COUNT(*) FROM records_life").fetchone()[0]
    n_work = con.execute("SELECT COUNT(*) FROM records_worklog").fetchone()[0]
    n_health = con.execute("SELECT COUNT(*) FROM metrics_health_daily").fetchone()[0]
    n_finance = con.execute("SELECT COUNT(*) FROM finance_ledger").fetchone()[0]
    n_fts = con.execute("SELECT COUNT(*) FROM records_life_fts").fetchone()[0]
    n_non_empty = con.execute(
        "SELECT COUNT(*) FROM records_life WHERE is_empty = 0"
    ).fetchone()[0]

    checks = {
        "unique_records_accounted": len(seen_ids) == (n_life + n_work),
        "fts_matches_non_empty": n_fts == n_non_empty,
        "importer_reports_ok": reports_all_ok,
    }
    ok = all(checks.values())

    con.execute(
        """INSERT INTO ingestion_runs
           (source_name, platform, source_path, run_ts, source_units,
            units_seen, items_seen, items_skipped, records_written, ok, report_json)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (
            "lifedb-index",
            "all",
            str(data_dir),
            run_ts,
            len(shards),
            len(shards),
            rows_read,
            rows_read - len(seen_ids),
            n_life + n_work,
            1 if ok else 0,
            json.dumps(checks, ensure_ascii=False),
        ),
    )
    con.commit()
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    con.close()

    if rebuild:
        for suffix in ("-wal", "-shm"):
            old_s = Path(str(target) + suffix)
            if old_s.exists():
                old_s.unlink()
            tmp_s = Path(str(tmp_path) + suffix)
            if tmp_s.exists():
                tmp_s.unlink()
        os.replace(tmp_path, target)

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    report = IndexReport(
        db_path=str(target),
        shards_scanned=len(shards),
        rows_read=rows_read,
        records_life=n_life,
        records_worklog=n_work,
        metrics_health_daily=n_health,
        finance_ledger=n_finance,
        fts_rows=n_fts,
        elapsed_ms=elapsed_ms,
        checks=checks,
        ok=ok,
    )
    reports_dir.mkdir(parents=True, exist_ok=True)
    (reports_dir / "index.json").write_text(
        json.dumps(report.to_dict(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return report


def search_memories(
    db_path: Path | str,
    query: str,
    *,
    platform: str = "",
    date_from: str = "",
    date_to: str = "",
    limit: int = 20,
) -> list[dict[str, Any]]:
    """BM25-ranked bilingual FTS5 search over `records_life` (strict read-only)."""
    q = (query or "").strip()
    if not q:
        return []
    limit = max(1, min(int(limit), 100))
    con = open_readonly(db_path)
    try:
        rows = _run_fts(con, q, mode="and", platform=platform, date_from=date_from, date_to=date_to, limit=limit)
        if not rows:
            # Relax to OR for multi-term natural language queries when strict AND has 0 hits
            rows = _run_fts(con, q, mode="or", platform=platform, date_from=date_from, date_to=date_to, limit=limit)
        if not rows:
            rows = _run_like_fallback(con, q, platform=platform, date_from=date_from, date_to=date_to, limit=limit)
        return rows
    finally:
        con.close()


def _run_fts(
    con: sqlite3.Connection,
    query: str,
    *,
    mode: str,
    platform: str,
    date_from: str,
    date_to: str,
    limit: int,
) -> list[dict[str, Any]]:
    expr = build_fts_query(query, mode=mode)
    if not expr:
        return []
    sql = """
        SELECT
            r.stable_id,
            r.platform,
            r.chat_name,
            r.role,
            r.ts_iso,
            substr(r.clean_text, 1, 280) AS snippet,
            round(-bm25(records_life_fts, 1.0, 2.0, 1.0, 1.0), 4) AS score
        FROM records_life_fts
        JOIN records_life r ON r.stable_id = records_life_fts.stable_id
        WHERE records_life_fts MATCH ?
    """
    params: list[Any] = [expr]
    if platform:
        sql += " AND r.platform = ?"
        params.append(platform)
    if date_from:
        sql += " AND r.ts_iso >= ?"
        params.append(date_from)
    if date_to:
        sql += " AND r.ts_iso <= ?"
        params.append(date_to + "T23:59:59+99:99")
    sql += " ORDER BY bm25(records_life_fts, 1.0, 2.0, 1.0, 1.0) ASC, r.ts_epoch DESC LIMIT ?"
    params.append(limit)
    try:
        return [dict(r) for r in con.execute(sql, params).fetchall()]
    except sqlite3.OperationalError:
        return []


def _run_like_fallback(
    con: sqlite3.Connection,
    query: str,
    *,
    platform: str,
    date_from: str,
    date_to: str,
    limit: int,
) -> list[dict[str, Any]]:
    sql = """
        SELECT
            stable_id, platform, chat_name, role, ts_iso,
            substr(clean_text, 1, 280) AS snippet,
            0.0 AS score
        FROM records_life
        WHERE is_empty = 0 AND (clean_text LIKE ? OR chat_name LIKE ?)
    """
    like = f"%{query}%"
    params: list[Any] = [like, like]
    if platform:
        sql += " AND platform = ?"
        params.append(platform)
    if date_from:
        sql += " AND ts_iso >= ?"
        params.append(date_from)
    if date_to:
        sql += " AND ts_iso <= ?"
        params.append(date_to + "T23:59:59+99:99")
    sql += " ORDER BY ts_epoch DESC LIMIT ?"
    params.append(limit)
    return [dict(r) for r in con.execute(sql, params).fetchall()]


def lookup_person(
    db_path: Path | str,
    name_or_alias: str,
    *,
    limit: int = 15,
    context_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Find cross-platform interactions and optional local note mentions for a person."""
    q = (name_or_alias or "").strip()
    if not q:
        raise ValueError("name_or_alias is required")
    limit = max(1, min(int(limit), 50))
    notes: list[dict[str, str]] = []
    if context_dir:
        cdir = Path(context_dir)
        if cdir.exists():
            for md in sorted(cdir.rglob("*.md")):
                txt = md.read_text(encoding="utf-8", errors="replace")
                if q.lower() in txt.lower() or q.lower() in md.stem.lower():
                    idx = txt.lower().find(q.lower())
                    start = max(0, idx - 100) if idx >= 0 else 0
                    snippet = txt[start : start + 320].replace("\n", " ")
                    notes.append({"file": str(md.relative_to(cdir)), "snippet": snippet})
    con = open_readonly(db_path)
    try:
        rows = [
            dict(r)
            for r in con.execute(
                """SELECT stable_id, platform, chat_name, role, ts_iso,
                          substr(clean_text, 1, 220) AS text
                   FROM records_life
                   WHERE (chat_name LIKE ? OR clean_text LIKE ?) AND is_empty = 0
                   ORDER BY ts_epoch DESC LIMIT ?""",
                (f"%{q}%", f"%{q}%", limit),
            ).fetchall()
        ]
    finally:
        con.close()
    return {
        "query": q,
        "note_mentions": notes,
        "db_recent_interactions": rows,
    }


def query_structured_facts(db_path: Path | str, domain: str = "overview") -> Any:
    """Return verified SQL aggregates without LLM arithmetic."""
    d = (domain or "overview").strip().lower()
    con = open_readonly(db_path)
    try:
        if d == "overview":
            tables = {
                "records_life": con.execute("SELECT COUNT(*) FROM records_life").fetchone()[0],
                "records_worklog": con.execute("SELECT COUNT(*) FROM records_worklog").fetchone()[0],
                "metrics_health_daily": con.execute("SELECT COUNT(*) FROM metrics_health_daily").fetchone()[0],
                "finance_ledger": con.execute("SELECT COUNT(*) FROM finance_ledger").fetchone()[0],
                "records_life_fts": con.execute("SELECT COUNT(*) FROM records_life_fts").fetchone()[0],
            }
            platforms = [
                dict(r)
                for r in con.execute(
                    """SELECT platform, COUNT(*) AS rows,
                              MIN(ts_iso) AS first_ts, MAX(ts_iso) AS last_ts
                       FROM records_life GROUP BY platform ORDER BY rows DESC"""
                ).fetchall()
            ]
            return {"tables": tables, "platforms": platforms}
        if d == "platforms":
            return [
                dict(r)
                for r in con.execute(
                    """SELECT platform, COUNT(*) AS rows,
                              MIN(ts_iso) AS first_ts, MAX(ts_iso) AS last_ts
                       FROM records_life GROUP BY platform ORDER BY rows DESC"""
                ).fetchall()
            ]
        if d == "top_contacts":
            return [
                dict(r)
                for r in con.execute(
                    """SELECT platform, chat_name, COUNT(*) AS msgs,
                              MIN(ts_iso) AS first_ts, MAX(ts_iso) AS last_ts
                       FROM records_life
                       WHERE chat_name IS NOT NULL AND chat_name != ''
                       GROUP BY platform, chat_name
                       ORDER BY msgs DESC LIMIT 30"""
                ).fetchall()
            ]
        if d == "health":
            return [
                dict(r)
                for r in con.execute(
                    """SELECT date, platform, steps, calories, distance_m,
                              sleep_min, hr_avg, hr_min, hr_max, samples_count
                       FROM metrics_health_daily ORDER BY date DESC LIMIT 60"""
                ).fetchall()
            ]
        if d == "finance":
            summary = [
                dict(r)
                for r in con.execute(
                    """SELECT month, direction, currency,
                              COUNT(*) AS tx_count,
                              ROUND(SUM(amount_cents) / 100.0, 2) AS total_amount
                       FROM finance_ledger
                       GROUP BY month, direction, currency
                       ORDER BY month DESC, direction"""
                ).fetchall()
            ]
            recent = [
                dict(r)
                for r in con.execute(
                    """SELECT stable_id, ts_iso, direction,
                              ROUND(amount_cents / 100.0, 2) AS amount,
                              currency, counterparty, category, status
                       FROM finance_ledger ORDER BY ts_epoch DESC LIMIT 20"""
                ).fetchall()
            ]
            return {"monthly_summary": summary, "recent_transactions": recent}
        if d == "runs":
            return [
                dict(r)
                for r in con.execute(
                    """SELECT run_id, source_name, platform, run_ts,
                              source_units, units_seen, items_seen,
                              items_skipped, records_written, ok
                       FROM ingestion_runs ORDER BY run_id DESC LIMIT 30"""
                ).fetchall()
            ]
        raise ValueError(
            f"unknown domain '{domain}' (expected overview|platforms|top_contacts|health|finance|runs)"
        )
    finally:
        con.close()


def fetch_raw_evidence(db_path: Path | str, stable_id: str) -> dict[str, Any] | None:
    """Fetch exact verbatim primary record by stable_id across all primary tables."""
    sid = (stable_id or "").strip()
    if not sid:
        return None
    con = open_readonly(db_path)
    try:
        for table in ("records_life", "records_worklog", "finance_ledger"):
            row = con.execute(
                f"SELECT * FROM {table} WHERE stable_id = ?", (sid,)
            ).fetchone()
            if row:
                data = dict(row)
                data["_table"] = table
                return data
        return None
    finally:
        con.close()


def verify_integrity(db_path: Path | str) -> dict[str, Any]:
    """Inspect latest reconciliation runs and FTS/table count parity."""
    con = open_readonly(db_path)
    try:
        n_life_non_empty = con.execute(
            "SELECT COUNT(*) FROM records_life WHERE is_empty = 0"
        ).fetchone()[0]
        n_fts = con.execute("SELECT COUNT(*) FROM records_life_fts").fetchone()[0]
        failed_runs = [
            dict(r)
            for r in con.execute(
                """SELECT run_id, source_name, platform, run_ts,
                          source_units, units_seen, items_seen,
                          items_skipped, records_written, ok
                   FROM ingestion_runs WHERE ok = 0 ORDER BY run_id DESC"""
            ).fetchall()
        ]
        total_runs = con.execute("SELECT COUNT(*) FROM ingestion_runs").fetchone()[0]
        checks = {
            "fts_parity": n_life_non_empty == n_fts,
            "zero_failed_runs": len(failed_runs) == 0,
        }
        return {
            "ok": all(checks.values()),
            "checks": checks,
            "total_runs": total_runs,
            "records_life_non_empty": n_life_non_empty,
            "records_life_fts": n_fts,
            "failed_runs": failed_runs,
        }
    finally:
        con.close()
