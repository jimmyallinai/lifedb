"""Reproducible bilingual (CJK + English) retrieval benchmark for LifeDB FTS5.

Compares:
1. Naive SQLite FTS5 (`tokenize='unicode61'` directly on raw text)
2. LifeDB Bilingual FTS5 (CJK overlapping bigrams + Latin/numeric words + BM25)

Generates a deterministic synthetic corpus of `num_records` multi-platform
messages with `num_queries` ground-truth needle targets spanning:
- 2-character Chinese terms
- Multi-character Chinese phrases
- English technical queries
- Mixed Chinese + English queries
- Platform-filtered queries
- Date-range scoped queries

Measures Recall@1, Recall@5, MRR@5, index build time, DB size, and p50/p95/p99
query latency in milliseconds. Zero external dependencies, 100% reproducible.
"""

from __future__ import annotations

import math
import random
import sqlite3
import tempfile
import time
from pathlib import Path
from typing import Any

from .store import db as store_db
from .store.tokenizer import tokenize_for_fts

_ZH_FILLER = [
    "今天下午去图书馆看了两章分布式系统笔记，顺便整理了每周复盘清单。",
    "晚饭在食堂吃了清蒸鱼和青菜，吃完在操场慢跑了四公里。",
    "刚才把本地数据备份脚本重构了一遍，加了增量校验和错误日志。",
    "明天上午有实验课，需要提前准备样本记录表格和对照组参数。",
    "周末打算把书架整理一下，顺便把几本读完的技术书做个归档。",
    "这两天天气转凉，记得出门多穿一件外套，晚上早点休息别熬夜。",
    "刚看了一篇关于本地优先软件架构的文章，离线可用性确实很关键。",
    "把项目的依赖清理了一下，标准库实现比拉一堆第三方包稳多了。",
]

_EN_FILLER = [
    "Reviewed the nightly backup script and verified incremental checksums across monthly shards.",
    "Drafted notes on local-first software design and deterministic serialization for audit trails.",
    "Cleaned up unit tests for CSV exports and added edge cases for malformed timestamps.",
    "Benchmarked WAL mode reads under concurrent read-only connections on a local SSD.",
    "Organized weekly study schedule and archived completed course readings into markdown.",
    "Tested schema migrations on synthetic fixtures before touching production snapshots.",
]

_PLATFORMS = ["wechat", "chatgpt", "qqnt", "doubao", "wechat_pay"]
_CHATS = ["Alex Chen", "Lin Wei", "Study Group", "Architecture Notes", "Daily Log", "Lab Sync"]

# Ground-truth needle templates: (category, text, query, platform_filter, date_from, date_to)
_NEEDLE_TEMPLATES: list[tuple[str, str, str, str, str, str]] = [
    # 2-char Chinese terms
    ("zh_2char", "昨天去医院复查了血钾指标，医生建议保持规律作息不要熬夜。", "血钾", "", "", ""),
    ("zh_2char", "刚在楼下新开的烘焙店买了法棍和拿铁，味道出乎意料不错。", "法棍", "", "", ""),
    ("zh_2char", "下个月的房租已经通过转账结清，记得保存电子收据。", "房租", "", "", ""),
    ("zh_2char", "准备把旧相机送去清洗传感器，顺便换一块原装电池。", "相机", "", "", ""),
    ("zh_2char", "台风天把阳台的盆栽全都搬进客厅，避免花盆被吹倒。", "台风", "", "", ""),
    ("zh_2char", "今天换了一副防蓝光眼镜，长时间看屏幕眼睛舒服很多。", "眼镜", "", "", ""),
    ("zh_2char", "提前订好了国庆回老家的高铁票，二等座靠窗位置。", "高铁", "", "", ""),
    ("zh_2char", "刚修好了书桌上的机械键盘，顺手换了静音红轴。", "键盘", "", "", ""),
    ("zh_2char", "把家里的路由器固件升级到了最新版，延迟稳了不少。", "固件", "", "", ""),
    ("zh_2char", "体检报告出来了，血压和心率都在正常参考区间内。", "体检", "", "", ""),
    # Chinese phrases
    ("zh_phrase", "周六晚上七点在天河体育馆三号场打羽毛球双打，记得带护腕。", "羽毛球双打", "", "", ""),
    ("zh_phrase", "生物制药课程的蛋白纯化层析实验报告定在下周三提交。", "蛋白纯化层析", "", "", ""),
    ("zh_phrase", "微信支付账单导出的表头前面有十六行说明文字需要先跳过。", "微信支付账单", "", "", ""),
    ("zh_phrase", "三数对账发现少了一行记录时必须立刻返回非零退出码阻止静默丢数据。", "三数对账", "", "", ""),
    ("zh_phrase", "个人历史记忆数据库对外部智能体必须保持严格只读边界防止误删。", "只读边界", "", "", ""),
    ("zh_phrase", "按月分片写入并按主键排序能保证重复导入的字节级幂等性。", "按月分片写入", "", "", ""),
    ("zh_phrase", "把语音转写记录和文本聊天记录分开索引可以避免噪音污染排序。", "语音转写记录", "", "", ""),
    ("zh_phrase", "小米运动健康导出的步数与睡眠时长可以按自然日聚合存进指标表。", "小米运动健康", "", "", ""),
    ("zh_phrase", "周末去琶洲会展中心看了一场开源硬件与机器人主题展览。", "开源硬件", "", "", ""),
    ("zh_phrase", "用标准库实现无状态检索服务端可以实现毫秒级冷启动无需常驻进程。", "毫秒级冷启动", "", "", ""),
    # English technical queries
    ("en_tech", "Configured PRAGMA query_only=ON alongside mode=ro URI for strict read-only SQLite access.", "query_only", "", "", ""),
    ("en_tech", "Implemented deterministic SHA-256 stable_id derivation using ASCII unit separator 0x1f.", "unit separator", "", "", ""),
    ("en_tech", "Fixed mypy union-attr narrowing failure on optional regex Match object before slicing.", "union-attr", "", "", ""),
    ("en_tech", "Verified JSON-RPC 2.0 initialize and tools/call handshake over stdio without buffering issues.", "JSON-RPC handshake", "", "", ""),
    ("en_tech", "Added integer amount_cents parsing with Decimal to prevent IEEE-754 ledger rounding drift.", "amount_cents Decimal", "", "", ""),
    ("en_tech", "Replaced hardcoded personal identifiers in prepublish_scan with generic credential regexes.", "prepublish_scan", "", "", ""),
    ("en_tech", "Walked ChatGPT conversation mapping tree from current_node to isolate regenerated offshoot branches.", "current_node offshoot", "", "", ""),
    ("en_tech", "Packaged synthetic fixtures so fresh clones pass end-to-end verification in under ten seconds.", "synthetic fixtures", "", "", ""),
    ("en_tech", "Measured Recall@5 and p99 latency across ten thousand multi-platform personal records.", "Recall@5 latency", "", "", ""),
    ("en_tech", "Documented stdio MCP server registration for Claude Code, Antigravity, and Cursor clients.", "Antigravity Cursor", "", "", ""),
    # Mixed CN + EN
    ("mixed_cn_en", "把 SQLite FTS5 的 BM25 权重调优后，中文短词检索精度显著提升。", "FTS5 BM25 中文", "", "", ""),
    ("mixed_cn_en", "给 GitHub Actions 加上了 pytest 和隐私扫描门禁，防止误推敏感信息。", "GitHub Actions 隐私扫描", "", "", ""),
    ("mixed_cn_en", "在 Claude Code 里接入了本地 lifedb-ro 只读 MCP 工具用来查旧笔记。", "Claude Code 只读", "", "", ""),
    ("mixed_cn_en", "用 Python 标准库 Decimal 处理人民币分账，避免 float 精度丢失。", "Decimal 分账", "", "", ""),
    ("mixed_cn_en", "测试了 QQNT 导出的 JSON 和 TXT 两种格式解析器，全部通过三数对账。", "QQNT 解析器", "", "", ""),
    ("mixed_cn_en", "排查了 Windows PowerShell 下 os.chmod 返回 0o666 导致的单测失败。", "PowerShell chmod", "", "", ""),
    ("mixed_cn_en", "把 Mem0 和 Basic Memory 与本地个人全量数据底座的定位差异整理成了对比表。", "Basic Memory 对比表", "", "", ""),
    ("mixed_cn_en", "验证了 WAL checkpoint TRUNCATE 后原子替换 life.db 文件的可靠性。", "WAL 原子替换", "", "", ""),
    ("mixed_cn_en", "准备了 5 个脱敏中转站评测用例的 JSON schema 和 CI 校验规则。", "中转站 schema", "", "", ""),
    ("mixed_cn_en", "把 Cursor 的 mcp.json 配置示例写进了 docs/mcp-clients.md 文档。", "Cursor mcp.json", "", "", ""),
    # Platform-filtered queries
    ("platform_scoped", "在咖啡馆买了一杯冷萃咖啡和羊角面包，顺便调试完了解析脚本。", "冷萃咖啡", "wechat_pay", "", ""),
    ("platform_scoped", "讨论了开源贡献 PR 审核节奏与自动化测试覆盖率的要求。", "审核节奏", "chatgpt", "", ""),
    ("platform_scoped", "群里通知周五下午在实验室开组会，每人准备五分钟进展汇报。", "组会", "qqnt", "", ""),
    ("platform_scoped", "今天夜间深睡比例偏低，静息心率略高于平时基线需要早睡。", "静息心率", "xiaomi_health", "", ""),
    ("platform_scoped", "约了老同学周日中午去珠江新城吃潮汕牛肉火锅。", "牛肉火锅", "wechat", "", ""),
    ("platform_scoped", "整理了一份面向应届生技术面试的项目架构复盘提纲。", "面试提纲", "doubao", "", ""),
    ("platform_scoped", "订购了新的氮化镓充电头和编织双头 Type-C 数据线。", "氮化镓", "wechat_pay", "", ""),
    ("platform_scoped", "对比了单文件脚本拆分为多模块子包后的可测试性与维护成本。", "多模块子包", "chatgpt", "", ""),
    ("platform_scoped", "同步了课程项目仓库的分支合并规范与代码审查清单。", "分支合并规范", "qqnt", "", ""),
    ("platform_scoped", "晚上绕着大学城内环慢跑六公里，配速稳定在五分四十秒。", "内环慢跑", "wechat", "", ""),
    # Date-scoped queries (planted on specific target dates)
    ("date_scoped", "三月份制定了春季体能恢复计划，每周三次中等强度有氧训练。", "体能恢复计划", "", "2026-03-01", "2026-03-31"),
    ("date_scoped", "四月份完成了个人数据隐私扫描脚本与脱敏边界规范文档。", "脱敏边界规范", "", "2026-04-01", "2026-04-30"),
    ("date_scoped", "五月份上线了本地只读上下文查询接口并验证了零写入保障。", "零写入保障", "", "2026-05-01", "2026-05-31"),
    ("date_scoped", "六月份整理了学期期末实验数据归档与参考文献索引清单。", "参考文献索引", "", "2026-06-01", "2026-06-30"),
    ("date_scoped", "七月份调研了多平台个人账单分类聚合与现金流预警阈值。", "现金流预警", "", "2026-07-01", "2026-07-31"),
    ("date_scoped", "八月份复盘了高风险投机教训并确立了严格的现金安全垫红线。", "现金安全垫", "", "2026-08-01", "2026-08-31"),
    ("date_scoped", "九月份重构了本地检索评测基准，新增召回率与尾部延迟统计。", "尾部延迟统计", "", "2026-09-01", "2026-09-30"),
    ("date_scoped", "十月份完成了跨平台聊天记录去重键设计与字节幂等写入校验。", "去重键设计", "", "2026-10-01", "2026-10-31"),
    ("date_scoped", "十一月份验证了增量同步流水线在十万级记录下的稳定表现。", "增量同步流水线", "", "2026-11-01", "2026-11-30"),
    ("date_scoped", "十二月份发布了完整开源版本并附带一键合成演示数据集。", "一键合成演示", "", "2026-12-01", "2026-12-31"),
]


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = min(len(sorted_vals) - 1, max(0, math.ceil(len(sorted_vals) * pct / 100.0) - 1))
    return round(sorted_vals[idx], 3)


def _eval_engine(
    queries: list[dict[str, Any]],
    search_fn,
) -> dict[str, Any]:
    latencies_ms: list[float] = []
    r1_hits = 0
    r5_hits = 0
    mrr_sum = 0.0
    by_cat: dict[str, dict[str, int]] = {}

    for q in queries:
        t0 = time.perf_counter()
        results = search_fn(q)
        latencies_ms.append((time.perf_counter() - t0) * 1000.0)

        ids = [r["stable_id"] for r in results]
        target = q["target_id"]
        cat = q["category"]
        by_cat.setdefault(cat, {"total": 0, "r1": 0, "r5": 0})
        by_cat[cat]["total"] += 1

        if target in ids:
            rank = ids.index(target) + 1
            if rank == 1:
                r1_hits += 1
                by_cat[cat]["r1"] += 1
            if rank <= 5:
                r5_hits += 1
                by_cat[cat]["r5"] += 1
                mrr_sum += 1.0 / rank

    latencies_ms.sort()
    n = len(queries)
    return {
        "queries": n,
        "recall_at_1": round(r1_hits / n, 4) if n else 0.0,
        "recall_at_5": round(r5_hits / n, 4) if n else 0.0,
        "mrr_at_5": round(mrr_sum / n, 4) if n else 0.0,
        "latency_ms": {
            "p50": _percentile(latencies_ms, 50),
            "p95": _percentile(latencies_ms, 95),
            "p99": _percentile(latencies_ms, 99),
            "mean": round(sum(latencies_ms) / n, 3) if n else 0.0,
        },
        "by_category": {
            k: {
                "total": v["total"],
                "recall_at_1": round(v["r1"] / v["total"], 4),
                "recall_at_5": round(v["r5"] / v["total"], 4),
            }
            for k, v in sorted(by_cat.items())
        },
    }


def run_benchmark(
    *,
    num_records: int = 10000,
    num_queries: int = 60,
    seed: int = 42,
) -> dict[str, Any]:
    """Build synthetic bilingual corpus and benchmark baseline unicode61 vs LifeDB FTS5."""
    rng = random.Random(seed)
    selected = _NEEDLE_TEMPLATES[: min(num_queries, len(_NEEDLE_TEMPLATES))]
    num_records = max(num_records, len(selected) + 100)

    with tempfile.TemporaryDirectory(prefix="lifedb_bench_") as tmp:
        db_path = Path(tmp) / "bench.db"
        con = sqlite3.connect(db_path)
        store_db.init_db(con)
        # Also create a naive baseline FTS5 table (raw unicode61, no CJK bigrams)
        con.execute(
            """CREATE VIRTUAL TABLE baseline_fts USING fts5(
                   stable_id UNINDEXED,
                   platform UNINDEXED,
                   chat_name,
                   clean_text,
                   tokenize='unicode61'
               )"""
        )

        # Build filler records
        life_rows: list[tuple] = []
        base_epoch = 1767225600  # 2026-01-01T00:00:00Z
        filler_count = num_records - len(selected)
        for i in range(filler_count):
            platform = _PLATFORMS[i % len(_PLATFORMS)]
            chat = _CHATS[i % len(_CHATS)]
            month_num = (i % 12) + 1
            day_num = (i % 28) + 1
            ts_iso = f"2026-{month_num:02d}-{day_num:02d}T{(i % 24):02d}:{(i % 60):02d}:00+00:00"
            ts_epoch = base_epoch + i * 2500
            if i % 3 == 0:
                text = f"{_EN_FILLER[i % len(_EN_FILLER)]} [ref-{i}]"
            else:
                text = f"{_ZH_FILLER[i % len(_ZH_FILLER)]} 编号{i}"
            sid = f"sha256:filler_{i:06d}"
            life_rows.append(
                (sid, platform, "bench", f"chat_{i % 20}", chat, f"m_{i}", "user", ts_epoch, ts_iso, ts_iso[:7], None, text, text, 0, None)
            )

        # Plant ground-truth needle records
        queries: list[dict[str, Any]] = []
        for idx, (cat, text, query, plat_filter, d_from, d_to) in enumerate(selected):
            sid = f"sha256:needle_{idx:04d}"
            platform = plat_filter or _PLATFORMS[idx % len(_PLATFORMS)]
            chat = _CHATS[idx % len(_CHATS)]
            if d_from:
                ts_iso = f"{d_from[:7]}-15T12:00:00+00:00"
            else:
                month_num = (idx % 12) + 1
                ts_iso = f"2026-{month_num:02d}-14T10:30:00+00:00"
            ts_epoch = base_epoch + (filler_count + idx) * 2500
            life_rows.append(
                (sid, platform, "bench", f"needle_chat_{idx}", chat, f"nm_{idx}", "user", ts_epoch, ts_iso, ts_iso[:7], None, text, text, 0, None)
            )
            queries.append(
                {
                    "category": cat,
                    "query": query,
                    "platform": plat_filter,
                    "date_from": d_from,
                    "date_to": d_to,
                    "target_id": sid,
                }
            )

        rng.shuffle(life_rows)

        t_insert = time.perf_counter()
        con.executemany(
            """INSERT INTO records_life
               (stable_id, platform, source, chat_id, chat_name, message_id,
                role, ts_epoch, ts_iso, month, branch, raw_text, clean_text,
                is_empty, meta_json)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            life_rows,
        )
        con.commit()
        insert_ms = (time.perf_counter() - t_insert) * 1000.0

        # Build baseline unicode61 FTS5
        t_base = time.perf_counter()
        con.execute(
            "INSERT INTO baseline_fts (stable_id, platform, chat_name, clean_text) "
            "SELECT stable_id, platform, COALESCE(chat_name,''), clean_text FROM records_life"
        )
        con.commit()
        base_build_ms = (time.perf_counter() - t_base) * 1000.0

        # Build LifeDB bilingual FTS5
        t_fts = time.perf_counter()
        fts_rows = [
            (r[0], r[1], tokenize_for_fts(r[4] or ""), tokenize_for_fts(r[12] or ""))
            for r in life_rows
        ]
        con.executemany(
            "INSERT INTO records_life_fts (stable_id, platform, chat_name_tok, body_tok) VALUES (?,?,?,?)",
            fts_rows,
        )
        con.commit()
        lifedb_build_ms = (time.perf_counter() - t_fts) * 1000.0
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        con.close()

        db_size_mb = round(db_path.stat().st_size / (1024 * 1024), 2)

        # Evaluate baseline unicode61 (direct FTS5 MATCH without CJK bigrams)
        ro = store_db.open_readonly(db_path)

        def _search_baseline(q: dict[str, Any]) -> list[dict[str, Any]]:
            terms = ['"' + t.replace('"', '""') + '"' for t in q["query"].split() if t]
            expr = " AND ".join(terms)
            sql = """
                SELECT r.stable_id
                FROM baseline_fts
                JOIN records_life r ON r.stable_id = baseline_fts.stable_id
                WHERE baseline_fts MATCH ?
            """
            params: list[Any] = [expr]
            if q["platform"]:
                sql += " AND r.platform = ?"
                params.append(q["platform"])
            if q["date_from"]:
                sql += " AND r.ts_iso >= ?"
                params.append(q["date_from"])
            if q["date_to"]:
                sql += " AND r.ts_iso <= ?"
                params.append(q["date_to"] + "T23:59:59+99:99")
            sql += " ORDER BY bm25(baseline_fts) ASC LIMIT 5"
            try:
                return [dict(r) for r in ro.execute(sql, params).fetchall()]
            except sqlite3.OperationalError:
                return []

        def _search_lifedb(q: dict[str, Any]) -> list[dict[str, Any]]:
            # Reuse a single read-only connection to measure pure query latency
            rows = store_db._run_fts(
                ro,
                q["query"],
                mode="and",
                platform=q["platform"],
                date_from=q["date_from"],
                date_to=q["date_to"],
                limit=5,
            )
            if not rows:
                rows = store_db._run_fts(
                    ro,
                    q["query"],
                    mode="or",
                    platform=q["platform"],
                    date_from=q["date_from"],
                    date_to=q["date_to"],
                    limit=5,
                )
            return rows

        try:
            baseline_metrics = _eval_engine(queries, _search_baseline)
            lifedb_metrics = _eval_engine(queries, _search_lifedb)
        finally:
            ro.close()

        return {
            "corpus_records": len(life_rows),
            "queries": len(queries),
            "seed": seed,
            "db_size_mb": db_size_mb,
            "insert_ms": round(insert_ms, 2),
            "baseline_unicode61": {
                "index_build_ms": round(base_build_ms, 2),
                **baseline_metrics,
            },
            "lifedb_bilingual_fts5": {
                "index_build_ms": round(lifedb_build_ms, 2),
                **lifedb_metrics,
            },
        }
