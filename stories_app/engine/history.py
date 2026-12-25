"""Consulta paginada e somente leitura do histórico de tentativas."""

from __future__ import annotations

import sqlite3

from ..core.config import RuntimeConfig
from ..core.queries import (
    current_cycle,
    find_posted_for_day,
    find_stuck_attempt,
    format_local_dt,
    format_local_hhmm,
    next_video,
)
from ..sanitizer import classify_error
from .runtime import Clock, _resolve_config
from .status import _format_attempt_status, _format_origin


def get_history_page(
    conn: sqlite3.Connection,
    *,
    page: int = 1,
    page_size: int = 20,
    status_filter: str | None = None,
    date_filter: str | None = None,
    clock: Clock | None = None,
    timezone: str | None = None,
    today: str | None = None,
    stuck_row: sqlite3.Row | None = None,
    today_posted_row: sqlite3.Row | None = None,
    next_video_id: int | None = None,
    _use_precomputed_retry_context: bool = False,
    config: RuntimeConfig | None = None,
) -> dict:
    """Consulta paginada e somente leitura do Histórico diretamente no SQLite (sem disco, ffprobe ou Agendador)."""
    cfg = _resolve_config(config)
    tz_name = timezone or cfg.timezone
    if not _use_precomputed_retry_context:
        clk = clock or Clock(timezone_name=tz_name)
        today_day = today or clk.local_now().date().isoformat()
        stuck_row = find_stuck_attempt(conn)
        today_posted_row = find_posted_for_day(conn, today_day)
        cycle_id = current_cycle(conn)
        next_row = next_video(conn, cycle_id) if cycle_id is not None else None
        next_video_id = next_row["video_id"] if next_row is not None else None

    norm_page, norm_size = max(1, int(page)), max(1, min(100, int(page_size)))
    where_clauses: list[str] = []
    params: list[object] = []
    if status_filter and status_filter != "all":
        where_clauses.append("a.status = ?")
        params.append(status_filter)
    if date_filter:
        where_clauses.append("COALESCE(a.observed_local_day, a.local_day) = ?")
        params.append(date_filter)
    where_sql = ("WHERE " + " AND ".join(where_clauses)) if where_clauses else ""
    total_history = conn.execute(
        f"SELECT COUNT(*) AS n FROM attempts a {where_sql}", params
    ).fetchone()["n"]
    max_page = max(1, (total_history + norm_size - 1) // norm_size)
    norm_page = min(norm_page, max_page)
    offset = (norm_page - 1) * norm_size
    hist_rows = conn.execute(
        f"""SELECT a.*, v.filename, v.sha256 FROM attempts a JOIN videos v ON v.id = a.video_id
            {where_sql} ORDER BY a.id DESC LIMIT ? OFFSET ?""",
        [*params, norm_size, offset],
    ).fetchall()

    history_items = []
    for r in hist_rows:
        origin_code, origin_label = _format_origin(r["origin"])
        err_code, err_msg = classify_error(r["error"]) if r["error"] else (None, "")
        can_retry = (
            r["status"] == "failed"
            and stuck_row is None
            and today_posted_row is None
            and next_video_id is not None
            and next_video_id == r["video_id"]
        )
        history_items.append(
            {
                "id": r["id"],
                "local_day": r["local_day"],
                "observed_local_day": r["observed_local_day"],
                "effective_day": r["observed_local_day"] or r["local_day"],
                "plausible_end_day": r["plausible_end_day"],
                "cycle_id": r["cycle_id"],
                "video_id": r["video_id"],
                "filename": r["filename"],
                "status": r["status"],
                "status_label": _format_attempt_status(r["status"]),
                "origin": origin_code,
                "origin_label": origin_label,
                "started_at_utc": r["started_at"],
                "started_at_local": format_local_dt(r["started_at"], tz_name),
                "started_hhmm": format_local_hhmm(r["started_at"], tz_name),
                "finished_at_utc": r["finished_at"],
                "observed_at_utc": r["observed_at"],
                "observed_at_local": format_local_dt(r["observed_at"], tz_name),
                "observed_hhmm": format_local_hhmm(r["observed_at"], tz_name),
                "resolved_at_utc": r["resolved_at"],
                "story_pk": r["story_pk"],
                "error_code": err_code,
                "error_message": err_msg,
                "framing_mode": r["framing_mode"],
                "can_retry_manual": can_retry,
            }
        )
    return {
        "items": history_items,
        "page": norm_page,
        "page_size": norm_size,
        "total": total_history,
        "status_filter": status_filter or "all",
        "date_filter": date_filter,
    }
