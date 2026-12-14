"""Importer registry. Adding a platform = one importer class + one entry
here (and one row in registry.json). Core never changes.
"""

from __future__ import annotations

from ..importers.chatgpt_export import ChatGPTExportImporter
from ..importers.doubao_file import DoubaoFileImporter
from ..importers.generic_file import GenericFileImporter
from ..importers.qqnt_export import QQNTExportImporter
from ..importers.wechat_export import WeChatExportImporter
from ..importers.wechat_pay import WeChatPayImporter
from ..importers.xiaomi_health import XiaomiHealthImporter
from .base import Importer

IMPORTERS: dict[str, Importer] = {
    ChatGPTExportImporter.name: ChatGPTExportImporter(),
    DoubaoFileImporter.name: DoubaoFileImporter(),
    GenericFileImporter.name: GenericFileImporter(),
    WeChatExportImporter.name: WeChatExportImporter(),
    QQNTExportImporter.name: QQNTExportImporter(),
    XiaomiHealthImporter.name: XiaomiHealthImporter(),
    WeChatPayImporter.name: WeChatPayImporter(),
}

# Declared roadmap (status shown by `lifedb list`). Not implemented yet.
PLANNED: list[dict] = [
    {"name": "bilibili-api", "platform": "bilibili", "entry_kind": "qr",
     "status": "planned", "note": "QR login + Web API pull"},
    {"name": "douban", "platform": "douban", "entry_kind": "profile",
     "status": "planned", "note": "browser profile reuse; user logs in on official page"},
    {"name": "kimi-file", "platform": "kimi", "entry_kind": "file",
     "status": "planned", "note": "single-conversation export format not yet stabilized"},
]


def get(name: str) -> Importer:
    try:
        return IMPORTERS[name]
    except KeyError:
        raise SystemExit(f"unknown importer: {name} (see `lifedb list`)")
