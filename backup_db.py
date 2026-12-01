#!/usr/bin/env python3
"""WAL-safe nightly backup of the checklist SQLite DB.

Uses the sqlite3 backup API so a live writer cannot produce a torn copy.
Keeps the last 30 daily snapshots in ./backups/.
"""
import os
import sqlite3
import sys
from datetime import datetime, timedelta

APP = os.path.dirname(os.path.abspath(__file__))
SRC = os.environ.get("CHECKLIST_DB") or os.path.join(APP, "data.db")
DEST_DIR = os.environ.get("CHECKLIST_BACKUP_DIR") or os.path.join(APP, "backups")
KEEP_DAYS = 30


def main() -> int:
    if not os.path.exists(SRC):
        print(f"source missing: {SRC}", file=sys.stderr)
        return 1
    os.makedirs(DEST_DIR, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = os.path.join(DEST_DIR, f"checklist-{stamp}.db")

    src = sqlite3.connect(f"file:{SRC}?mode=ro", uri=True)
    out = sqlite3.connect(dest)
    with out:
        src.backup(out)
    out.close()
    src.close()

    check = sqlite3.connect(dest)
    ok = check.execute("PRAGMA integrity_check").fetchone()[0]
    check.close()
    if ok != "ok":
        print(f"integrity check failed on {dest}: {ok}", file=sys.stderr)
        return 1

    cutoff = datetime.now() - timedelta(days=KEEP_DAYS)
    removed = 0
    for name in os.listdir(DEST_DIR):
        if not (name.startswith("checklist-") and name.endswith(".db")):
            continue
        path = os.path.join(DEST_DIR, name)
        if datetime.fromtimestamp(os.path.getmtime(path)) < cutoff:
            os.remove(path)
            removed += 1

    print(f"backup ok: {dest} ({os.path.getsize(dest)} bytes), pruned {removed}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
