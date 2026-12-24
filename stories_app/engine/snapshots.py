"""Consultas somente leitura de histórico, bandeja e snapshot do painel."""

from __future__ import annotations

import os
import sqlite3
import sys
from collections.abc import Callable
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
    next_video,
)
from ..sanitizer import classify_error, sanitize_text
from ..scheduler_info import get_start_with_windows, inspect_windows_task
from .pause import compute_next_scheduled_run, get_pause_state
from .runtime import CONTRACT_VERSION, Clock, _resolve_config, inspect_media_file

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
) -> tuple[sqlite3.Row | None, sqlite3.Row | None, int]:
    """Busca a última tentativa, a agendada de hoje e o total de vídeos ativos."""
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
    active_count = conn.execute(
        "SELECT COUNT(*) AS n FROM videos WHERE active=1"
    ).fetchone()["n"]
    return latest_attempt_row, today_scheduled_row, active_count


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


def _scan_video_dir(video_dir: Path) -> tuple[set[str], int]:
    """Varre video_dir em passagem única retornando arquivos regulares e contagem de .mp4."""
    existing_files: set[str] = set()
    mp4_count = 0
    try:
        with _engine_attr("os", os).scandir(video_dir) as entries:
            for entry in entries:
                if entry.is_file():
                    existing_files.add(entry.name)
                    if entry.name.lower().endswith(".mp4") and len(entry.name) > 4:
                        mp4_count += 1
    except OSError:
        return set(), 0
    return existing_files, mp4_count


def _build_cycle_snapshot(
    conn: sqlite3.Connection,
    video_dir: Path,
    tz_name: str,
) -> tuple[int | None, dict | None, list[dict], list[dict], list[dict], set[str], int]:
    """Lê o estado da rodada atual sem criar ciclo (100% somente leitura)."""
    cycle_id = current_cycle(conn)
    remaining_items: list[dict] = []
    unavailable_items: list[dict] = []
    existing_files, mp4_count = _scan_video_dir(video_dir)

    if cycle_id is None:
        active_rows = conn.execute(
            "SELECT id, filename, sha256, first_seen_at FROM videos WHERE active=1 ORDER BY lower(filename)"
        ).fetchall()
        pending_next_cycle = [
            {
                "video_id": r["id"],
                "filename": r["filename"],
                "sha256": r["sha256"],
                "first_seen_at": r["first_seen_at"],
            }
            for r in active_rows
        ]
        return (
            None,
            None,
            remaining_items,
            unavailable_items,
            pending_next_cycle,
            existing_files,
            mp4_count,
        )

    cyc_row = conn.execute(
        "SELECT id, started_at, completed_at FROM cycles WHERE id=?", (cycle_id,)
    ).fetchone()
    rows = conn.execute(
        """SELECT ci.cycle_id, ci.video_id, ci.position, ci.status, ci.posted_at,
                  v.filename, v.sha256, v.active
           FROM cycle_items ci JOIN videos v ON v.id = ci.video_id
           WHERE ci.cycle_id=? ORDER BY ci.position""",
        (cycle_id,),
    ).fetchall()
    completed_count = 0
    skipped_count = 0
    for r in rows:
        entry = {
            "cycle_id": r["cycle_id"],
            "video_id": r["video_id"],
            "position": r["position"],
            "status": r["status"],
            "filename": r["filename"],
            "sha256": r["sha256"],
            "active": bool(r["active"]),
            "file_exists": r["filename"] in existing_files,
        }
        if r["status"] == "posted":
            completed_count += 1
        elif r["status"] == "skipped" or not r["active"]:
            skipped_count += 1
            unavailable_items.append(entry)
        else:
            remaining_items.append(entry)

    # Vídeos ativos que entraram depois e só participam da próxima rodada.
    extra_rows = conn.execute(
        """SELECT v.id, v.filename, v.sha256, v.first_seen_at FROM videos v
           WHERE v.active = 1 AND v.id NOT IN (SELECT video_id FROM cycle_items WHERE cycle_id=?)
           ORDER BY lower(v.filename)""",
        (cycle_id,),
    ).fetchall()
    pending_next_cycle = [
        {
            "video_id": r["id"],
            "filename": r["filename"],
            "sha256": r["sha256"],
            "first_seen_at": r["first_seen_at"],
        }
        for r in extra_rows
    ]
    cycle_info = {
        "id": cycle_id,
        "started_at": cyc_row["started_at"] if cyc_row else None,
        "started_at_local": format_local_dt(cyc_row["started_at"], tz_name)
        if cyc_row
        else None,
        "total": len(rows),
        "completed": completed_count,
        "remaining": len(remaining_items),
        "skipped": skipped_count,
    }
    return (
        cycle_id,
        cycle_info,
        remaining_items,
        unavailable_items,
        pending_next_cycle,
        existing_files,
        mp4_count,
    )


def _build_next_candidate(
    conn: sqlite3.Connection,
    cycle_id: int | None,
    cycle_info: dict | None,
    video_dir: Path,
    account: str,
    *,
    probe_media: bool,
    existing_files: set[str] | None = None,
) -> dict | None:
    """Monta a representação somente leitura do próximo candidato da rodada."""
    next_row = next_video(conn, cycle_id) if cycle_id is not None else None
    if next_row is None:
        return None
    source_path = video_dir / next_row["filename"]
    file_exists = (
        (next_row["filename"] in existing_files)
        if existing_files is not None
        else source_path.is_file()
    )
    if probe_media:
        media_info = _engine_attr("inspect_media_file", inspect_media_file)(source_path)
    else:
        exists = file_exists
        media_info = {
            "checked": False,
            "ok": exists,
            "status": "pending" if exists else "missing",
            "orientation": "desconhecida",
            "width": 0,
            "height": 0,
            "rotation": 0,
            "duration": 0.0,
            "size_bytes": source_path.stat().st_size if exists else 0,
            "codec": None,
            "has_audio": False,
            "issues": [] if exists else ["Arquivo não encontrado no cache local."],
            "summary": "Verificação pendente"
            if exists
            else "Arquivo ausente no cache local",
            "needs_framing": False,
        }
    return {
        "identity": {
            "account": account,
            "cycle_id": next_row["cycle_id"],
            "position": next_row["position"],
            "video_id": next_row["video_id"],
            "original_sha256": next_row["sha256"],
        },
        "cycle_id": next_row["cycle_id"],
        "video_id": next_row["video_id"],
        "position": next_row["position"],
        "total_in_cycle": cycle_info["total"] if cycle_info else 0,
        "filename": next_row["filename"],
        "sha256": next_row["sha256"],
        "path": str(source_path),
        "file_exists": file_exists,
        "account": account,
        "media_check": media_info,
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
) -> tuple[dict, dict, dict]:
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
            expected_timezone=tz_name, allow_subprocess=allow_schedule_subprocess
        )
    )
    schedule["start_with_windows"] = _engine_attr(
        "get_start_with_windows", get_start_with_windows
    )(proj_root)
    schedule["configured_post_time"] = post_time
    pause = get_pause_state(
        conn, profile=account, clock=clock, post_time=post_time, config=config
    )
    return last_sync, schedule, pause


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


def get_tray_status_snapshot(
    conn: sqlite3.Connection,
    *,
    clock: Clock | None = None,
    schedule_inspector: Callable[[], dict] | None = None,
    allow_schedule_subprocess: bool = False,
    config: RuntimeConfig | None = None,
) -> dict:
    """Consulta leve e somente leitura apenas com os campos usados pela bandeja e IncidentTracker."""
    cfg = _resolve_config(config)
    clk = clock or Clock(timezone_name=cfg.timezone)
    now_loc = clk.local_now()
    today = now_loc.date().isoformat()
    account, tz_name = current_profile_name(), cfg.timezone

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

    stuck_row = find_stuck_attempt(conn, include_video=True)
    today_posted_row = find_posted_for_day(conn, today, include_video=True)
    latest_attempt_row, today_scheduled_row, active_count = (
        _fetch_snapshot_attempt_and_active_counts(conn, today)
    )

    sync_row = conn.execute("SELECT stale FROM sync_metadata WHERE id=1").fetchone()
    sync_stale = bool(sync_row["stale"]) if sync_row else False
    schedule = (
        schedule_inspector()
        if schedule_inspector is not None
        else inspect_windows_task(
            expected_timezone=tz_name, allow_subprocess=allow_schedule_subprocess
        )
    )
    pause = get_pause_state(
        conn, profile=account, clock=clk, post_time=cfg.post_time, config=cfg
    )
    status_tuple = _derive_dashboard_status(
        stuck_row=stuck_row,
        today_posted_row=today_posted_row,
        pause=pause,
        active_count=active_count,
        cycle_id=cycle_id,
        has_next_candidate=has_next_candidate,
        sync_stale=sync_stale,
        schedule=schedule,
        now_loc=now_loc,
        post_time=cfg.post_time,
        tz_name=tz_name,
        session_missing=False,
    )
    return _build_snapshot_envelope(
        clk=clk,
        tz_name=tz_name,
        now_loc=now_loc,
        account=account,
        status_tuple=status_tuple,
        cycle={"id": cycle_id} if cycle_id is not None else None,
        latest_attempt_row=latest_attempt_row,
        today_scheduled_row=today_scheduled_row,
        pause=pause,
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


def get_dashboard_snapshot(
    conn: sqlite3.Connection,
    *,
    page: int = 1,
    page_size: int = 20,
    status_filter: str | None = None,
    date_filter: str | None = None,
    video_dir: Path | None = None,
    clock: Clock | None = None,
    schedule_inspector: Callable[[], dict] | None = None,
    probe_media: bool = True,
    allow_schedule_subprocess: bool = True,
    root: Path | None = None,
    session_path: Path | None = None,
    config: RuntimeConfig | None = None,
    include_history: bool = True,
    _dir_stats: dict[str, int] | None = None,
) -> dict:
    """Consulta 100% somente leitura e sem efeitos colaterais para a bandeja e o painel."""
    cfg = _resolve_config(config)
    clk = clock or Clock(timezone_name=cfg.timezone)
    now_loc = clk.local_now()
    today = now_loc.date().isoformat()
    vdir, proj_root, sess_path = (
        video_dir or cfg.video_dir,
        root or cfg.root,
        session_path or cfg.session_path,
    )
    account, tz_name = current_profile_name(), cfg.timezone

    (
        cycle_id,
        cycle_info,
        remaining_items,
        unavailable_items,
        pending_next_cycle,
        existing_files,
        mp4_count,
    ) = _build_cycle_snapshot(conn, vdir, tz_name)
    if _dir_stats is not None:
        _dir_stats["mp4_count"] = mp4_count
    next_candidate = _build_next_candidate(
        conn,
        cycle_id,
        cycle_info,
        vdir,
        account,
        probe_media=probe_media,
        existing_files=existing_files,
    )
    stuck_row = find_stuck_attempt(conn, include_video=True)
    today_posted_row = find_posted_for_day(conn, today, include_video=True)
    latest_attempt_row, today_scheduled_row, active_count = (
        _fetch_snapshot_attempt_and_active_counts(conn, today)
    )
    history = (
        _engine_attr("get_history_page", get_history_page)(
            conn,
            page=page,
            page_size=page_size,
            status_filter=status_filter,
            date_filter=date_filter,
            timezone=tz_name,
            stuck_row=stuck_row,
            today_posted_row=today_posted_row,
            next_video_id=next_candidate["video_id"]
            if next_candidate is not None
            else None,
            _use_precomputed_retry_context=True,
        )
        if include_history
        else None
    )
    last_sync, schedule, pause = _build_sync_and_schedule(
        conn,
        proj_root=proj_root,
        tz_name=tz_name,
        post_time=cfg.post_time,
        account=account,
        clock=clk,
        config=cfg,
        schedule_inspector=schedule_inspector,
        allow_schedule_subprocess=allow_schedule_subprocess,
    )
    session_missing = not sess_path.is_file()
    status_tuple = _derive_dashboard_status(
        stuck_row=stuck_row,
        today_posted_row=today_posted_row,
        pause=pause,
        active_count=active_count,
        cycle_id=cycle_id,
        has_next_candidate=next_candidate is not None,
        sync_stale=bool(last_sync["stale"]),
        schedule=schedule,
        now_loc=now_loc,
        post_time=cfg.post_time,
        tz_name=tz_name,
        session_missing=session_missing,
    )
    queue_empty_msg = None
    if cycle_id is None:
        queue_empty_msg = (
            "Ordem da próxima rodada ainda não definida"
            if active_count > 0
            else "Sem vídeos no cache"
        )

    snapshot = _build_snapshot_envelope(
        clk=clk,
        tz_name=tz_name,
        now_loc=now_loc,
        account=account,
        status_tuple=status_tuple,
        cycle=cycle_info,
        latest_attempt_row=latest_attempt_row,
        today_scheduled_row=today_scheduled_row,
        pause=pause,
    )
    snapshot.update(
        {
            "next_candidate": next_candidate,
            "queue": {
                "remaining": remaining_items,
                "unavailable": unavailable_items,
                "pending_next_cycle": pending_next_cycle,
                "empty_message": queue_empty_msg,
            },
            "history": history,
            "schedule": schedule,
            "last_sync": last_sync,
            "session_ready": not session_missing,
            "session_warning": status_tuple[5],
        }
    )
    return snapshot
