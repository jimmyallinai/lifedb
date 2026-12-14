"""LifeDB Stateless Read-Only MCP Server (JSON-RPC 2.0 over stdio).

Design invariants:
- Zero daemon processes, millisecond cold start, zero external dependencies.
- Hard read-only boundary: SQLite opened with `?mode=ro` + `PRAGMA query_only=ON`.
- Zero write/update/delete tools exposed: agents can read, search, and verify
  verbatim primary evidence, never overwrite or delete personal history.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, TextIO

from ..store import db as store_db

PROTOCOL_VERSION = "2024-11-05"
SERVER_NAME = "lifedb-ro"
SERVER_VERSION = "0.2.0"

TOOLS: list[dict[str, Any]] = [
    {
        "name": "search_memories",
        "description": "BM25-ranked bilingual (CJK + English) SQLite FTS5 search over personal records.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search keywords or phrase."},
                "platform": {"type": "string", "description": "Optional platform filter (e.g. chatgpt, wechat, qqnt, wechat_pay)."},
                "date_from": {"type": "string", "description": "Optional inclusive start date YYYY-MM-DD."},
                "date_to": {"type": "string", "description": "Optional inclusive end date YYYY-MM-DD."},
                "limit": {"type": "integer", "description": "Max results (default 20, max 100)."},
            },
            "required": ["query"],
        },
    },
    {
        "name": "lookup_person",
        "description": "Find cross-platform interactions and optional local markdown notes mentioning a person or alias.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name_or_alias": {"type": "string", "description": "Person name, chat name, or alias."},
                "limit": {"type": "integer", "description": "Max interaction rows (default 15, max 50)."},
            },
            "required": ["name_or_alias"],
        },
    },
    {
        "name": "query_structured_facts",
        "description": "Query verified SQL aggregates (counts, platforms, contacts, health metrics, finance summaries, ingestion runs) without LLM arithmetic.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "domain": {
                    "type": "string",
                    "enum": ["overview", "platforms", "top_contacts", "health", "finance", "runs"],
                    "description": "Structured facts domain to query.",
                }
            },
        },
    },
    {
        "name": "fetch_raw_evidence",
        "description": "Fetch the exact verbatim primary record by stable_id (sha256:...) for citation and verification.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "stable_id": {"type": "string", "description": "Record stable_id returned by search_memories or lookup_person."}
            },
            "required": ["stable_id"],
        },
    },
    {
        "name": "get_context_doc",
        "description": "Read a user-authored local markdown context file (e.g. profile.md or now.md) from the configured read-only context directory.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Document stem (e.g. 'profile' or 'now')."}
            },
            "required": ["name"],
        },
    },
    {
        "name": "verify_integrity",
        "description": "Verify three-count reconciliation audit history and FTS5/table row-count parity.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


class LifeDBMCPServer:
    """Stateless JSON-RPC 2.0 dispatcher backed by a read-only LifeDB SQLite file."""

    def __init__(self, db_path: Path | str, context_dir: Path | str | None = None):
        self.db_path = Path(db_path)
        self.context_dir = Path(context_dir) if context_dir else None

    def _call_tool(self, name: str, args: dict[str, Any]) -> str:
        if name == "search_memories":
            rows = store_db.search_memories(
                self.db_path,
                str(args.get("query", "")),
                platform=str(args.get("platform", "")),
                date_from=str(args.get("date_from", "")),
                date_to=str(args.get("date_to", "")),
                limit=int(args.get("limit", 20)),
            )
            return json.dumps({"count": len(rows), "results": rows}, ensure_ascii=False, indent=2)

        if name == "lookup_person":
            res = store_db.lookup_person(
                self.db_path,
                str(args.get("name_or_alias", "")),
                limit=int(args.get("limit", 15)),
                context_dir=self.context_dir,
            )
            return json.dumps(res, ensure_ascii=False, indent=2)

        if name == "query_structured_facts":
            res = store_db.query_structured_facts(
                self.db_path, str(args.get("domain", "overview"))
            )
            return json.dumps(res, ensure_ascii=False, indent=2)

        if name == "fetch_raw_evidence":
            row = store_db.fetch_raw_evidence(self.db_path, str(args.get("stable_id", "")))
            if row is None:
                return json.dumps({"error": "record not found"}, ensure_ascii=False)
            return json.dumps(row, ensure_ascii=False, indent=2)

        if name == "get_context_doc":
            if not self.context_dir:
                return json.dumps({"error": "context_dir not configured"}, ensure_ascii=False)
            stem = Path(str(args.get("name", ""))).name  # prevent path traversal
            if not stem:
                return json.dumps({"error": "name is required"}, ensure_ascii=False)
            candidates = [self.context_dir / f"{stem}.md", self.context_dir / f"{stem.upper()}.md"]
            for path in candidates:
                if path.exists() and path.is_file():
                    return path.read_text(encoding="utf-8", errors="replace")
            return json.dumps({"error": f"context doc '{stem}' not found"}, ensure_ascii=False)

        if name == "verify_integrity":
            return json.dumps(store_db.verify_integrity(self.db_path), ensure_ascii=False, indent=2)

        raise KeyError(f"Unknown tool: {name}")

    def handle_request(self, req: dict[str, Any]) -> dict[str, Any] | None:
        """Process one JSON-RPC 2.0 request dict and return response dict (or None for notifications)."""
        req_id = req.get("id")
        method = str(req.get("method") or "")

        if method.startswith("notifications/"):
            return None

        if method == "initialize":
            result: Any = {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            }
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": TOOLS}
        elif method == "tools/call":
            params = req.get("params") or {}
            tool_name = str(params.get("name") or "")
            tool_args = params.get("arguments") or {}
            try:
                text = self._call_tool(tool_name, tool_args)
                result = {"content": [{"type": "text", "text": text}], "isError": False}
            except KeyError as exc:
                result = {"content": [{"type": "text", "text": str(exc)}], "isError": True}
            except Exception as exc:
                result = {
                    "content": [{"type": "text", "text": f"Error: {exc}"}],
                    "isError": True,
                }
        else:
            if req_id is None:
                return None
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Method not found: {method}"},
            }

        if req_id is None:
            return None
        return {"jsonrpc": "2.0", "id": req_id, "result": result}


def serve_stdio(
    db_path: Path | str | None = None,
    context_dir: Path | str | None = None,
    *,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
) -> int:
    resolved_db = db_path or os.environ.get("LIFEDB_DB") or "./lifedb-out/life.db"
    resolved_ctx = context_dir or os.environ.get("LIFEDB_CONTEXT_DIR")
    server = LifeDBMCPServer(resolved_db, resolved_ctx)

    in_stream = stdin or sys.stdin
    out_stream = stdout or sys.stdout
    if hasattr(in_stream, "reconfigure"):
        in_stream.reconfigure(encoding="utf-8")
    if hasattr(out_stream, "reconfigure"):
        out_stream.reconfigure(encoding="utf-8")

    for raw in in_stream:
        line = raw.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue
        resp = server.handle_request(req)
        if resp is not None:
            out_stream.write(json.dumps(resp, ensure_ascii=False) + "\n")
            out_stream.flush()
    return 0
