"""Lightweight daily call-count and estimated-USD budget guard for image/video generation."""
from __future__ import annotations

import os
import sqlite3
import threading
from datetime import datetime, timezone
from typing import Any

from .. import db

_BUDGET_LOCK = threading.Lock()

_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS generation_usage_log (
  id                 INTEGER PRIMARY KEY AUTOINCREMENT,
  channel            TEXT NOT NULL,
  provider           TEXT NOT NULL,
  model              TEXT NOT NULL DEFAULT '',
  attempt_count      INTEGER NOT NULL DEFAULT 1,
  estimated_cost_usd REAL NOT NULL DEFAULT 0,
  status             TEXT NOT NULL,
  error_detail       TEXT,
  created_at         TIMESTAMP NOT NULL
)
"""
_INDEX_SQL = "CREATE INDEX IF NOT EXISTS idx_gen_usage_created ON generation_usage_log(created_at, status)"


class BudgetExceededError(RuntimeError):
    """Raised when a generation call would violate daily call or estimated USD limits."""

    def __init__(
        self,
        message: str,
        *,
        limit_type: str,
        current: float | int,
        limit: float | int,
        channel: str,
    ) -> None:
        super().__init__(message)
        self.limit_type = limit_type
        self.current = current
        self.limit = limit
        self.channel = channel


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw.strip())
    except ValueError:
        return default


def daily_call_limit() -> int:
    return _env_int("CASE_WORKBENCH_GEN_DAILY_CALL_LIMIT", 200)


def daily_budget_usd() -> float:
    return _env_float("CASE_WORKBENCH_GEN_DAILY_BUDGET_USD", 50.0)


def max_attempts_per_task() -> int:
    return _env_int("CASE_WORKBENCH_GEN_MAX_ATTEMPTS_PER_TASK", 9)


def estimated_unit_cost_usd(channel: str) -> float:
    if str(channel or "").startswith("video"):
        return max(0.0, _env_float("CASE_WORKBENCH_GEN_VIDEO_EST_USD", 0.30))
    return max(0.0, _env_float("CASE_WORKBENCH_GEN_IMAGE_EST_USD", 0.05))


def _ensure_table(conn: sqlite3.Connection) -> None:
    conn.execute(_TABLE_SQL)
    conn.execute(_INDEX_SQL)


def _today_prefix() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def get_daily_usage_summary(conn: sqlite3.Connection | None = None) -> dict[str, Any]:
    day = _today_prefix()
    owns_conn = conn is None
    active = conn or db.get_conn()
    try:
        _ensure_table(active)
        row = active.execute(
            """
            SELECT
              COUNT(*) AS call_count,
              COALESCE(SUM(attempt_count), 0) AS attempt_count,
              COALESCE(SUM(estimated_cost_usd), 0.0) AS estimated_cost_usd
            FROM generation_usage_log
            WHERE created_at LIKE ? AND status != 'blocked_budget'
            """,
            (f"{day}%",),
        ).fetchone()
        blocked_row = active.execute(
            """
            SELECT COUNT(*) AS blocked_count
            FROM generation_usage_log
            WHERE created_at LIKE ? AND status = 'blocked_budget'
            """,
            (f"{day}%",),
        ).fetchone()
        if owns_conn:
            active.commit()
    finally:
        if owns_conn:
            active.close()

    return {
        "day_utc": day,
        "call_count": int(row["call_count"] or 0) if row else 0,
        "attempt_count": int(row["attempt_count"] or 0) if row else 0,
        "estimated_cost_usd": round(float(row["estimated_cost_usd"] or 0.0) if row else 0.0, 4),
        "blocked_count": int(blocked_row["blocked_count"] or 0) if blocked_row else 0,
        "limits": {
            "daily_call_limit": daily_call_limit(),
            "daily_budget_usd": daily_budget_usd(),
            "max_attempts_per_task": max_attempts_per_task(),
            "image_est_usd": estimated_unit_cost_usd("image_edit"),
            "video_est_usd": estimated_unit_cost_usd("video_submit"),
        },
    }


def enforce_generation_budget(channel: str, provider: str, model: str = "") -> dict[str, Any]:
    """Check daily call/budget limits before issuing an external generation request."""
    call_lim = daily_call_limit()
    usd_lim = daily_budget_usd()
    unit_cost = estimated_unit_cost_usd(channel)

    with _BUDGET_LOCK:
        with db.connect() as conn:
            _ensure_table(conn)
            summary = get_daily_usage_summary(conn)
            now = datetime.now(timezone.utc).isoformat()
            if call_lim > 0 and summary["call_count"] >= call_lim:
                msg = (
                    f"Generation daily call limit reached ({summary['call_count']}/{call_lim}) "
                    f"for channel={channel}. Adjust CASE_WORKBENCH_GEN_DAILY_CALL_LIMIT to override."
                )
                conn.execute(
                    """
                    INSERT INTO generation_usage_log
                      (channel, provider, model, attempt_count, estimated_cost_usd, status, error_detail, created_at)
                    VALUES (?, ?, ?, 0, 0.0, 'blocked_budget', ?, ?)
                    """,
                    (channel, provider, model or "", msg[:500], now),
                )
                conn.commit()
                raise BudgetExceededError(
                    msg,
                    limit_type="daily_call_limit",
                    current=summary["call_count"],
                    limit=call_lim,
                    channel=channel,
                )
            if usd_lim > 0 and (summary["estimated_cost_usd"] + unit_cost) > usd_lim + 1e-9:
                msg = (
                    f"Generation daily estimated budget reached "
                    f"(${summary['estimated_cost_usd']:.2f} + ${unit_cost:.2f} > ${usd_lim:.2f}) "
                    f"for channel={channel}. Adjust CASE_WORKBENCH_GEN_DAILY_BUDGET_USD to override."
                )
                conn.execute(
                    """
                    INSERT INTO generation_usage_log
                      (channel, provider, model, attempt_count, estimated_cost_usd, status, error_detail, created_at)
                    VALUES (?, ?, ?, 0, 0.0, 'blocked_budget', ?, ?)
                    """,
                    (channel, provider, model or "", msg[:500], now),
                )
                conn.commit()
                raise BudgetExceededError(
                    msg,
                    limit_type="daily_budget_usd",
                    current=summary["estimated_cost_usd"],
                    limit=usd_lim,
                    channel=channel,
                )
            return summary


def record_generation_usage(
    channel: str,
    provider: str,
    model: str,
    *,
    attempt_count: int = 1,
    status: str = "ok",
    error_detail: str | None = None,
) -> int:
    """Append one generation usage record with estimated cost."""
    attempts = max(1, int(attempt_count))
    est_cost = round(estimated_unit_cost_usd(channel) * attempts, 4)
    now = datetime.now(timezone.utc).isoformat()
    with _BUDGET_LOCK:
        with db.connect() as conn:
            _ensure_table(conn)
            cur = conn.execute(
                """
                INSERT INTO generation_usage_log
                  (channel, provider, model, attempt_count, estimated_cost_usd, status, error_detail, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(channel),
                    str(provider),
                    str(model or ""),
                    attempts,
                    est_cost,
                    str(status),
                    error_detail[:500] if error_detail else None,
                    now,
                ),
            )
            return int(cur.lastrowid or 0)
