# Connecting LifeDB Read-Only MCP to AI Clients

LifeDB exposes your local SQLite + FTS5 personal archive over **JSON-RPC 2.0 stdio** with a hard read-only boundary (`?mode=ro` + `PRAGMA query_only = ON`, zero write/delete tools).

First, generate a demo or real database:

```bash
pip install -e .
lifedb demo --out ./lifedb-demo
```

Replace `/ABS/PATH/TO/life.db` below with your database path (e.g. `./lifedb-demo/life.db`), and optionally pass `--context-dir /ABS/PATH/TO/context` to enable `get_context_doc`.

---

## 1. Claude Code

Add via CLI:

```bash
claude mcp add lifedb -- lifedb mcp --db /ABS/PATH/TO/life.db --context-dir /ABS/PATH/TO/context
```

Or add to `~/.claude.json` / `.mcp.json`:

```json
{
  "mcpServers": {
    "lifedb": {
      "command": "lifedb",
      "args": [
        "mcp",
        "--db",
        "/ABS/PATH/TO/life.db",
        "--context-dir",
        "/ABS/PATH/TO/context"
      ]
    }
  }
}
```

---

## 2. Antigravity

Add to `~/.gemini/config/mcp_config.json`:

```json
{
  "mcpServers": {
    "lifedb": {
      "command": "lifedb",
      "args": [
        "mcp",
        "--db",
        "/ABS/PATH/TO/life.db",
        "--context-dir",
        "/ABS/PATH/TO/context"
      ]
    }
  }
}
```

On Windows, if `lifedb` is not on your global `PATH`, point `command` to your Python executable and pass `["-m", "lifedb_importers.cli", "mcp", "--db", "C:/path/to/life.db"]`.

---

## 3. Cursor

Add to `~/.cursor/mcp.json` (global) or `.cursor/mcp.json` (workspace):

```json
{
  "mcpServers": {
    "lifedb": {
      "command": "lifedb",
      "args": [
        "mcp",
        "--db",
        "/ABS/PATH/TO/life.db",
        "--context-dir",
        "/ABS/PATH/TO/context"
      ]
    }
  }
}
```

---

## Available Read-Only Tools

| Tool | Purpose |
| :--- | :--- |
| `search_memories` | BM25-ranked bilingual (CJK + English) FTS5 search with optional `platform`, `date_from`, `date_to` filters |
| `lookup_person` | Cross-platform interaction timeline + optional local markdown mentions for a contact or alias |
| `query_structured_facts` | Verified SQL aggregates (`overview`, `platforms`, `top_contacts`, `health`, `finance`, `runs`) without LLM arithmetic |
| `fetch_raw_evidence` | Exact verbatim primary record lookup by `stable_id` (`sha256:...`) for auditable citations |
| `get_context_doc` | Read user-authored markdown files (e.g. `profile.md`, `now.md`) from `--context-dir` |
| `verify_integrity` | Inspect three-count reconciliation audit logs and FTS5/table row-count parity |

## Verifying the Connection Manually

```bash
printf '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}\n{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}\n' \
  | lifedb mcp --db ./lifedb-demo/life.db
```
