#!/usr/bin/env python3
"""Consistent online SQLite backup script (WAL-safe via sqlite3.Connection.backup).

Usage:
  python scripts/backup_db.py [--db PATH] [--out-dir DIR] [--keep N] [--json]
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def _default_db_path() -> Path:
    return Path(
        os.environ.get("CASE_WORKBENCH_DB_PATH", str(REPO_ROOT / "case-workbench.db"))
    ).expanduser().resolve()


def _prune_old_backups(out_dir: Path, keep: int) -> int:
    if keep <= 0:
        return 0
    backups = sorted(
        out_dir.glob("case-workbench-*.db"),
        key=lambda p: (p.stat().st_mtime_ns, p.name),
        reverse=True,
    )
    pruned = 0
    for stale in backups[keep:]:
        try:
            stale.unlink()
            pruned += 1
        except OSError:
            pass
    return pruned


def backup_sqlite_db(db_path: Path, out_dir: Path, *, keep: int = 14) -> dict[str, object]:
    src_path = db_path.expanduser().resolve()
    if not src_path.is_file():
        raise FileNotFoundError(f"source database not found: {src_path}")

    target_dir = out_dir.expanduser().resolve()
    target_dir.mkdir(parents=True, exist_ok=True)

    now = datetime.now(timezone.utc)
    stamp = now.strftime("%Y%m%d-%H%M%S-%f")
    final_path = target_dir / f"case-workbench-{stamp}.db"
    tmp_path = target_dir / f"case-workbench-{stamp}.db.tmp"

    src_uri = f"file:{src_path}?mode=ro"
    src_conn = sqlite3.connect(src_uri, uri=True, timeout=30.0)
    dst_conn: sqlite3.Connection | None = None
    try:
        dst_conn = sqlite3.connect(str(tmp_path), timeout=30.0)
        src_conn.backup(dst_conn)
        dst_conn.commit()
    except Exception:
        if dst_conn is not None:
            dst_conn.close()
            dst_conn = None
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise
    finally:
        src_conn.close()
        if dst_conn is not None:
            dst_conn.close()

    check_conn = sqlite3.connect(f"file:{tmp_path}?mode=ro", uri=True, timeout=15.0)
    try:
        row = check_conn.execute("PRAGMA quick_check").fetchone()
        check_result = str(row[0]) if row else "unknown"
    finally:
        check_conn.close()

    if check_result.lower() != "ok":
        tmp_path.unlink(missing_ok=True)
        raise RuntimeError(f"backup quick_check failed: {check_result}")

    os.replace(tmp_path, final_path)
    size_bytes = final_path.stat().st_size
    pruned_count = _prune_old_backups(target_dir, keep)
    return {
        "source_db": str(src_path),
        "backup_path": str(final_path),
        "size_bytes": size_bytes,
        "quick_check": check_result,
        "pruned_count": pruned_count,
        "created_at": now.isoformat(),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Online WAL-safe SQLite backup for case-workbench")
    parser.add_argument("--db", type=Path, default=None, help="Source SQLite DB path")
    parser.add_argument("--out-dir", type=Path, default=None, help="Backup output directory")
    parser.add_argument("--keep", type=int, default=14, help="Keep latest N backups (<=0 keeps all)")
    parser.add_argument("--json", action="store_true", help="Emit JSON summary")
    args = parser.parse_args(argv)

    db_path = (args.db or _default_db_path()).expanduser().resolve()
    out_dir = (args.out_dir or (db_path.parent / "backups")).expanduser().resolve()
    try:
        summary = backup_sqlite_db(db_path, out_dir, keep=args.keep)
    except Exception as exc:  # noqa: BLE001
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        else:
            print(f"backup failed: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps({"ok": True, **summary}, ensure_ascii=False))
    else:
        print(
            f"backup ok: {summary['backup_path']} "
            f"({summary['size_bytes']} bytes, quick_check={summary['quick_check']}, pruned={summary['pruned_count']})"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
