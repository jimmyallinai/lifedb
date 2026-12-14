import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from lifedb_importers import bench, cli, demo  # noqa: E402
from lifedb_importers.core import schema  # noqa: E402
from lifedb_importers.store import db as store_db  # noqa: E402
from lifedb_importers.store.tokenizer import tokenize_for_fts  # noqa: E402


class StoreAndMCPTest(unittest.TestCase):
    def test_bilingual_tokenizer_handles_2char_cjk_and_english(self):
        toks = tokenize_for_fts("去买手冲咖啡和 SQLite FTS5 笔记").split()
        self.assertIn("咖啡", toks)
        self.assertIn("sqlite", toks)
        self.assertIn("fts5", toks)

    def test_demo_and_strict_readonly_boundary(self):
        with tempfile.TemporaryDirectory() as tmp:
            res = demo.run_demo(Path(tmp))
            self.assertTrue(res["importers_ok"])
            self.assertTrue(res["index"]["ok"])
            self.assertTrue(res["readonly_delete_blocked"])
            self.assertEqual(res["mcp_tools_count"], 6)
            self.assertGreaterEqual(res["mcp_sample_search_hits"], 3)
            self.assertTrue(res["mcp_evidence_verified"])
            self.assertTrue(res["mcp_integrity_ok"])

            # Verify INSERT / UPDATE / DROP are all blocked on readonly connection
            con = store_db.open_readonly(res["db_path"])
            try:
                for stmt in (
                    "DELETE FROM records_life",
                    "DROP TABLE records_life",
                    "UPDATE records_life SET clean_text='tampered'",
                ):
                    with self.assertRaises(sqlite3.OperationalError):
                        con.execute(stmt)
            finally:
                con.close()

    def test_worklog_physical_separation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work_dir = root / "data" / "worklog"
            work_dir.mkdir(parents=True)
            rec = schema.make_record(
                platform="worklog",
                source="codex",
                conversation_id="sess-1",
                conversation_title="refactor",
                message_id="w-1",
                role="assistant",
                text="Refactored SQLite FTS5 indexing loop.",
                created_at="2026-05-15T10:00:00+00:00",
            )
            (work_dir / "2026-05.jsonl").write_text(schema.dump_record(rec) + "\n", encoding="utf-8")

            rep = store_db.index_workspace(root)
            self.assertTrue(rep.ok)
            self.assertEqual(rep.records_life, 0)
            self.assertEqual(rep.records_worklog, 1)
            # Worklog must stay isolated from personal FTS5 searches
            self.assertEqual(store_db.search_memories(rep.db_path, "FTS5"), [])
            # But fetch_raw_evidence still retrieves it verbatim by stable_id
            raw = store_db.fetch_raw_evidence(rep.db_path, rec["id"])
            self.assertIsNotNone(raw)
            self.assertEqual(raw["_table"], "records_worklog")

    def test_verify_cli_detects_injected_and_real_shard_drift(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            demo.run_demo(root)
            self.assertEqual(cli.main(["verify", "--out", str(root)]), 0)
            self.assertEqual(cli.main(["verify", "--out", str(root), "--inject-drift"]), 1)

            # Tamper with a shard (delete 1 line) -> verify must return exit 1
            shard = root / "data" / "wechat" / "2026-05.jsonl"
            lines = shard.read_text(encoding="utf-8").splitlines()
            shard.write_text("\n".join(lines[:-1]) + "\n", encoding="utf-8")
            self.assertEqual(cli.main(["verify", "--out", str(root)]), 1)

    def test_mcp_stdio_subprocess_protocol(self):
        with tempfile.TemporaryDirectory() as tmp:
            res = demo.run_demo(Path(tmp))
            requests = [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "search_memories", "arguments": {"query": "咖啡", "limit": 5}},
                },
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {"name": "get_context_doc", "arguments": {"name": "profile"}},
                },
            ]
            stdin_payload = "\n".join(json.dumps(r, ensure_ascii=False) for r in requests) + "\n"
            proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "lifedb_importers.cli",
                    "mcp",
                    "--db",
                    res["db_path"],
                    "--context-dir",
                    res["context_dir"],
                ],
                input=stdin_payload,
                text=True,
                encoding="utf-8",
                capture_output=True,
                check=True,
            )
            responses = [json.loads(line) for line in proc.stdout.strip().splitlines()]
            self.assertEqual(len(responses), 4)
            self.assertEqual(responses[0]["result"]["serverInfo"]["name"], "lifedb-ro")
            self.assertEqual(len(responses[1]["result"]["tools"]), 6)
            search_res = json.loads(responses[2]["result"]["content"][0]["text"])
            self.assertGreaterEqual(search_res["count"], 1)
            self.assertIn("Synthetic User Profile", responses[3]["result"]["content"][0]["text"])

    def test_benchmark_smoke(self):
        result = bench.run_benchmark(num_records=300, num_queries=20, seed=7)
        self.assertGreater(
            result["lifedb_bilingual_fts5"]["recall_at_5"],
            result["baseline_unicode61"]["recall_at_5"],
        )
        self.assertGreaterEqual(result["lifedb_bilingual_fts5"]["recall_at_5"], 0.90)


if __name__ == "__main__":
    unittest.main()
