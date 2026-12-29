"""Impressão digital leve de estado do painel para polling periódico."""

from __future__ import annotations

import sqlite3
from datetime import datetime

from ..core.config import RuntimeConfig, current_profile_name
from .runtime import Clock, _resolve_config


def _format_fingerprint_tuple(
    *,
    now_loc: datetime,
    today: str,
    post_time: str,
    account: str,
    latest_row: sqlite3.Row | None,
    attempt_count: int,
    max_resolved_at: str | None,
    stuck_attempt_id: int | None,
    stuck_attempt_status: str | None,
    active_cycle_id: int | None,
    cycle_counts: tuple[int, int, int, int] | None,
    active_video_count: int,
    max_active_video_id: int | None,
    sum_active_video_id: int | None,
    sync_row: sqlite3.Row | None,
    pause_row: sqlite3.Row | None,
) -> tuple:
    try:
        hour, minute = map(int, post_time.split(":"))
        post_time_passed = (now_loc.hour, now_loc.minute) >= (hour, minute)
    except ValueError:
        post_time_passed = False
    pause_until_day = pause_row["pause_until_day"] if pause_row is not None else None
    pause_updated_at = pause_row["updated_at"] if pause_row is not None else None
    pause_active = bool(pause_until_day and today < pause_until_day)
    return (
        today,
        post_time_passed,
        post_time,
        account,
        latest_row["id"] if latest_row is not None else None,
        latest_row["status"] if latest_row is not None else None,
        latest_row["finished_at"] if latest_row is not None else None,
        latest_row["observed_at"] if latest_row is not None else None,
        latest_row["resolved_at"] if latest_row is not None else None,
        attempt_count,
        max_resolved_at,
        stuck_attempt_id,
        stuck_attempt_status,
        active_cycle_id,
        cycle_counts,
        active_video_count,
        max_active_video_id,
        sum_active_video_id,
        sync_row["last_attempt_at"] if sync_row is not None else None,
        sync_row["last_success_at"] if sync_row is not None else None,
        sync_row["last_error"] if sync_row is not None else None,
        sync_row["stale"] if sync_row is not None else None,
        pause_until_day,
        pause_updated_at,
        pause_active,
    )


def build_fingerprint_from_snapshot_context(
    conn: sqlite3.Connection,
    *,
    now_loc: datetime,
    today: str,
    post_time: str,
    account: str,
    latest_row: sqlite3.Row | None,
    stuck_row: sqlite3.Row | None,
    active_cycle_id: int | None,
    cycle_counts: tuple[int, int, int, int] | None,
    active_video_count: int,
    max_active_video_id: int | None,
    sum_active_video_id: int | None,
    sync_row: sqlite3.Row | None,
    pause_row: sqlite3.Row | None,
) -> tuple:
    """Deriva a impressão digital de 25 elementos a partir do contexto já carregado do snapshot."""
    meta_row = conn.execute(
        """SELECT
               (SELECT COUNT(*) FROM attempts) AS attempt_count,
               (SELECT resolved_at FROM attempts WHERE resolved_at IS NOT NULL ORDER BY resolved_at DESC LIMIT 1) AS max_resolved_at"""
    ).fetchone()
    return _format_fingerprint_tuple(
        now_loc=now_loc,
        today=today,
        post_time=post_time,
        account=account,
        latest_row=latest_row,
        attempt_count=meta_row["attempt_count"],
        max_resolved_at=meta_row["max_resolved_at"],
        stuck_attempt_id=stuck_row["id"] if stuck_row is not None else None,
        stuck_attempt_status=stuck_row["status"] if stuck_row is not None else None,
        active_cycle_id=active_cycle_id,
        cycle_counts=cycle_counts,
        active_video_count=active_video_count,
        max_active_video_id=max_active_video_id,
        sum_active_video_id=sum_active_video_id,
        sync_row=sync_row,
        pause_row=pause_row,
    )


def get_dashboard_state_fingerprint(
    conn: sqlite3.Connection,
    *,
    clock: Clock | None = None,
    config: RuntimeConfig | None = None,
) -> tuple:
    """Retorna impressão digital leve e somente leitura do estado do banco e do relógio local."""
    cfg = _resolve_config(config)
    clk = clock or Clock(timezone_name=cfg.timezone)
    now_loc = clk.local_now()
    today = now_loc.date().isoformat()
    account = current_profile_name()

    latest_row = conn.execute(
        """SELECT id, status, finished_at, observed_at, resolved_at
           FROM attempts
           ORDER BY id DESC
           LIMIT 1"""
    ).fetchone()
    summary_row = conn.execute(
        """SELECT
               (SELECT COUNT(*) FROM attempts) AS attempt_count,
               (SELECT resolved_at FROM attempts WHERE resolved_at IS NOT NULL ORDER BY resolved_at DESC LIMIT 1) AS max_resolved_at,
               (SELECT id FROM attempts WHERE status = 'claimed' ORDER BY id DESC LIMIT 1) AS claimed_attempt_id,
               (SELECT id FROM attempts WHERE status = 'unknown' ORDER BY id DESC LIMIT 1) AS unknown_attempt_id,
               (SELECT id FROM cycles WHERE completed_at IS NULL ORDER BY id DESC LIMIT 1) AS active_cycle_id"""
    ).fetchone()
    video_row = conn.execute(
        """SELECT COUNT(*) AS active_video_count,
                  MAX(id) AS max_active_video_id,
                  SUM(id) AS sum_active_video_id
           FROM videos
           WHERE active = 1"""
    ).fetchone()
    sync_row = conn.execute(
        """SELECT last_attempt_at, last_success_at, last_error, stale
           FROM sync_metadata
           WHERE id = 1"""
    ).fetchone()
    pause_row = conn.execute(
        """SELECT pause_until_day, updated_at
           FROM profile_settings
           WHERE profile = ?""",
        (account,),
    ).fetchone()

    claimed_id = summary_row["claimed_attempt_id"]
    unknown_id = summary_row["unknown_attempt_id"]
    if claimed_id is not None and (unknown_id is None or claimed_id > unknown_id):
        stuck_attempt_id: int | None = claimed_id
        stuck_attempt_status: str | None = "claimed"
    elif unknown_id is not None:
        stuck_attempt_id = unknown_id
        stuck_attempt_status = "unknown"
    else:
        stuck_attempt_id = None
        stuck_attempt_status = None

    active_cycle_id = summary_row["active_cycle_id"]
    cycle_counts: tuple[int, int, int, int] | None = None
    if active_cycle_id is not None:
        c_row = conn.execute(
            """SELECT COUNT(*) AS total,
                      SUM(CASE WHEN status = 'pending' THEN 1 ELSE 0 END) AS pending,
                      SUM(CASE WHEN status = 'posted' THEN 1 ELSE 0 END) AS posted,
                      SUM(CASE WHEN status = 'skipped' THEN 1 ELSE 0 END) AS skipped
               FROM cycle_items WHERE cycle_id = ?""",
            (active_cycle_id,),
        ).fetchone()
        cycle_counts = (
            c_row["total"] or 0,
            c_row["pending"] or 0,
            c_row["posted"] or 0,
            c_row["skipped"] or 0,
        )

    return _format_fingerprint_tuple(
        now_loc=now_loc,
        today=today,
        post_time=cfg.post_time,
        account=account,
        latest_row=latest_row,
        attempt_count=summary_row["attempt_count"],
        max_resolved_at=summary_row["max_resolved_at"],
        stuck_attempt_id=stuck_attempt_id,
        stuck_attempt_status=stuck_attempt_status,
        active_cycle_id=active_cycle_id,
        cycle_counts=cycle_counts,
        active_video_count=video_row["active_video_count"],
        max_active_video_id=video_row["max_active_video_id"],
        sum_active_video_id=video_row["sum_active_video_id"],
        sync_row=sync_row,
        pause_row=pause_row,
    )
