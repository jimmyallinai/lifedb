# LifeDB

[![CI](https://github.com/jimmyallinai/lifedb/actions/workflows/ci.yml/badge.svg)](https://github.com/jimmyallinai/lifedb/actions/workflows/ci.yml)

**Local-first personal context layer: ingest your full life data with three-count integrity reconciliation and expose it read-only to AI agents via SQLite FTS5 + MCP.**

> Your chats, AI conversations, health metrics, and payment ledgers belong on your disk—normalized, count-verified, and exposed **read-only** so any AI agent can query verbatim evidence without ever overwriting or deleting your history.

- **Zero runtime dependencies** (Python 3.10+ standard library + SQLite FTS5).
- **Three-count integrity reconciliation**: every import and index run verifies `source_units == units_seen` and `items_seen == records_written + items_skipped`. Any drift exits `1` loudly.
- **Four-table physical separation**: `records_life`, `records_worklog`, `metrics_health_daily`, and `finance_ledger` stay cleanly separated so coding logs never pollute personal memory search and financial amounts stay in exact integer cents.
- **Hard read-only agent boundary**: `lifedb mcp` opens SQLite with `?mode=ro` + `PRAGMA query_only = ON` and exposes **zero write/delete tools**.

---

## Architecture

```mermaid
flowchart LR
    subgraph Sources["Multi-Platform Personal Exports"]
        S1["ChatGPT / Doubao"]
        S2["WeChat / QQNT"]
        S3["Xiaomi Health CSV"]
        S4["WeChat Pay CSV"]
        S5["Generic JSON/CSV"]
    end

    subgraph Pipeline["Ingest & Reconcile (auth -> pull -> normalize)"]
        P1["Three-Count Reconciliation<br/>(exit 1 on drift)"]
        P2["Monthly Canonical Shards<br/>data/platform/YYYY-MM.jsonl"]
    end

    subgraph Store["SQLite + Bilingual FTS5 (life.db)"]
        T1["records_life + FTS5<br/>(CJK bigrams + Latin BM25)"]
        T2["records_worklog<br/>(isolated agent logs)"]
        T3["metrics_health_daily"]
        T4["finance_ledger<br/>(integer cents)"]
        T5["ingestion_runs audit log"]
    end

    subgraph MCP["Stateless Read-Only MCP (?mode=ro + query_only=ON)"]
        M1["search_memories"]
        M2["lookup_person"]
        M3["query_structured_facts"]
        M4["fetch_raw_evidence"]
        M5["verify_integrity"]
    end

    Sources --> P1 --> P2 --> Store --> MCP --> C["Claude Code / Antigravity / Cursor"]
```

---

## How LifeDB Differs from Agent Memory Layers

Most memory projects focus on **extracting and mutating agent conversation state**. LifeDB solves a different layer: **complete personal data ownership + auditability + read-only context serving**.

| Project | Primary Focus | Data Scope | Agent Write Access | Integrity Guarantee | Runtime Deps |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Mem0** | Agent memory extraction layer | Agent chat turns | Read / Write / Delete | Best-effort extraction | Vector DB + LLM API |
| **Basic Memory** | Local-first Markdown knowledge graph + MCP | Agent-authored Markdown notes | Read / Write | File-level sync | Python + SQLite + MCP SDK |
| **mcp-memory-service** | Semantic memory store + dashboard | Agent memories | Read / Write / Delete | Best-effort | SQLite + ONNX runtime |
| **Letta** | Stateful agent self-editing memory | Agent core/archival blocks | Self-editing Read / Write | Agent-managed | Server + DB + LLM |
| **LifeDB** | **Personal full-history context layer** | **Multi-platform exports (Chat, AI, Health, Finance)** | **Strict Read-Only (`?mode=ro`)** | **Three-count reconciliation (`exit 1` on drift)** | **Zero (Python stdlib + SQLite3)** |

---

## 1-Minute Quickstart (Synthetic End-to-End Demo)

```bash
git clone https://github.com/jimmyallinai/lifedb.git
cd lifedb
pip install -e .

# 1. Generate synthetic multi-platform data -> import -> reconcile -> index -> live read-only MCP queries
lifedb demo --out ./lifedb-demo

# 2. Verify reconciliation integrity (exit 0 when clean)
lifedb verify --out ./lifedb-demo

# 3. Verify drift detection fails loudly (exit 1 on missing/extra row)
lifedb verify --out ./lifedb-demo --inject-drift

# 4. Run CLI read-only search & structured SQL facts
lifedb search "羽毛球" --db ./lifedb-demo/life.db
lifedb stats --db ./lifedb-demo/life.db --domain finance
lifedb stats --db ./lifedb-demo/life.db --domain health
```

---

## Supported Importers

Run `lifedb list` to inspect all ready and planned importers:

| Importer | Platform | Input Format | Notes |
| :--- | :--- | :--- | :--- |
| `chatgpt-export` | `chatgpt` | Official `.zip` / `conversations.json` | Tree walk from `current_node`, separates offshoot branches |
| `doubao-file` | `doubao` | `.jsonl` / `.json` | Offline export format |
| `wechat-export` | `wechat` | Exported `.jsonl` / `.json` / `.csv` | Format-only (decryption out of scope); explicit wash-gate skip counts |
| `qqnt-export` | `qqnt` | `.json` / `.jsonl` / `.txt` | Supports structured QQNT JSON and standard QQ text blocks |
| `xiaomi-health` | `xiaomi_health` | Daily CSV or `Uid,Sid,Key,Time,Value` CSV(`.gz`) | Populates canonical JSONL + `metrics_health_daily` |
| `wechat-pay` | `wechat_pay` | Official WeChat Pay `.csv` bill export | Skips preamble header, exact integer `amount_cents` -> `finance_ledger` |
| `generic-file` | *(from mapping)* | Any `.json` / `.jsonl` / `.csv` + mapping JSON | Covers long-tail exports without writing Python |

Import any file and rebuild the index in two commands:

```bash
lifedb import wechat-pay --source ./bill.csv --out ./my-lifedb
lifedb import xiaomi-health --source ./health.csv --out ./my-lifedb
lifedb index --out ./my-lifedb
```

---

## Reproducible Bilingual Retrieval Benchmark

Standard SQLite FTS5 (`unicode61`) treats unspaced Chinese text as single giant tokens, causing low recall on Chinese queries; `trigram` cannot match 2-character Chinese words (e.g. `咖啡`, `房租`, `体检`). LifeDB uses a zero-dependency **CJK overlapping-bigram + native Latin/numeric tokenizer** backed by SQLite FTS5 BM25.

Measured via `lifedb bench --records 10000 --queries 60 --seed 42` (10,000 bilingual records across 5 platforms, 60 ground-truth queries spanning 2-char Chinese, Chinese phrases, English technical terms, mixed CN+EN, platform-filtered, and date-scoped queries; DB size `9.55 MB`):

| Engine | Recall@1 | Recall@5 | MRR@5 | p50 (ms) | p95 (ms) | p99 (ms) | Index Build (ms) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| Baseline FTS5 (`unicode61`) | 21.7% | 21.7% | 0.2167 | 0.027 | 0.120 | 2.146 | 68.8 |
| **LifeDB Bilingual FTS5** | **98.3%** | **100.0%** | **0.9917** | **0.150** | **0.242** | **0.416** | **261.3** |

Reproduce locally in ~3 seconds:

```bash
lifedb bench --records 10000 --queries 60
```

---

## MCP Client Setup (Claude Code / Antigravity / Cursor)

Start the stateless read-only MCP server:

```bash
lifedb mcp --db ./lifedb-demo/life.db --context-dir ./lifedb-demo/context
```

Full copy-paste configuration snippets for **Claude Code**, **Antigravity**, and **Cursor** live in [`docs/mcp-clients.md`](docs/mcp-clients.md), and MCP Registry metadata is provided in [`server.json`](server.json).

---

## Safety & Privacy Boundaries

- **Zero personal data in repo**: all bundled fixtures and `lifedb demo` records are 100% synthetic.
- **Pre-publish leak gate**: run `python scripts/prepublish_scan.py` (or `./prepublish_scan.sh`) before every commit; optionally add personal regex rules to a gitignored `.prepublish_blocklist.local`.
- **Format-only policy**: `wechat-export` and `qqnt-export` parse user-supplied export files only; decryption or bypassing platform protections is strictly out of scope.

---

## Development & Verification

```bash
pip install -e . pytest
pytest -v
python scripts/prepublish_scan.py
```

See [`docs/verification.md`](docs/verification.md) and [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md) for license attribution and verification history. MIT License.
