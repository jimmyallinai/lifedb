"""Unified LifeDB CLI (`lifedb` and backwards-compatible `lifedb-import`).

Commands:
  lifedb list
  lifedb import <importer> --source <file> --out <dir> [--to memhub] [--since YYYY-MM] [--mapping <file>]
  lifedb index  --out <dir> [--db <path>]
  lifedb search <query> --db <path> [--platform ...] [--date-from ...] [--date-to ...] [--limit 20]
  lifedb stats  --db <path> [--domain overview|platforms|top_contacts|health|finance|runs]
  lifedb verify --out <dir> [--db <path>] [--inject-drift]
  lifedb mcp    --db <path> [--context-dir <dir>]
  lifedb demo   [--out ./lifedb-demo]
  lifedb bench  [--records 10000] [--queries 60] [--json]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import bench as bench_mod
from . import demo as demo_mod
from .core import pipeline, reconcile as rec, registry
from .mcp import server as mcp_server
from .store import db as store_db


def _cmd_list(_args) -> int:
    rows = []
    for importer in registry.IMPORTERS.values():
        rows.append(
            {
                "name": importer.name,
                "platform": importer.platform,
                "entry": importer.entry_kind,
                "status": importer.status,
            }
        )
    for planned in registry.PLANNED:
        rows.append(
            {
                "name": planned["name"],
                "platform": planned["platform"],
                "entry": planned["entry_kind"],
                "status": planned["status"],
            }
        )
    for row in rows:
        print(
            f"{row['name']:<16} platform={row['platform']:<14} "
            f"entry={row['entry']:<8} status={row['status']}"
        )
    return 0


def _cmd_import(args) -> int:
    importer = registry.get(args.platform)
    report = pipeline.run_import(
        importer,
        source=args.source,
        out_root=Path(args.out),
        to=args.to,
        since=args.since,
        mapping=args.mapping,
    )
    status = "OK" if report["ok"] else "FAIL(reconcile)"
    print(
        f"{importer.name}: units={report['units_seen']} "
        f"records={report['records_written']} skipped={report['items_skipped']} "
        f"-> {status}; report={Path(args.out) / 'reports' / (importer.name + '.json')}"
    )
    if args.to == "memhub" and report.get("memhub_output"):
        print(f"memhub: {report['memhub_output']}")
    return 0 if report["ok"] else 1


def _cmd_index(args) -> int:
    rep = store_db.index_workspace(Path(args.out), db_path=args.db)
    status = "OK" if rep.ok else "FAIL(parity)"
    print(
        f"lifedb-index: shards={rep.shards_scanned} life={rep.records_life} "
        f"worklog={rep.records_worklog} health={rep.metrics_health_daily} "
        f"finance={rep.finance_ledger} fts={rep.fts_rows} "
        f"({rep.elapsed_ms:.1f}ms) -> {status}; db={rep.db_path}"
    )
    return 0 if rep.ok else 1


def _cmd_search(args) -> int:
    rows = store_db.search_memories(
        args.db,
        args.query,
        platform=args.platform or "",
        date_from=args.date_from or "",
        date_to=args.date_to or "",
        limit=args.limit,
    )
    if args.json:
        print(json.dumps({"count": len(rows), "results": rows}, ensure_ascii=False, indent=2))
        return 0
    print(f"Found {len(rows)} result(s) for {args.query!r}:")
    for r in rows:
        ts = (r.get("ts_iso") or "")[:19]
        print(f"  [{r['platform']}] {ts} ({r.get('chat_name') or '-'}) score={r['score']} id={r['stable_id'][:18]}")
        print(f"    {r['snippet']}")
    return 0


def _cmd_stats(args) -> int:
    data = store_db.query_structured_facts(args.db, domain=args.domain)
    print(json.dumps(data, ensure_ascii=False, indent=2))
    return 0


def _cmd_verify(args) -> int:
    if args.inject_drift:
        # Deliberate drift injection test: simulate 1 silently dropped record.
        drifted = rec.reconcile(
            source_units=10,
            units_seen=10,
            items_seen=100,
            items_skipped=5,
            records_written=94,  # 1 record missing!
        )
        print(json.dumps({"mode": "drift_injection", **drifted}, ensure_ascii=False, indent=2))
        return 0 if drifted["ok"] else 1

    out_root = Path(args.out)
    db_path = Path(args.db) if args.db else (out_root / "life.db")
    integrity = store_db.verify_integrity(db_path)

    # Also cross-check shard line counts against importer reports if present
    data_dir = out_root / "data"
    shard_counts: dict[str, int] = {}
    if data_dir.exists():
        for plat_dir in sorted(p for p in data_dir.iterdir() if p.is_dir()):
            count = 0
            for shard in plat_dir.glob("*.jsonl"):
                count += sum(1 for ln in shard.read_text(encoding="utf-8").splitlines() if ln.strip())
            shard_counts[plat_dir.name] = count

    report_mismatches: list[dict] = []
    reports_dir = out_root / "reports"
    if reports_dir.exists():
        for rp in sorted(reports_dir.glob("*.json")):
            if rp.name == "index.json":
                continue
            rep = json.loads(rp.read_text(encoding="utf-8"))
            if not rep.get("ok"):
                report_mismatches.append({"report": rp.name, "reason": "report.ok is false"})
            plat = rep.get("platform")
            if plat and plat in shard_counts and shard_counts[plat] != rep.get("records_written"):
                report_mismatches.append(
                    {
                        "report": rp.name,
                        "platform": plat,
                        "expected_written": rep.get("records_written"),
                        "actual_shard_lines": shard_counts[plat],
                    }
                )

    ok = integrity["ok"] and len(report_mismatches) == 0
    payload = {
        "ok": ok,
        "db_integrity": integrity,
        "shard_counts": shard_counts,
        "report_mismatches": report_mismatches,
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if ok else 1


def _cmd_mcp(args) -> int:
    return mcp_server.serve_stdio(db_path=args.db, context_dir=args.context_dir)


def _cmd_demo(args) -> int:
    res = demo_mod.run_demo(Path(args.out))
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def _cmd_bench(args) -> int:
    res = bench_mod.run_benchmark(
        num_records=args.records,
        num_queries=args.queries,
        seed=args.seed,
    )
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    base = res["baseline_unicode61"]
    life = res["lifedb_bilingual_fts5"]
    print(f"LifeDB Retrieval Benchmark ({res['corpus_records']:,} records, {res['queries']} bilingual queries, DB={res['db_size_mb']} MB)")
    print(f"{'Engine':<26} {'Recall@1':>9} {'Recall@5':>9} {'MRR@5':>8} {'p50(ms)':>9} {'p95(ms)':>9} {'p99(ms)':>9} {'Build(ms)':>10}")
    print("-" * 96)
    print(
        f"{'Baseline FTS5 (unicode61)':<26} {base['recall_at_1']*100:>8.1f}% {base['recall_at_5']*100:>8.1f}% "
        f"{base['mrr_at_5']:>8.4f} {base['latency_ms']['p50']:>9.3f} {base['latency_ms']['p95']:>9.3f} "
        f"{base['latency_ms']['p99']:>9.3f} {base['index_build_ms']:>10.1f}"
    )
    print(
        f"{'LifeDB Bilingual FTS5':<26} {life['recall_at_1']*100:>8.1f}% {life['recall_at_5']*100:>8.1f}% "
        f"{life['mrr_at_5']:>8.4f} {life['latency_ms']['p50']:>9.3f} {life['latency_ms']['p95']:>9.3f} "
        f"{life['latency_ms']['p99']:>9.3f} {life['index_build_ms']:>10.1f}"
    )
    return 0


def _cmd_wizard(_args) -> int:
    print(
        "Use `lifedb demo` to run the synthetic end-to-end pipeline, or "
        "`lifedb import <importer> --source <file> --out <dir>` followed by `lifedb index --out <dir>`."
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="lifedb")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="list importers and their status")

    p_import = sub.add_parser("import", help="run one importer with three-count reconciliation")
    p_import.add_argument("platform", help="importer name, e.g. chatgpt-export, wechat-export, wechat-pay")
    p_import.add_argument("--source", required=True, help="input file")
    p_import.add_argument("--out", default="./lifedb-out", help="output root directory")
    p_import.add_argument("--to", choices=["memhub"], default=None, help="extra output target: MemHub JSONL")
    p_import.add_argument("--since", default=None, help="watermark month, YYYY-MM")
    p_import.add_argument("--mapping", default=None, help="field-mapping config (generic-file)")

    p_index = sub.add_parser("index", help="build SQLite + bilingual FTS5 database from canonical JSONL shards")
    p_index.add_argument("--out", default="./lifedb-out", help="workspace root containing data/ and reports/")
    p_index.add_argument("--db", default=None, help="output SQLite path (default <out>/life.db)")

    p_search = sub.add_parser("search", help="read-only bilingual FTS5 search over life.db")
    p_search.add_argument("query", help="search keywords or phrase")
    p_search.add_argument("--db", default="./lifedb-out/life.db", help="path to life.db")
    p_search.add_argument("--platform", default="", help="optional platform filter")
    p_search.add_argument("--date-from", default="", help="optional YYYY-MM-DD start date")
    p_search.add_argument("--date-to", default="", help="optional YYYY-MM-DD end date")
    p_search.add_argument("--limit", type=int, default=20, help="max results")
    p_search.add_argument("--json", action="store_true", help="output raw JSON")

    p_stats = sub.add_parser("stats", help="query verified SQL aggregates without LLM arithmetic")
    p_stats.add_argument("--db", default="./lifedb-out/life.db", help="path to life.db")
    p_stats.add_argument(
        "--domain",
        default="overview",
        choices=["overview", "platforms", "top_contacts", "health", "finance", "runs"],
    )

    p_verify = sub.add_parser("verify", help="verify reconciliation integrity (exit 1 on any drift)")
    p_verify.add_argument("--out", default="./lifedb-out", help="workspace root")
    p_verify.add_argument("--db", default=None, help="optional path to life.db")
    p_verify.add_argument("--inject-drift", action="store_true", help="simulate count drift and exit 1")

    p_mcp = sub.add_parser("mcp", help="start stateless read-only MCP server over stdio")
    p_mcp.add_argument("--db", default=None, help="path to life.db (or LIFEDB_DB env var)")
    p_mcp.add_argument("--context-dir", default=None, help="optional read-only markdown context directory")

    p_demo = sub.add_parser("demo", help="run synthetic end-to-end demo (import -> reconcile -> index -> MCP)")
    p_demo.add_argument("--out", default="./lifedb-demo", help="demo output directory")

    p_bench = sub.add_parser("bench", help="run reproducible bilingual Recall@k and latency benchmark")
    p_bench.add_argument("--records", type=int, default=10000, help="synthetic corpus size")
    p_bench.add_argument("--queries", type=int, default=60, help="number of ground-truth queries (max 60)")
    p_bench.add_argument("--seed", type=int, default=42, help="random seed")
    p_bench.add_argument("--json", action="store_true", help="output raw JSON")

    sub.add_parser("wizard", help="usage hint")

    args = parser.parse_args(argv)
    handlers = {
        "list": _cmd_list,
        "import": _cmd_import,
        "index": _cmd_index,
        "search": _cmd_search,
        "stats": _cmd_stats,
        "verify": _cmd_verify,
        "mcp": _cmd_mcp,
        "demo": _cmd_demo,
        "bench": _cmd_bench,
        "wizard": _cmd_wizard,
    }
    return handlers[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
