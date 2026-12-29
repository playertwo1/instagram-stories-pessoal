"""Projeção de rodada, candidato seguinte e snapshot completo do painel."""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Callable
from pathlib import Path

from ..core.config import RuntimeConfig
from ..core.queries import current_cycle, format_local_dt, next_video
from .fingerprint import (
    build_fingerprint_from_snapshot_context,
)
from .fingerprint import (
    get_dashboard_state_fingerprint as get_dashboard_state_fingerprint,
)
from .history import get_history_page as get_history_page
from .runtime import Clock, inspect_media_file
from .status import (
    _build_snapshot_envelope,
    _derive_dashboard_status,
    _engine_attr,
    _load_status_context,
)
from .status import (
    get_tray_status_snapshot as get_tray_status_snapshot,
)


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
) -> tuple[
    int | None,
    dict | None,
    list[dict],
    list[dict],
    list[dict],
    set[str],
    int,
    tuple[int, int, int, int] | None,
]:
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
            None,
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
    raw_pending = 0
    raw_posted = 0
    raw_skipped = 0
    for r in rows:
        raw_status = r["status"]
        if raw_status == "pending":
            raw_pending += 1
        elif raw_status == "posted":
            raw_posted += 1
        elif raw_status == "skipped":
            raw_skipped += 1
        entry = {
            "cycle_id": r["cycle_id"],
            "video_id": r["video_id"],
            "position": r["position"],
            "status": raw_status,
            "filename": r["filename"],
            "sha256": r["sha256"],
            "active": bool(r["active"]),
            "file_exists": r["filename"] in existing_files,
        }
        if raw_status == "posted":
            completed_count += 1
        elif raw_status == "skipped" or not r["active"]:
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
    raw_cycle_counts = (len(rows), raw_pending, raw_posted, raw_skipped)
    return (
        cycle_id,
        cycle_info,
        remaining_items,
        unavailable_items,
        pending_next_cycle,
        existing_files,
        mp4_count,
        raw_cycle_counts,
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
    _fingerprint_out: list[tuple] | None = None,
) -> dict:
    """Consulta 100% somente leitura e sem efeitos colaterais para a bandeja e o painel."""
    ctx = _load_status_context(
        conn,
        clock=clock,
        config=config,
        root=root,
        schedule_inspector=schedule_inspector,
        allow_schedule_subprocess=allow_schedule_subprocess,
        include_start_with_windows=True,
    )
    vdir = video_dir or ctx.cfg.video_dir
    sess_path = session_path or ctx.cfg.session_path

    (
        cycle_id,
        cycle_info,
        remaining_items,
        unavailable_items,
        pending_next_cycle,
        existing_files,
        mp4_count,
        raw_cycle_counts,
    ) = _build_cycle_snapshot(conn, vdir, ctx.tz_name)
    if _dir_stats is not None:
        _dir_stats["mp4_count"] = mp4_count
    if _fingerprint_out is not None:
        _fingerprint_out.append(
            build_fingerprint_from_snapshot_context(
                conn,
                now_loc=ctx.now_loc,
                today=ctx.today,
                post_time=ctx.cfg.post_time,
                account=ctx.account,
                latest_row=ctx.latest_attempt_row,
                stuck_row=ctx.stuck_row,
                active_cycle_id=cycle_id,
                cycle_counts=raw_cycle_counts,
                active_video_count=ctx.active_count,
                max_active_video_id=ctx.max_active_video_id,
                sum_active_video_id=ctx.sum_active_video_id,
                sync_row=ctx.sync_row,
                pause_row=ctx.pause_row,
            )
        )
    next_candidate = _build_next_candidate(
        conn,
        cycle_id,
        cycle_info,
        vdir,
        ctx.account,
        probe_media=probe_media,
        existing_files=existing_files,
    )
    history = (
        _engine_attr("get_history_page", get_history_page)(
            conn,
            page=page,
            page_size=page_size,
            status_filter=status_filter,
            date_filter=date_filter,
            timezone=ctx.tz_name,
            stuck_row=ctx.stuck_row,
            today_posted_row=ctx.today_posted_row,
            next_video_id=next_candidate["video_id"]
            if next_candidate is not None
            else None,
            _use_precomputed_retry_context=True,
        )
        if include_history
        else None
    )
    session_missing = not sess_path.is_file()
    status_tuple = _derive_dashboard_status(
        stuck_row=ctx.stuck_row,
        today_posted_row=ctx.today_posted_row,
        pause=ctx.pause,
        active_count=ctx.active_count,
        cycle_id=cycle_id,
        has_next_candidate=next_candidate is not None,
        sync_stale=bool(ctx.last_sync["stale"]),
        schedule=ctx.schedule,
        now_loc=ctx.now_loc,
        post_time=ctx.cfg.post_time,
        tz_name=ctx.tz_name,
        session_missing=session_missing,
    )
    queue_empty_msg = None
    if cycle_id is None:
        queue_empty_msg = (
            "Ordem da próxima rodada ainda não definida"
            if ctx.active_count > 0
            else "Sem vídeos no cache"
        )

    snapshot = _build_snapshot_envelope(
        clk=ctx.clk,
        tz_name=ctx.tz_name,
        now_loc=ctx.now_loc,
        account=ctx.account,
        status_tuple=status_tuple,
        cycle=cycle_info,
        latest_attempt_row=ctx.latest_attempt_row,
        today_scheduled_row=ctx.today_scheduled_row,
        pause=ctx.pause,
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
            "schedule": ctx.schedule,
            "last_sync": ctx.last_sync,
            "session_ready": not session_missing,
            "session_warning": status_tuple[5],
        }
    )
    return snapshot
