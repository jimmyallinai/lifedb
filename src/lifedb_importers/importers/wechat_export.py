"""WeChat exported-file importer (format-only; decryption is out of scope).

Accepts an already-exported/decrypted WeChat message file in `.jsonl`, `.json`,
or `.csv` format. Applies explicit wash-gate skip rules (empty text, raw XML
blobs, media placeholders, short system notices) and accounts for every skipped
item so three-count reconciliation stays exact.
"""

from __future__ import annotations

import csv
import hashlib
import json
import re
import shutil
from pathlib import Path

from ..core import schema
from ..core.base import Importer, NormalizeResult, PullResult

_PLACEHOLDER_RE = re.compile(
    r"^\[(图片|视频|语音|动画表情|表情|位置|名片|红包|转账|通话|视频通话)[^\]]*\]$"
)
_SYSTEM_PHRASES = (
    "撤回了一条消息",
    "你已添加了",
    "以上是打招呼的消息",
    "加入了群聊",
    "修改群名为",
    "开启了朋友验证",
)


def _skip_reason(text: str) -> str | None:
    t = (text or "").strip()
    if not t:
        return "empty"
    if t.startswith(("<msg", "<?xml", "<voicemsg", "<emoji")):
        return "xml_blob"
    if _PLACEHOLDER_RE.match(t):
        return "media_placeholder"
    if len(t) < 120 and any(p in t for p in _SYSTEM_PHRASES):
        return "system_notice"
    return None


def _load_rows(path: Path) -> list[dict]:
    suffix = path.suffix.lower()
    if suffix == ".jsonl":
        rows = []
        with path.open("r", encoding="utf-8-sig") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    rows.append(json.loads(line))
        return rows
    if suffix == ".json":
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if isinstance(data, dict):
            data = data.get("messages") or data.get("records") or []
        if not isinstance(data, list):
            raise ValueError("wechat export JSON must be a list or contain 'messages'")
        return data
    if suffix == ".csv":
        with path.open("r", encoding="utf-8-sig", newline="") as fh:
            return list(csv.DictReader(fh))
    raise ValueError(f"unsupported wechat export format: {path.suffix} (use .jsonl, .json, or .csv)")


class WeChatExportImporter(Importer):
    name = "wechat-export"
    platform = "wechat"
    display_name = "WeChat Export (JSONL/JSON/CSV, format-only)"
    entry_kind = "file"
    status = "ready"
    calibration = "verified on synthetic JSONL/JSON/CSV exports; decryption is out of scope"

    def auth(self, *, source: str | None = None, **kwargs) -> dict:
        if not source:
            raise ValueError("wechat-export requires --source <path to exported jsonl/json/csv>")
        path = Path(source).expanduser().resolve()
        if not path.is_file():
            raise FileNotFoundError(f"wechat export not found: {path}")
        return {"source": path}

    def pull(self, ctx: dict, raw_dir: Path, *, since: str | None = None) -> PullResult:
        raw_dir.mkdir(parents=True, exist_ok=True)
        src: Path = ctx["source"]
        dest = raw_dir / src.name
        if src != dest:
            shutil.copy2(src, dest)
        rows = _load_rows(dest)
        chats = {
            str(r.get("chat_id") or r.get("talker") or r.get("conversation_id") or "default")
            for r in rows
            if isinstance(r, dict)
        }
        return PullResult(
            raw_paths=[dest],
            source_units=len(chats),
            detail={"rows_raw": len(rows)},
        )

    def normalize(self, pull: PullResult) -> NormalizeResult:
        records: list[dict] = []
        chats_seen: set[str] = set()
        seen = skipped = 0

        for raw_path in pull.raw_paths:
            for idx, row in enumerate(_load_rows(raw_path)):
                if not isinstance(row, dict):
                    seen += 1
                    skipped += 1
                    continue
                seen += 1
                chat_id = str(row.get("chat_id") or row.get("talker") or row.get("conversation_id") or "default")
                chats_seen.add(chat_id)
                chat_name = row.get("chat_name") or row.get("display_name") or chat_id
                text = str(row.get("text") or row.get("content") or row.get("strContent") or "").strip()
                if _skip_reason(text) is not None:
                    skipped += 1
                    continue

                is_sender = row.get("is_sender")
                if is_sender in (1, True, "1", "true", "True"):
                    role = "user"
                elif row.get("role"):
                    role = str(row["role"]).lower()
                else:
                    role = "contact"

                ts = row.get("created_at") or row.get("timestamp") or row.get("create_time") or row.get("CreateTime")
                msg_id = str(
                    row.get("message_id")
                    or row.get("msg_svr_id")
                    or row.get("id")
                    or hashlib.sha256(f"{chat_id}|{ts}|{idx}|{text}".encode("utf-8")).hexdigest()[:20]
                )
                sender = row.get("sender") or row.get("sender_name")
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
