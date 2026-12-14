"""WeChat Pay CSV bill export importer (format-only).

Handles official WeChat Pay bill exports:
- Skips the leading preamble metadata lines up to the `交易时间,...` header row.
- Parses currency strings (`¥128.50`, `￥42.00`) into exact integer `amount_cents`
  to avoid floating-point rounding drift in ledger queries.
- Emits canonical JSONL records with `meta.record_type = "finance_tx"` so
  `lifedb index` populates the `finance_ledger` SQLite table.
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
import shutil
from decimal import Decimal, InvalidOperation
from pathlib import Path

from ..core import schema
from ..core.base import Importer, NormalizeResult, PullResult

_AMOUNT_CLEAN_RE = re.compile(r"[^\d.\-]")

_DIRECTION_MAP = {
    "支出": "expense",
    "收入": "income",
    "/": "neutral",
    "不计收支": "neutral",
    "expense": "expense",
    "income": "income",
    "neutral": "neutral",
}


def _parse_amount_cents(raw: str) -> int | None:
    cleaned = _AMOUNT_CLEAN_RE.sub("", (raw or "").strip())
    if not cleaned:
        return None
    try:
        return int((Decimal(cleaned) * 100).quantize(Decimal("1")))
    except InvalidOperation:
        return None


def _load_bill_rows(path: Path) -> list[dict]:
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    header_idx = None
    for i, line in enumerate(lines):
        if "交易时间" in line and ("交易对方" in line or "金额" in line):
            header_idx = i
            break
    if header_idx is None:
        raise ValueError("wechat-pay CSV missing header row containing '交易时间'")

    csv_body = "\n".join(lines[header_idx:])
    reader = csv.DictReader(io.StringIO(csv_body))
    rows: list[dict] = []
    for raw in reader:
        cleaned = {
            (k or "").strip(): (v or "").strip()
            for k, v in raw.items()
            if k is not None
        }
        if any(cleaned.values()):
            rows.append(cleaned)
    return rows


class WeChatPayImporter(Importer):
    name = "wechat-pay"
    platform = "wechat_pay"
    display_name = "WeChat Pay Bill Export (CSV)"
    entry_kind = "file"
    status = "ready"
    calibration = "verified on synthetic WeChat Pay CSV export matching official header layout"

    def auth(self, *, source: str | None = None, **kwargs) -> dict:
        if not source:
            raise ValueError("wechat-pay requires --source <path to WeChat Pay bill csv>")
        path = Path(source).expanduser().resolve()
        if not path.is_file():
            raise FileNotFoundError(f"wechat pay bill not found: {path}")
        return {"source": path}

    def pull(self, ctx: dict, raw_dir: Path, *, since: str | None = None) -> PullResult:
        raw_dir.mkdir(parents=True, exist_ok=True)
        src: Path = ctx["source"]
        dest = raw_dir / src.name
        if src != dest:
            shutil.copy2(src, dest)
        rows = _load_bill_rows(dest)
        return PullResult(raw_paths=[dest], source_units=len(rows))

    def normalize(self, pull: PullResult) -> NormalizeResult:
        records: list[dict] = []
        seen = skipped = 0

        for raw_path in pull.raw_paths:
            for idx, row in enumerate(_load_bill_rows(raw_path)):
                seen += 1
                ts_raw = row.get("交易时间", "")
                amount_str = row.get("金额(元)") or row.get("金额") or ""
                amount_cents = _parse_amount_cents(amount_str)
                if not ts_raw or amount_cents is None:
                    skipped += 1
                    continue

                direction_raw = row.get("收/支", "")
                direction = _DIRECTION_MAP.get(direction_raw, "neutral")
                counterparty = row.get("交易对方") or "Unknown"
                category = row.get("交易类型") or "Other"
                product = row.get("商品") or ""
                status = row.get("当前状态") or ""
                note = row.get("备注") or ""
                tx_id = (
                    row.get("交易单号")
                    or hashlib.sha256(f"{ts_raw}|{counterparty}|{amount_cents}|{idx}".encode("utf-8")).hexdigest()[:24]
                ).strip()

                amount_yuan = f"{amount_cents / 100:.2f}"
                summary = f"WeChat Pay [{direction}] CNY {amount_yuan} | {counterparty} | {category}"
                if product and product != "/":
                    summary += f" | {product}"
                if note and note != "/":
                    summary += f" ({note})"

                meta = {
                    "record_type": "finance_tx",
                    "direction": direction,
                    "amount_cents": amount_cents,
                    "currency": "CNY",
                    "counterparty": counterparty,
                    "category": category,
                    "product": product,
                    "status": status,
                    "note": note,
                    "tx_id": tx_id,
                }
                records.append(
                    schema.make_record(
                        platform=self.platform,
                        source=self.name,
                        conversation_id=f"wechat-pay:{counterparty}",
                        conversation_title=counterparty,
                        message_id=tx_id,
                        role="transaction",
                        text=summary,
                        created_at=ts_raw,
                        meta=meta,
                    )
                )

        return NormalizeResult(
            records=records,
            units_seen=seen,
            items_seen=seen,
            items_skipped=skipped,
        )
