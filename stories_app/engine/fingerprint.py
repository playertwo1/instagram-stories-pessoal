"""Impressão digital leve de estado do painel para polling periódico."""

from __future__ import annotations

import sqlite3

from ..core.config import RuntimeConfig, current_profile_name
from .runtime import Clock, _resolve_config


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
    try:
        hour, minute = map(int, cfg.post_time.split(":"))
        post_time_passed = (now_loc.hour, now_loc.minute) >= (hour, minute)
    except ValueError:
        post_time_passed = False

    row = conn.execute(
        """SELECT
               (SELECT id FROM attempts ORDER BY id DESC LIMIT 1) AS latest_attempt_id,
               (SELECT status FROM attempts ORDER BY id DESC LIMIT 1) AS latest_attempt_status,
               (SELECT finished_at FROM attempts ORDER BY id DESC LIMIT 1) AS latest_attempt_finished_at,
               (SELECT observed_at FROM attempts ORDER BY id DESC LIMIT 1) AS latest_attempt_observed_at,
               (SELECT resolved_at FROM attempts ORDER BY id DESC LIMIT 1) AS latest_attempt_resolved_at,
               (SELECT COUNT(*) FROM attempts) AS attempt_count,
               (SELECT MAX(resolved_at) FROM attempts) AS max_resolved_at,
               (SELECT id FROM attempts WHERE status IN ('claimed', 'unknown') ORDER BY id DESC LIMIT 1) AS stuck_attempt_id,
               (SELECT status FROM attempts WHERE status IN ('claimed', 'unknown') ORDER BY id DESC LIMIT 1) AS stuck_attempt_status,
               (SELECT id FROM cycles WHERE completed_at IS NULL ORDER BY id DESC LIMIT 1) AS active_cycle_id,
               (SELECT COUNT(*) FROM videos WHERE active = 1) AS active_video_count,
               (SELECT MAX(id) FROM videos WHERE active = 1) AS max_active_video_id,
               (SELECT SUM(id) FROM videos WHERE active = 1) AS sum_active_video_id,
               (SELECT last_attempt_at FROM sync_metadata WHERE id = 1) AS sync_last_attempt_at,
               (SELECT last_success_at FROM sync_metadata WHERE id = 1) AS sync_last_success_at,
               (SELECT last_error FROM sync_metadata WHERE id = 1) AS sync_last_error,
               (SELECT stale FROM sync_metadata WHERE id = 1) AS sync_stale,
               (SELECT pause_until_day FROM profile_settings WHERE profile = ?) AS pause_until_day,
               (SELECT updated_at FROM profile_settings WHERE profile = ?) AS pause_updated_at""",
        (account, account),
    ).fetchone()

    active_cycle_id = row["active_cycle_id"]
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

    pause_until_day = row["pause_until_day"]
    pause_active = bool(pause_until_day and today < pause_until_day)
    return (
        today,
        post_time_passed,
        cfg.post_time,
        account,
        row["latest_attempt_id"],
        row["latest_attempt_status"],
        row["latest_attempt_finished_at"],
        row["latest_attempt_observed_at"],
        row["latest_attempt_resolved_at"],
        row["attempt_count"],
        row["max_resolved_at"],
        row["stuck_attempt_id"],
        row["stuck_attempt_status"],
        active_cycle_id,
        cycle_counts,
        row["active_video_count"],
        row["max_active_video_id"],
        row["sum_active_video_id"],
        row["sync_last_attempt_at"],
        row["sync_last_success_at"],
        row["sync_last_error"],
        row["sync_stale"],
        pause_until_day,
        row["pause_updated_at"],
        pause_active,
    )
