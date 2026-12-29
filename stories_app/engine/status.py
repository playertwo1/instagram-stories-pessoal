"""Contexto de status, agenda, pausa e snapshot leve da bandeja."""

from __future__ import annotations

import sqlite3
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TypeVar

from ..core.config import RuntimeConfig, current_profile_name
from ..core.queries import (
    current_cycle,
    find_posted_for_day,
    find_stuck_attempt,
    format_local_dt,
    format_local_hhmm,
)
from ..sanitizer import classify_error, sanitize_text
from ..scheduler_info import get_start_with_windows, inspect_windows_task
from .pause import compute_next_scheduled_run, get_pause_state
from .runtime import CONTRACT_VERSION, Clock, _resolve_config

_T = TypeVar("_T")
_ORIGIN_MAP = {"manual": ("manual", "Manual"), "scheduled": ("scheduled", "Agendada")}
_ATTEMPT_STATUS_LABELS = {
    "posted": "Publicado",
    "failed": "Falhou antes do envio",
    "unknown": "Resultado incerto",
    "claimed": "Em andamento",
}


def _engine_attr(name: str, default: _T) -> _T:
    pkg = sys.modules.get("stories_app.engine")
    return getattr(pkg, name, default) if pkg is not None else default


def _format_origin(origin: str | None) -> tuple[str, str]:
    return _ORIGIN_MAP.get((origin or "legacy").lower(), ("legacy", "Legado"))


def _format_attempt_status(status: str) -> str:
    return _ATTEMPT_STATUS_LABELS.get(status, status)


def _summarize_attempt_metadata(row: sqlite3.Row | None, tz_name: str) -> dict | None:
    if row is None:
        return None
    origin_code, _ = _format_origin(row["origin"])
    err_code, _ = classify_error(row["error"]) if row["error"] else (None, "")
    return {
        "id": row["id"],
        "status": row["status"],
        "origin": origin_code,
        "effective_day": row["observed_local_day"] or row["local_day"],
        "local_day": row["local_day"],
        "observed_hhmm": format_local_hhmm(row["observed_at"], tz_name),
        "started_hhmm": format_local_hhmm(row["started_at"], tz_name),
        "error_code": err_code,
    }


def _fetch_snapshot_attempt_and_active_counts(
    conn: sqlite3.Connection,
    today: str,
) -> tuple[sqlite3.Row | None, sqlite3.Row | None, int, int | None, int | None]:
    """Busca a última tentativa, a agendada de hoje e estatísticas de vídeos ativos."""
    latest_attempt_row = conn.execute(
        "SELECT a.* FROM attempts a ORDER BY a.id DESC LIMIT 1"
    ).fetchone()
    today_scheduled_row = conn.execute(
        """SELECT a.* FROM attempts a
           WHERE LOWER(COALESCE(a.origin, '')) = 'scheduled'
             AND COALESCE(a.observed_local_day, a.local_day) = ?
           ORDER BY a.id DESC LIMIT 1""",
        (today,),
    ).fetchone()
    video_row = conn.execute(
        """SELECT COUNT(*) AS active_video_count,
                  MAX(id) AS max_active_video_id,
                  SUM(id) AS sum_active_video_id
           FROM videos WHERE active=1"""
    ).fetchone()
    return (
        latest_attempt_row,
        today_scheduled_row,
        video_row["active_video_count"],
        video_row["max_active_video_id"],
        video_row["sum_active_video_id"],
    )


def _build_snapshot_envelope(
    *,
    clk: Clock,
    tz_name: str,
    now_loc: datetime,
    account: str,
    status_tuple: tuple[str, str, str, str, dict | None, str | None],
    cycle: dict | None,
    latest_attempt_row: sqlite3.Row | None,
    today_scheduled_row: sqlite3.Row | None,
    pause: dict,
) -> dict:
    tray_state, tray_label, today_status, headline, blocking_reason, _ = status_tuple
    return {
        "version": CONTRACT_VERSION,
        "generated_at_utc": clk.utc_now_iso(),
        "timezone": tz_name,
        "local_now": now_loc.isoformat(timespec="seconds"),
        "account": account,
        "tray_state": tray_state,
        "tray_label": tray_label,
        "today_status": today_status,
        "headline": headline,
        "cycle": cycle,
        "attempt_summary": {
            "latest": _summarize_attempt_metadata(latest_attempt_row, tz_name),
            "today_scheduled": _summarize_attempt_metadata(
                today_scheduled_row, tz_name
            ),
        },
        "pause": pause,
        "blocking_reason": blocking_reason,
    }


def _build_sync_and_schedule(
    conn: sqlite3.Connection,
    *,
    proj_root: Path,
    tz_name: str,
    post_time: str,
    account: str,
    clock: Clock,
    config: RuntimeConfig,
    schedule_inspector: Callable[[], dict] | None,
    allow_schedule_subprocess: bool = True,
    include_start_with_windows: bool = True,
) -> tuple[dict, dict, dict, sqlite3.Row | None, sqlite3.Row | None]:
    """Carrega metadados da última sincronização, agendamento do Windows e pausa."""
    sync_row = conn.execute("SELECT * FROM sync_metadata WHERE id=1").fetchone()
    last_sync = {
        "last_attempt_at": sync_row["last_attempt_at"] if sync_row else None,
        "last_success_at": sync_row["last_success_at"] if sync_row else None,
        "last_success_local": format_local_dt(sync_row["last_success_at"], tz_name)
        if sync_row
        else None,
        "stale": bool(sync_row["stale"]) if sync_row else False,
        "error": sanitize_text(sync_row["last_error"], root=proj_root)
        if (sync_row and sync_row["last_error"])
        else None,
    }
    schedule = (
        schedule_inspector()
        if schedule_inspector is not None
        else inspect_windows_task(
            expected_timezone=tz_name,
            expected_post_time=post_time,
            allow_subprocess=allow_schedule_subprocess,
        )
    )
    if (
        isinstance(schedule, dict)
        and "time_mismatch" not in schedule
        and schedule.get("exists")
        and schedule.get("enabled")
        and schedule.get("scheduled_time")
    ):
        schedule["time_mismatch"] = schedule["scheduled_time"] != post_time
    if include_start_with_windows:
        schedule["start_with_windows"] = _engine_attr(
            "get_start_with_windows", get_start_with_windows
        )(proj_root)
        schedule["configured_post_time"] = post_time
    pause_rows: list[sqlite3.Row | None] = []
    pause = get_pause_state(
        conn,
        profile=account,
        clock=clock,
        post_time=post_time,
        config=config,
        _pause_row_out=pause_rows,
    )
    pause_row = pause_rows[0] if pause_rows else None
    return last_sync, schedule, pause, sync_row, pause_row


def _derive_dashboard_status(
    *,
    stuck_row: sqlite3.Row | None,
    today_posted_row: sqlite3.Row | None,
    pause: dict,
    active_count: int,
    cycle_id: int | None,
    has_next_candidate: bool,
    sync_stale: bool,
    schedule: dict,
    now_loc: datetime,
    post_time: str,
    tz_name: str,
    session_missing: bool = False,
) -> tuple[str, str, str, str, dict | None, str | None]:
    """Deriva tray_state, tray_label, today_status, headline, blocking_reason e session_warning."""
    blocking_reason: dict | None = None
    if stuck_row is not None:
        o_code, o_label = _format_origin(stuck_row["origin"])
        blocking_reason = {
            "code": "uncertain_attempt",
            "attempt_id": stuck_row["id"],
            "status": stuck_row["status"],
            "filename": stuck_row["filename"],
            "local_day": stuck_row["local_day"],
            "plausible_end_day": stuck_row["plausible_end_day"],
            "started_hhmm": format_local_hhmm(stuck_row["started_at"], tz_name),
            "origin": o_code,
            "origin_label": o_label,
            "message": "Possivelmente publicado; confira no Instagram antes de tentar novamente.",
        }
        tray_state, tray_label, today_status, headline = (
            "needs_attention",
            "Aguardando verificação",
            "attention",
            "Precisa de atenção",
        )
    elif today_posted_row is not None:
        hhmm = (
            format_local_hhmm(
                today_posted_row["observed_at"]
                or today_posted_row["finished_at"]
                or today_posted_row["started_at"],
                tz_name,
            )
            or "--:--"
        )
        tray_state, tray_label, today_status, headline = (
            "ready",
            f"Publicado às {hhmm}",
            "posted",
            f"Publicado hoje às {hhmm}",
        )
    elif pause["active"]:
        until = pause["pause_until_display"]
        tray_state, tray_label, today_status, headline = (
            "paused",
            f"Pausado até {until}",
            "paused",
            f"Pausado até {until}",
        )
    elif active_count == 0 or not has_next_candidate:
        headline = (
            "Ordem da próxima rodada ainda não definida"
            if (cycle_id is None and active_count > 0)
            else "Sem vídeos disponíveis na fila"
        )
        tray_state, tray_label, today_status = "no_videos", "Sem vídeos", "idle"
        if active_count == 0:
            blocking_reason = {
                "code": "empty_queue",
                "message": "Nenhum vídeo MP4 ativo no cache local. Sincronize o Google Drive ou adicione arquivos.",
            }
    elif sync_stale:
        tray_state, tray_label, today_status, headline = (
            "offline",
            "Sem conexão",
            "idle",
            "Fila em cache (última sincronização falhou)",
        )
    elif (
        schedule.get("exists")
        and schedule.get("enabled")
        and not schedule.get("timezone_mismatch")
    ):
        next_dt = compute_next_scheduled_run(
            now_loc, post_time, today_posted=False, timezone_name=tz_name
        )
        day_label = (
            "hoje" if next_dt.date() == now_loc.date() else next_dt.strftime("%d/%m")
        )
        tray_state, tray_label, today_status, headline = (
            "ready",
            f"Próximo previsto às {post_time}",
            "scheduled",
            f"Próximo previsto {day_label} às {post_time}",
        )
    else:
        tray_state, tray_label, today_status, headline = (
            "ready",
            "Pronto",
            "idle",
            "Pronto para prévia e confirmação manual",
        )

    session_warning = (
        "Sessão do Instagram ainda não validada neste computador."
        if session_missing
        and (
            blocking_reason is None
            or blocking_reason.get("code") != "uncertain_attempt"
        )
        else None
    )
    return (
        tray_state,
        tray_label,
        today_status,
        headline,
        blocking_reason,
        session_warning,
    )


@dataclass(frozen=True)
class _StatusContext:
    cfg: RuntimeConfig
    clk: Clock
    now_loc: datetime
    today: str
    account: str
    tz_name: str
    stuck_row: sqlite3.Row | None
    today_posted_row: sqlite3.Row | None
    latest_attempt_row: sqlite3.Row | None
    today_scheduled_row: sqlite3.Row | None
    active_count: int
    max_active_video_id: int | None
    sum_active_video_id: int | None
    sync_row: sqlite3.Row | None
    pause_row: sqlite3.Row | None
    last_sync: dict
    schedule: dict
    pause: dict


def _load_status_context(
    conn: sqlite3.Connection,
    *,
    clock: Clock | None = None,
    config: RuntimeConfig | None = None,
    root: Path | None = None,
    schedule_inspector: Callable[[], dict] | None = None,
    allow_schedule_subprocess: bool = True,
    include_start_with_windows: bool = True,
) -> _StatusContext:
    """Resolve contexto compartilhado de relógio, tentativas, sync, agenda e pausa."""
    cfg = _resolve_config(config)
    clk = clock or Clock(timezone_name=cfg.timezone)
    now_loc = clk.local_now()
    today = now_loc.date().isoformat()
    account, tz_name = current_profile_name(), cfg.timezone
    proj_root = root or cfg.root

    stuck_row = find_stuck_attempt(conn, include_video=True)
    today_posted_row = find_posted_for_day(conn, today, include_video=True)
    (
        latest_attempt_row,
        today_scheduled_row,
        active_count,
        max_active_video_id,
        sum_active_video_id,
    ) = _fetch_snapshot_attempt_and_active_counts(conn, today)
    last_sync, schedule, pause, sync_row, pause_row = _build_sync_and_schedule(
        conn,
        proj_root=proj_root,
        tz_name=tz_name,
        post_time=cfg.post_time,
        account=account,
        clock=clk,
        config=cfg,
        schedule_inspector=schedule_inspector,
        allow_schedule_subprocess=allow_schedule_subprocess,
        include_start_with_windows=include_start_with_windows,
    )
    return _StatusContext(
        cfg=cfg,
        clk=clk,
        now_loc=now_loc,
        today=today,
        account=account,
        tz_name=tz_name,
        stuck_row=stuck_row,
        today_posted_row=today_posted_row,
        latest_attempt_row=latest_attempt_row,
        today_scheduled_row=today_scheduled_row,
        active_count=active_count,
        max_active_video_id=max_active_video_id,
        sum_active_video_id=sum_active_video_id,
        sync_row=sync_row,
        pause_row=pause_row,
        last_sync=last_sync,
        schedule=schedule,
        pause=pause,
    )


def get_tray_status_snapshot(
    conn: sqlite3.Connection,
    *,
    clock: Clock | None = None,
    schedule_inspector: Callable[[], dict] | None = None,
    allow_schedule_subprocess: bool = False,
    config: RuntimeConfig | None = None,
) -> dict:
    """Consulta leve e somente leitura apenas com os campos usados pela bandeja e IncidentTracker."""
    ctx = _load_status_context(
        conn,
        clock=clock,
        config=config,
        schedule_inspector=schedule_inspector,
        allow_schedule_subprocess=allow_schedule_subprocess,
        include_start_with_windows=False,
    )
    cycle_id = current_cycle(conn)
    has_next_candidate = False
    if cycle_id is not None:
        has_next_candidate = (
            conn.execute(
                """SELECT 1 FROM cycle_items ci JOIN videos v ON v.id = ci.video_id
                   WHERE ci.cycle_id=? AND ci.status='pending' AND v.active=1 LIMIT 1""",
                (cycle_id,),
            ).fetchone()
            is not None
        )
    status_tuple = _derive_dashboard_status(
        stuck_row=ctx.stuck_row,
        today_posted_row=ctx.today_posted_row,
        pause=ctx.pause,
        active_count=ctx.active_count,
        cycle_id=cycle_id,
        has_next_candidate=has_next_candidate,
        sync_stale=bool(ctx.last_sync["stale"]),
        schedule=ctx.schedule,
        now_loc=ctx.now_loc,
        post_time=ctx.cfg.post_time,
        tz_name=ctx.tz_name,
        session_missing=False,
    )
    return _build_snapshot_envelope(
        clk=ctx.clk,
        tz_name=ctx.tz_name,
        now_loc=ctx.now_loc,
        account=ctx.account,
        status_tuple=status_tuple,
        cycle={"id": cycle_id} if cycle_id is not None else None,
        latest_attempt_row=ctx.latest_attempt_row,
        today_scheduled_row=ctx.today_scheduled_row,
        pause=ctx.pause,
    )
