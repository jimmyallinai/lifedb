"""QQNT exported chat-log importer (format-only: JSON / JSONL / TXT).

Supports:
- Structured JSON / JSONL exports (e.g. QQNT chat export tools)
- Standard QQ/QQNT plain-text export blocks (`YYYY-MM-DD HH:MM:SS SenderName(ID)`
  followed by one or more message lines)
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from pathlib import Path

from ..core import schema
from ..core.base import Importer, NormalizeResult, PullResult

_TXT_HEADER_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2})\s+(.+?)(?:\(([^)]+)\))?\s*$"
)
_MEDIA_ONLY_RE = re.compile(r"^\[(图片|表情|语音|视频|文件|闪照|戳一戳)\]$")


def _parse_txt(path: Path) -> list[dict]:
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    entries: list[dict] = []
    chat_name = path.stem
    current: dict | None = None

    for line in lines:
        stripped = line.strip()
        if stripped.startswith("消息对象:"):
            chat_name = stripped.split(":", 1)[1].strip() or chat_name
            continue
        m = _TXT_HEADER_RE.match(stripped)
        if m:
            if current is not None:
                entries.append(current)
            ts_str, sender_name, sender_id = m.group(1), m.group(2).strip(), (m.group(3) or "").strip()
            current = {
                "chat_id": chat_name,
                "chat_name": chat_name,
                "timestamp": ts_str,
                "sender": sender_name,
                "sender_id": sender_id,
                "role": "contact",
                "lines": [],
            }
        elif current is not None:
            current["lines"].append(line)

    if current is not None:
        entries.append(current)

    for e in entries:
        e["text"] = "\n".join(e.pop("lines")).strip()
    return entries


def _load_items(path: Path) -> list[dict]:
    suffix = path.suffix.lower()
    if suffix == ".txt":
        return _parse_txt(path)
    if suffix == ".jsonl":
        items = []
        with path.open("r", encoding="utf-8-sig") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    items.append(json.loads(line))
        return items
    if suffix == ".json":
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if isinstance(data, dict):
            chat_id = str(data.get("chat_id") or data.get("peerUid") or path.stem)
            chat_name = data.get("chat_name") or data.get("peerName") or chat_id
            msgs = data.get("messages") or data.get("records") or []
            out = []
            for m in msgs:
                if isinstance(m, dict):
                    merged = dict(m)
                    merged.setdefault("chat_id", chat_id)
                    merged.setdefault("chat_name", chat_name)
                    out.append(merged)
            return out
        if isinstance(data, list):
            return data
        raise ValueError("unsupported qqnt json shape")
    raise ValueError(f"unsupported qqnt export format: {path.suffix} (use .json, .jsonl, or .txt)")


class QQNTExportImporter(Importer):
    name = "qqnt-export"
    platform = "qqnt"
    display_name = "QQNT Chat Export (JSON/JSONL/TXT)"
    entry_kind = "file"
    status = "ready"
    calibration = "verified on synthetic JSON/JSONL/TXT QQNT export fixtures"

    def auth(self, *, source: str | None = None, **kwargs) -> dict:
        if not source:
            raise ValueError("qqnt-export requires --source <path to exported json/jsonl/txt>")
        path = Path(source).expanduser().resolve()
        if not path.is_file():
            raise FileNotFoundError(f"qqnt export not found: {path}")
        return {"source": path}

    def pull(self, ctx: dict, raw_dir: Path, *, since: str | None = None) -> PullResult:
        raw_dir.mkdir(parents=True, exist_ok=True)
        src: Path = ctx["source"]
        dest = raw_dir / src.name
        if src != dest:
            shutil.copy2(src, dest)
        items = _load_items(dest)
        chats = {
            str(item.get("chat_id") or item.get("peerUid") or dest.stem)
            for item in items
            if isinstance(item, dict)
        }
        return PullResult(raw_paths=[dest], source_units=len(chats), detail={"items_raw": len(items)})

    def normalize(self, pull: PullResult) -> NormalizeResult:
        records: list[dict] = []
        chats_seen: set[str] = set()
        seen = skipped = 0

        for raw_path in pull.raw_paths:
            for idx, item in enumerate(_load_items(raw_path)):
                if not isinstance(item, dict):
                    seen += 1
                    skipped += 1
                    continue
                seen += 1
                chat_id = str(item.get("chat_id") or item.get("peerUid") or raw_path.stem)
                chats_seen.add(chat_id)
                chat_name = item.get("chat_name") or item.get("peerName") or chat_id
                text = str(item.get("text") or item.get("content") or "").strip()
                if not text or _MEDIA_ONLY_RE.match(text):
                    skipped += 1
                    continue

                is_self = item.get("is_self") in (True, 1, "1", "true", "True")
                role = "user" if is_self else str(item.get("role") or "contact").lower()
                ts = item.get("created_at") or item.get("timestamp") or item.get("msgTime")
                msg_id = str(
                    item.get("message_id")
                    or item.get("msgId")
                    or hashlib.sha256(f"{chat_id}|{ts}|{idx}|{text}".encode("utf-8")).hexdigest()[:20]
                )
                sender = item.get("sender") or item.get("senderName")
                meta = {"sender": sender} if sender else None
                records.append(
                    schema.make_record(
                        platform=self.platform,
                        source=self.name,
                        conversation_id=chat_id,
                        conversation_title=str(chat_name) if chat_name else None,
                        message_id=msg_id,
                        role=role,
                        text=text,
                        created_at=ts,
                        meta=meta,
                    )
                )

        return NormalizeResult(
            records=records,
            units_seen=len(chats_seen),
            items_seen=seen,
            items_skipped=skipped,
        )
