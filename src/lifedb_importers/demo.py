"""One-command end-to-end synthetic demo: import -> reconcile -> index -> read-only MCP.

Generates a 100% synthetic multi-platform dataset (ChatGPT, WeChat, QQNT,
Xiaomi Health, WeChat Pay), ingests every source with three-count
reconciliation, builds the SQLite + FTS5 index, executes live JSON-RPC 2.0
MCP queries, and verifies the hard read-only boundary.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from .core import pipeline, registry
from .mcp.server import LifeDBMCPServer
from .store import db as store_db


def _write_synthetic_sources(src_dir: Path) -> dict[str, Path]:
    src_dir.mkdir(parents=True, exist_ok=True)

    # 1. ChatGPT conversations.json
    chatgpt_path = src_dir / "chatgpt_conversations.json"
    chatgpt_payload = [
        {
            "id": "demo-cgpt-1",
            "title": "Local-first SQLite FTS5 design",
            "current_node": "n2",
            "mapping": {
                "root": {"id": "root", "parent": None, "children": ["n1"], "message": None},
                "n1": {
                    "id": "n1",
                    "parent": "root",
                    "children": ["n2"],
                    "message": {
                        "id": "cgpt-m1",
                        "author": {"role": "user"},
                        "create_time": 1778400000,
                        "content": {
                            "content_type": "text",
                            "parts": ["How should I expose personal SQLite FTS5 history read-only to an MCP agent?"],
                        },
                        "recipient": "all",
                    },
                },
                "n2": {
                    "id": "n2",
                    "parent": "n1",
                    "children": [],
                    "message": {
                        "id": "cgpt-m2",
                        "author": {"role": "assistant"},
                        "create_time": 1778400045,
                        "content": {
                            "content_type": "text",
                            "parts": ["Open SQLite with ?mode=ro and PRAGMA query_only=ON, expose zero write tools, and return stable_id citations."],
                        },
                        "recipient": "all",
                    },
                },
            },
        }
    ]
    chatgpt_path.write_text(json.dumps(chatgpt_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    # 2. WeChat exported JSONL
    wechat_path = src_dir / "wechat_messages.jsonl"
    wechat_rows = [
        {"chat_id": "chat_alex", "chat_name": "Alex Chen", "message_id": "dw-1", "is_sender": 1, "created_at": "2026-05-10T09:15:00+08:00", "text": "周六晚上七点去体育馆打羽毛球，我已经订了三号场。"},
        {"chat_id": "chat_alex", "chat_name": "Alex Chen", "message_id": "dw-2", "is_sender": 0, "created_at": "2026-05-10T09:16:20+08:00", "text": "收到，我带两桶羽毛球和电解质水。"},
        {"chat_id": "chat_alex", "chat_name": "Alex Chen", "message_id": "dw-3", "is_sender": 0, "created_at": "2026-05-10T09:16:50+08:00", "text": "[动画表情]"},
        {"chat_id": "chat_lab", "chat_name": "Biopharma Notes", "message_id": "dw-4", "is_sender": 1, "created_at": "2026-05-12T15:30:00+08:00", "text": "把抗体纯化层析的实验数据整理成表格，周一例会同步。"},
    ]
    wechat_path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in wechat_rows) + "\n", encoding="utf-8")

    # 3. QQNT exported JSON
    qqnt_path = src_dir / "qqnt_chat.json"
    qqnt_payload = {
        "chat_id": "qq_opensource",
        "chat_name": "Open Source Study Group",
        "messages": [
            {"msgId": "dq-1", "timestamp": "2026-05-11T19:00:00+08:00", "senderName": "Taylor", "is_self": False, "content": "记得给三数对账写漂移注入测试，缺一行必须返回 exit 1。"},
            {"msgId": "dq-2", "timestamp": "2026-05-11T19:02:00+08:00", "senderName": "Me", "is_self": True, "content": "已经加上了，并且 MCP 进程改成纯只读模式。"},
            {"msgId": "dq-3", "timestamp": "2026-05-11T19:02:30+08:00", "senderName": "Taylor", "is_self": False, "content": "[图片]"},
        ],
    }
    qqnt_path.write_text(json.dumps(qqnt_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    # 4. Xiaomi Health CSV
    health_path = src_dir / "xiaomi_health.csv"
    health_path.write_text(
        "date,steps,calories,distance_m,sleep_min,hr_avg,hr_min,hr_max,samples_count\n"
        "2026-05-10,9420,412.5,6850,455,69.4,54,132,48\n"
        "2026-05-11,6150,280.0,4410,410,72.1,56,118,44\n"
        "2026-05-12,11280,520.2,8240,470,67.8,52,146,52\n",
        encoding="utf-8",
    )

    # 5. WeChat Pay CSV
    pay_path = src_dir / "wechat_pay.csv"
    pay_path.write_text(
        "微信支付账单明细\n"
        "微信昵称：[DemoUser]\n"
        "----------------------微信支付账单明细列表--------------------\n"
        "交易时间,交易类型,交易对方,商品,收/支,金额(元),支付方式,当前状态,交易单号,商户单号,备注\n"
        "2026-05-10 08:45:12,商户消费,Corner Coffee,手冲美式咖啡,支出,¥28.50,零钱,支付成功,DEMO-TX-01,M01,/\n"
        "2026-05-10 19:00:00,商户消费,City Sports Center,羽毛球场地预订,支出,¥96.00,储蓄卡,支付成功,DEMO-TX-02,M02,周六双打\n"
        "2026-05-12 12:15:30,转账,Alex Chen,羽毛球AA分摊,收入,¥48.00,零钱,已收钱,DEMO-TX-03,M03,/\n",
        encoding="utf-8",
    )

    return {
        "chatgpt-export": chatgpt_path,
        "wechat-export": wechat_path,
        "qqnt-export": qqnt_path,
        "xiaomi-health": health_path,
        "wechat-pay": pay_path,
    }


def _write_context_docs(ctx_dir: Path) -> None:
    ctx_dir.mkdir(parents=True, exist_ok=True)
    (ctx_dir / "profile.md").write_text(
        "# Synthetic User Profile\n\n"
        "- Role: Local-first software builder\n"
        "- Regular badminton partner: Alex Chen\n"
        "- Data policy: All personal records exposed read-only via LifeDB MCP\n",
        encoding="utf-8",
    )
    (ctx_dir / "now.md").write_text(
        "# Current Focus\n\n"
        "- Shipping LifeDB v0.2 with SQLite FTS5 + read-only MCP.\n",
        encoding="utf-8",
    )


def run_demo(out_dir: Path | str) -> dict[str, Any]:
    """Execute the full synthetic demo pipeline and return verified results."""
    root = Path(out_dir).resolve()
    root.mkdir(parents=True, exist_ok=True)
    sources = _write_synthetic_sources(root / "synthetic_sources")
    ctx_dir = root / "context"
    _write_context_docs(ctx_dir)

    import_reports: dict[str, dict] = {}
    for name, src in sources.items():
        importer = registry.get(name)
        rep = pipeline.run_import(importer, source=str(src), out_root=root)
        import_reports[name] = rep
        if not rep["ok"]:
            raise RuntimeError(f"Demo import reconciliation failed for {name}: {rep}")

    index_rep = store_db.index_workspace(root)
    if not index_rep.ok:
        raise RuntimeError(f"Demo index parity check failed: {index_rep.to_dict()}")

    db_path = Path(index_rep.db_path)

    # Verify hard read-only invariant
    ro_blocked = False
    con = store_db.open_readonly(db_path)
    try:
        try:
            con.execute("DELETE FROM records_life")
        except sqlite3.OperationalError:
            ro_blocked = True
    finally:
        con.close()
    if not ro_blocked:
        raise RuntimeError("Read-only guard failed: DELETE was not blocked!")

    # Exercise MCP JSON-RPC 2.0 dispatcher end-to-end
    server = LifeDBMCPServer(db_path, ctx_dir)
    init_resp = server.handle_request({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    tools_resp = server.handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
    search_resp = server.handle_request({
        "jsonrpc": "2.0",
        "id": 3,
        "method": "tools/call",
        "params": {"name": "search_memories", "arguments": {"query": "羽毛球", "limit": 5}},
    })
    person_resp = server.handle_request({
        "jsonrpc": "2.0",
        "id": 4,
        "method": "tools/call",
        "params": {"name": "lookup_person", "arguments": {"name_or_alias": "Alex Chen", "limit": 5}},
    })
    finance_resp = server.handle_request({
        "jsonrpc": "2.0",
        "id": 5,
        "method": "tools/call",
        "params": {"name": "query_structured_facts", "arguments": {"domain": "finance"}},
    })
    integrity_resp = server.handle_request({
        "jsonrpc": "2.0",
        "id": 6,
        "method": "tools/call",
        "params": {"name": "verify_integrity", "arguments": {}},
    })

    search_payload = json.loads(search_resp["result"]["content"][0]["text"])
    first_id = search_payload["results"][0]["stable_id"]
    evidence_resp = server.handle_request({
        "jsonrpc": "2.0",
        "id": 7,
        "method": "tools/call",
        "params": {"name": "fetch_raw_evidence", "arguments": {"stable_id": first_id}},
    })

    return {
        "out_dir": str(root),
        "db_path": str(db_path),
        "context_dir": str(ctx_dir),
        "importers_ok": all(r["ok"] for r in import_reports.values()),
        "import_summary": {
            k: {
                "units": v["units_seen"],
                "records": v["records_written"],
                "skipped": v["items_skipped"],
                "ok": v["ok"],
            }
            for k, v in import_reports.items()
        },
        "index": index_rep.to_dict(),
        "readonly_delete_blocked": ro_blocked,
        "mcp_server_info": init_resp["result"]["serverInfo"],
        "mcp_tools_count": len(tools_resp["result"]["tools"]),
        "mcp_sample_search_hits": search_payload["count"],
        "mcp_person_interactions": len(json.loads(person_resp["result"]["content"][0]["text"])["db_recent_interactions"]),
        "mcp_finance_txs": len(json.loads(finance_resp["result"]["content"][0]["text"])["recent_transactions"]),
        "mcp_evidence_verified": json.loads(evidence_resp["result"]["content"][0]["text"])["stable_id"] == first_id,
        "mcp_integrity_ok": json.loads(integrity_resp["result"]["content"][0]["text"])["ok"],
    }
