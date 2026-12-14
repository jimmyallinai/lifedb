import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from lifedb_importers.core import pipeline, registry  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"


class NewImportersTest(unittest.TestCase):
    def test_wechat_export_and_idempotency(self):
        src = FIXTURES / "wechat" / "messages.jsonl"
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            imp = registry.get("wechat-export")
            rep1 = pipeline.run_import(imp, source=str(src), out_root=out)
            self.assertTrue(rep1["ok"])
            self.assertEqual(rep1["units_seen"], 2)
            self.assertEqual(rep1["records_written"], 3)
            self.assertEqual(rep1["items_skipped"], 3)

            shard = out / "data" / "wechat" / "2026-05.jsonl"
            first_bytes = shard.read_bytes()
            rep2 = pipeline.run_import(imp, source=str(src), out_root=out)
            self.assertTrue(rep2["ok"])
            self.assertEqual(shard.read_bytes(), first_bytes)

    def test_qqnt_export_json_and_txt(self):
        imp = registry.get("qqnt-export")
        with tempfile.TemporaryDirectory() as tmp:
            out_json = Path(tmp) / "json_run"
            rep_j = pipeline.run_import(imp, source=str(FIXTURES / "qqnt" / "chat_export.json"), out_root=out_json)
            self.assertTrue(rep_j["ok"])
            self.assertEqual(rep_j["records_written"], 2)
            self.assertEqual(rep_j["items_skipped"], 1)

            out_txt = Path(tmp) / "txt_run"
            rep_t = pipeline.run_import(imp, source=str(FIXTURES / "qqnt" / "chat_export.txt"), out_root=out_txt)
            self.assertTrue(rep_t["ok"])
            self.assertEqual(rep_t["records_written"], 2)
            self.assertEqual(rep_t["items_skipped"], 1)

    def test_xiaomi_health_daily_and_kv_csv(self):
        imp = registry.get("xiaomi-health")
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "daily"
            rep = pipeline.run_import(imp, source=str(FIXTURES / "xiaomi_health" / "daily_metrics.csv"), out_root=out)
            self.assertTrue(rep["ok"])
            self.assertEqual(rep["records_written"], 3)
            lines = (out / "data" / "xiaomi_health" / "2026-05.jsonl").read_text(encoding="utf-8").splitlines()
            rec0 = json.loads(lines[0])
            self.assertEqual(rec0["meta"]["record_type"], "health_daily")
            self.assertEqual(rec0["meta"]["steps"], 9420)

            # Also verify raw key-value sample CSV layout
            kv_csv = Path(tmp) / "kv_samples.csv"
            kv_csv.write_text(
                "Uid,Sid,Key,Time,Value\n"
                'u1,s1,steps,1778400000,"{""steps"": 5200, ""calories"": 210, ""distance"": 3800}"\n'
                'u1,s1,heart_rate,1778403600,"{""bpm"": 66}"\n'
                'u1,s1,heart_rate,1778407200,"{""bpm"": 74}"\n'
                'u1,s1,sleep,1778410800,"{""duration"": 440}"\n',
                encoding="utf-8",
            )
            out_kv = Path(tmp) / "kv"
            rep_kv = pipeline.run_import(imp, source=str(kv_csv), out_root=out_kv)
            self.assertTrue(rep_kv["ok"])
            self.assertEqual(rep_kv["records_written"], 1)

    def test_wechat_pay_bill_csv(self):
        imp = registry.get("wechat-pay")
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            rep = pipeline.run_import(imp, source=str(FIXTURES / "wechat_pay" / "bill_sample.csv"), out_root=out)
            self.assertTrue(rep["ok"])
            self.assertEqual(rep["records_written"], 4)
            self.assertEqual(rep["items_skipped"], 0)
            lines = (out / "data" / "wechat_pay" / "2026-05.jsonl").read_text(encoding="utf-8").splitlines()
            txs = [json.loads(ln)["meta"] for ln in lines]
            expenses = [t["amount_cents"] for t in txs if t["direction"] == "expense"]
            incomes = [t["amount_cents"] for t in txs if t["direction"] == "income"]
            self.assertEqual(sum(expenses), 12450)  # 28.50 + 96.00 = 124.50 CNY
            self.assertEqual(sum(incomes), 4800)


if __name__ == "__main__":
    unittest.main()
