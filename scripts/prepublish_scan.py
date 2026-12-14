#!/usr/bin/env python3
"""Cross-platform pre-publish privacy & credential leak scanner.

Checks tracked/working-tree files against generic secret/PII patterns and an
optional local gitignored `.prepublish_blocklist.local` file (one regex per line).
Exits 1 on any match or stray credential file.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

GENERIC_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("credential_cookie", re.compile(r"(SESSDATA|dbcl2|uamtk|pt_key|bili_jct)=[A-Za-z0-9%_-]{16,}")),
    ("openai_or_github_key", re.compile(r"\b(sk-[A-Za-z0-9]{20,}|ghp_[A-Za-z0-9]{20,}|gho_[A-Za-z0-9]{20,})\b")),
    ("private_key_header", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("wechat_wxid", re.compile(r"\bwxid_[a-z0-9]{8,}\b")),
    ("windows_user_path", re.compile(r"[A-Za-z]:\\Users\\[^\\\s\"']+\\")),
    ("local_drive_lifedb_path", re.compile(r"\b[DE]:\\LifeDB\\", re.IGNORECASE)),
]

STRAY_FILE_PATTERNS = ("*_cookies.json", "*.session", "token.txt", "life.db", "*.sqlite3")
SKIP_DIRS = {".git", ".venv", "venv", "__pycache__", ".pytest_cache", "build", "dist", "lifedb_importers.egg-info"}
SELF_REL = Path("scripts/prepublish_scan.py")


def load_local_blocklist() -> list[tuple[str, re.Pattern[str]]]:
    p = ROOT / ".prepublish_blocklist.local"
    if not p.is_file():
        return []
    out = []
    for i, raw in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        out.append((f"local_blocklist:{i}", re.compile(line)))
    return out


def main() -> int:
    patterns = GENERIC_PATTERNS + load_local_blocklist()
    hits = 0

    for path in sorted(ROOT.rglob("*")):
        rel = path.relative_to(ROOT)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        if path.is_dir():
            continue
        if rel == SELF_REL or rel.name == ".prepublish_blocklist.local":
            continue

        for glob_pat in STRAY_FILE_PATTERNS:
            if path.match(glob_pat):
                print(f"STRAY FILE [{glob_pat}]: {rel}")
                hits += 1

        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue

        for lineno, line in enumerate(text.splitlines(), 1):
            for name, rx in patterns:
                if rx.search(line):
                    print(f"HIT [{name}] {rel}:{lineno}: {line.strip()[:120]}")
                    hits += 1

    if hits == 0:
        print("prepublish scan: clean (0 hits)")
        return 0
    print(f"prepublish scan: FAILED ({hits} hit(s)) - do not publish")
    return 1


if __name__ == "__main__":
    sys.exit(main())
