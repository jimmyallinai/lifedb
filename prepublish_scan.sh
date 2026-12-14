#!/usr/bin/env bash
# Pre-publish personal-data & credential scan.
# Uses generic PII/secret regexes plus an optional gitignored
# `.prepublish_blocklist.local` (one regex per line) so real identifiers
# never need to be stored in version control.
set -euo pipefail
cd "$(dirname "$0")"
exec python3 scripts/prepublish_scan.py "$@"
