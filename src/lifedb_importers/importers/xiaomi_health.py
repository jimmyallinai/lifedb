"""Xiaomi Fitness / Mi Health CSV importer (format-only).

Supports two standard CSV layouts:
1. Daily summary CSV: `date,steps,calories,distance_m,sleep_min,hr_avg,hr_min,hr_max`
2. Raw Mi Health key-value sample CSV (`.csv` or `.csv.gz`):
   `Uid,Sid,Key,Time,Value` (JSON payload in `Value`), aggregated per calendar day.

Each day emits one canonical JSONL record (searchable human summary + structured
`meta` with `record_type="health_daily"`), so `lifedb index` automatically populates
the `metrics_health_daily` SQLite table.
"""

from __future__ import annotations

import csv
import gzip
import json
import shutil
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from ..core import schema
from ..core.base import Importer, NormalizeResult, PullResult


def _open_csv_text(path: Path):
    if path.suffix.lower() == ".gz":
        return gzip.open(path, "rt", encoding="utf-8-sig", newline="")
    return path.open("r", encoding="utf-8-sig", newline="")


def _to_int(val) -> int | None:
    if val in (None, ""):
        return None
    try:
        return int(float(val))
    except (TypeError, ValueError):
        return None


def _to_float(val) -> float | None:
    if val in (None, ""):
        return None
    try:
        return round(float(val), 2)
    except (TypeError, ValueError):
        return None


def _parse_csv(path: Path) -> tuple[list[dict], int, int]:
    """Return (daily_dicts, items_seen, items_skipped)."""
    with _open_csv_text(path) as fh:
        reader = csv.DictReader(fh)
        fields = set(reader.fieldnames or [])
        rows = list(reader)

    if "date" in fields:
        out: list[dict] = []
        skipped = 0
        for row in rows:
            day = (row.get("date") or "").strip()
            if not day:
                skipped += 1
                continue
            out.append(
                {
                    "date": day,
                    "steps": _to_int(row.get("steps")),
                    "calories": _to_float(row.get("calories")),
                    "distance_m": _to_float(row.get("distance_m") or row.get("distance")),
                    "sleep_min": _to_int(row.get("sleep_min")),
                    "hr_avg": _to_float(row.get("hr_avg")),
                    "hr_min": _to_float(row.get("hr_min")),
                    "hr_max": _to_float(row.get("hr_max")),
                    "samples_count": _to_int(row.get("samples_count")) or 1,
                }
            )
        return out, len(rows), skipped

    if {"Key", "Time", "Value"}.issubset(fields):
        by_day: dict[str, dict] = defaultdict(
            lambda: {"steps": 0, "calories": 0.0, "distance_m": 0.0, "sleep_min": 0, "hrs": [], "samples": 0}
        )
        skipped = 0
        for row in rows:
            ts_iso = schema.normalize_time(row.get("Time"))
            if not ts_iso:
                skipped += 1
                continue
            day = ts_iso[:10]
            key = (row.get("Key") or "").lower()
            try:
                val = json.loads(row.get("Value") or "{}")
            except json.JSONDecodeError:
                skipped += 1
                continue
            bucket = by_day[day]
            bucket["samples"] += 1
            if "step" in key:
                bucket["steps"] += _to_int(val.get("steps")) or 0
                bucket["calories"] += _to_float(val.get("calories")) or 0.0
                bucket["distance_m"] += _to_float(val.get("distance")) or 0.0
            elif "sleep" in key:
                bucket["sleep_min"] += _to_int(val.get("duration") or val.get("sleep_min")) or 0
            elif "heart" in key or "hr" in key:
                bpm = _to_float(val.get("bpm") or val.get("hr"))
                if bpm:
                    bucket["hrs"].append(bpm)

        out = []
        for day, b in sorted(by_day.items()):
            hrs = b["hrs"]
            out.append(
                {
                    "date": day,
                    "steps": b["steps"] or None,
                    "calories": round(b["calories"], 2) if b["calories"] else None,
                    "distance_m": round(b["distance_m"], 2) if b["distance_m"] else None,
                    "sleep_min": b["sleep_min"] or None,
                    "hr_avg": round(sum(hrs) / len(hrs), 2) if hrs else None,
                    "hr_min": min(hrs) if hrs else None,
                    "hr_max": max(hrs) if hrs else None,
                    "samples_count": b["samples"],
                }
            )
        return out, len(out) + skipped, skipped

    raise ValueError(f"unsupported xiaomi-health CSV columns: {sorted(fields)}")


class XiaomiHealthImporter(Importer):
    name = "xiaomi-health"
    platform = "xiaomi_health"
    display_name = "Xiaomi Fitness / Mi Health CSV"
    entry_kind = "file"
    status = "ready"
    calibration = "verified on synthetic daily-summary and key-value CSV fixtures"

    def auth(self, *, source: str | None = None, **kwargs) -> dict:
        if not source:
            raise ValueError("xiaomi-health requires --source <path to csv or csv.gz>")
        path = Path(source).expanduser().resolve()
        if not path.is_file():
            raise FileNotFoundError(f"xiaomi health file not found: {path}")
        return {"source": path}

    def pull(self, ctx: dict, raw_dir: Path, *, since: str | None = None) -> PullResult:
        raw_dir.mkdir(parents=True, exist_ok=True)
        src: Path = ctx["source"]
        dest = raw_dir / src.name
        if src != dest:
            shutil.copy2(src, dest)
        dailies, _, _ = _parse_csv(dest)
        return PullResult(raw_paths=[dest], source_units=len(dailies))

    def normalize(self, pull: PullResult) -> NormalizeResult:
        records: list[dict] = []
        total_units = total_seen = total_skipped = 0

        for raw_path in pull.raw_paths:
            dailies, seen, skipped = _parse_csv(raw_path)
            total_units += len(dailies)
            total_seen += seen
            total_skipped += skipped
            for d in dailies:
                day = d["date"]
                parts = [f"Health daily summary {day}"]
                if d["steps"] is not None:
                    parts.append(f"steps={d['steps']}")
                if d["sleep_min"] is not None:
                    parts.append(f"sleep={d['sleep_min']}min")
                if d["hr_avg"] is not None:
                    parts.append(f"hr_avg={d['hr_avg']}bpm")
                if d["calories"] is not None:
                    parts.append(f"calories={d['calories']}kcal")
                if d["distance_m"] is not None:
                    parts.append(f"distance={d['distance_m']}m")
                summary = ", ".join(parts)
                meta = dict(d)
                meta["record_type"] = "health_daily"
                records.append(
                    schema.make_record(
                        platform=self.platform,
                        source=self.name,
                        conversation_id="health-daily",
                        conversation_title="Xiaomi Health Daily Metrics",
                        message_id=f"health:{day}",
                        role="metric",
                        text=summary,
                        created_at=f"{day}T00:00:00+00:00",
                        meta=meta,
                    )
                )

        return NormalizeResult(
            records=records,
            units_seen=total_units,
            items_seen=total_seen,
            items_skipped=total_skipped,
        )
