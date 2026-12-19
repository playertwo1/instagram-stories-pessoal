"""Motor estruturado (contrato V1/V2) para leitura segura, publicação confirmada e pausa."""
from __future__ import annotations

import os
import sqlite3
import stat
import subprocess
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Protocol
from zoneinfo import ZoneInfo

from filelock import FileLock

import stories

from . import pipeline
from .sanitizer import classify_error, sanitize_text
from .scheduler_info import get_start_with_windows, inspect_windows_task

CONTRACT_VERSION = 1

_MEDIA_INSPECT_CACHE_MAX = 256
_MEDIA_INSPECT_LOCK = threading.Lock()
_MEDIA_INSPECT_CACHE: dict[tuple[str, int, int], dict] = {}


def clear_media_inspect_cache() -> None:
    """Limpa o cache em memória de inspect_media_file."""
    with _MEDIA_INSPECT_LOCK:
        _MEDIA_INSPECT_CACHE.clear()


def _copy_media_info(info: dict) -> dict:
    copied = dict(info)
    copied['issues'] = list(info.get('issues') or [])
    return copied


class StoryUploadClient(Protocol):
    def video_upload_to_story(
        self,
        path: Path,
        *,
        thumbnail: Path | None = None,
        resize_mode: str = ...,
    ) -> object: ...


@dataclass
class Clock:
    """Relógio injetável para testes determinísticos (inclusive virada de meia-noite)."""
    now_fn: Callable[[], datetime] = stories.local_now

    def local_now(self) -> datetime:
        dt = self.now_fn()
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=ZoneInfo(stories.TIMEZONE))
        return dt

    def utc_now_iso(self) -> str:
        return self.local_now().astimezone(UTC).isoformat(timespec='seconds')


def _format_local_dt(iso_utc: str | None, tz_name: str) -> str | None:
    if not iso_utc:
        return None
    try:
        dt = datetime.fromisoformat(iso_utc)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.astimezone(ZoneInfo(tz_name)).strftime('%d/%m/%Y %H:%M')
    except (ValueError, TypeError, KeyError):
        return None


def _format_local_hhmm(iso_utc: str | None, tz_name: str) -> str | None:
    if not iso_utc:
        return None
    try:
        dt = datetime.fromisoformat(iso_utc)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.astimezone(ZoneInfo(tz_name)).strftime('%H:%M')
    except (ValueError, TypeError, KeyError):
        return None


def inspect_media_file(path: Path) -> dict:
    """Inspeção somente leitura com ffprobe e regras do motor. Nunca altera o original."""
    try:
        st = path.stat()
    except OSError:
        st = None
    if st is None or not stat.S_ISREG(st.st_mode):
        return {
            'checked': False,
            'ok': False,
            'status': 'missing',
            'orientation': 'desconhecida',
            'width': 0,
            'height': 0,
            'rotation': 0,
            'duration': 0.0,
            'size_bytes': 0,
            'codec': None,
            'has_audio': False,
            'issues': ['Arquivo não encontrado no cache local.'],
            'summary': 'Arquivo ausente no cache local',
            'needs_framing': False,
        }
    try:
        resolved = str(path.resolve())
    except OSError:
        resolved = str(path)
    cache_key = (resolved, st.st_mtime_ns, st.st_size)
    with _MEDIA_INSPECT_LOCK:
        cached = _MEDIA_INSPECT_CACHE.get(cache_key)
    if cached is not None:
        return _copy_media_info(cached)

    try:
        data = stories.media_probe(path)
        meta, issues = stories.parse_and_validate_media_probe(path, data)
        width, height, rotation = meta.width, meta.height, meta.rotation
        duration, size_bytes, codec = meta.duration, meta.size_bytes, meta.codec
        if width and height:
            if abs(width / height - stories.MEDIA_TARGET_ASPECT_RATIO) <= stories.MEDIA_ASPECT_TOLERANCE:
                orientation = 'vertical'
            elif width > height:
                orientation = 'horizontal'
            elif width == height:
                orientation = 'quadrado'
            else:
                orientation = 'não 9:16'
        else:
            orientation = 'desconhecida'

        only_aspect_issue = bool(issues) and all('9:16' in item for item in issues)
        ok = len(issues) == 0
        status = 'ok' if ok else ('warning' if only_aspect_issue else 'blocked')
        if ok:
            summary = f'Vídeo vertical · {width} × {height} · {codec.upper() if codec else "MP4"}'
        elif only_aspect_issue:
            summary = f'Vídeo {orientation} ({width} × {height}) · precisa de enquadramento 9:16 antes do envio'
        else:
            summary = '; '.join(issues)
        result = {
            'checked': True,
            'ok': ok,
            'status': status,
            'orientation': orientation,
            'width': width,
            'height': height,
            'rotation': rotation,
            'duration': duration,
            'size_bytes': size_bytes,
            'codec': codec,
            'has_audio': meta.has_audio,
            'issues': issues,
            'summary': summary,
            'needs_framing': orientation != 'vertical',
        }
        with _MEDIA_INSPECT_LOCK:
            if len(_MEDIA_INSPECT_CACHE) >= _MEDIA_INSPECT_CACHE_MAX:
                _MEDIA_INSPECT_CACHE.pop(next(iter(_MEDIA_INSPECT_CACHE)))
            _MEDIA_INSPECT_CACHE[cache_key] = _copy_media_info(result)
        return result
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as exc:
        msg = sanitize_text(str(exc))
        return {
            'checked': True,
            'ok': False,
            'status': 'blocked',
            'orientation': 'desconhecida',
            'width': 0,
            'height': 0,
            'rotation': 0,
            'duration': 0.0,
            'size_bytes': path.stat().st_size if path.exists() else 0,
            'codec': None,
            'has_audio': False,
            'issues': [msg],
            'summary': msg,
            'needs_framing': False,
        }


def compute_next_scheduled_run(
    now_local: datetime,
    post_time: str,
    *,
    pause_until_day: str | None = None,
    today_posted: bool = False,
) -> datetime:
    """Calcula a próxima execução prevista em horário local (sem inventar se bloqueado)."""
    hour, minute = map(int, post_time.split(':'))
    candidate_date = now_local.date()
    if today_posted or (now_local.hour, now_local.minute) >= (hour, minute):
        candidate_date = candidate_date + timedelta(days=1)
    if pause_until_day:
        resume_d = date.fromisoformat(pause_until_day)
        candidate_date = max(candidate_date, resume_d)
    return datetime.combine(candidate_date, time(hour, minute), tzinfo=ZoneInfo(stories.TIMEZONE))


def get_pause_state(
    conn: sqlite3.Connection,
    *,
    profile: str | None = None,
    clock: Clock | None = None,
    post_time: str | None = None,
) -> dict:
    clk = clock or Clock()
    now_loc = clk.local_now()
    today = now_loc.date().isoformat()
    prof = profile or stories.current_profile_name()
    pause_until_day = stories.get_pause_until(conn, profile=prof)
    active = bool(pause_until_day and today < pause_until_day)
    pt = post_time or stories.POST_TIME
    next_dt = compute_next_scheduled_run(now_loc, pt, pause_until_day=pause_until_day if active else None)
    display = None
    if pause_until_day:
        try:
            display = date.fromisoformat(pause_until_day).strftime('%d/%m')
        except ValueError:
            display = pause_until_day
    return {
        'profile': prof,
        'active': active,
        'pause_until_day': pause_until_day if active else None,
        'pause_until_display': display if active else None,
        'next_eligible_local': next_dt.strftime('%d/%m às %H:%M'),
        'next_eligible_iso': next_dt.isoformat(),
    }


def set_pause_until(
    conn: sqlite3.Connection,
    pause_until_day: str,
    *,
    profile: str | None = None,
    clock: Clock | None = None,
) -> dict:
    """Grava pausa durável no SQLite até o início do dia selecionado em Brasília."""
    target_date = date.fromisoformat(pause_until_day)
    clk = clock or Clock()
    now_loc = clk.local_now()
    if target_date <= now_loc.date():
        raise ValueError('Escolha uma data futura para pausar o agendamento.')
    prof = profile or stories.current_profile_name()
    with conn:
        conn.execute(
            '''INSERT INTO profile_settings(profile, pause_until_day, updated_at)
               VALUES(?, ?, ?)
               ON CONFLICT(profile) DO UPDATE SET
                 pause_until_day=excluded.pause_until_day,
                 updated_at=excluded.updated_at''',
            (prof, target_date.isoformat(), clk.utc_now_iso()),
        )
    return get_pause_state(conn, profile=prof, clock=clk)


def clear_pause(conn: sqlite3.Connection, *, profile: str | None = None, clock: Clock | None = None) -> dict:
    """Remove a pausa sem publicar automaticamente."""
    clk = clock or Clock()
    prof = profile or stories.current_profile_name()
    with conn:
        conn.execute(
            '''INSERT INTO profile_settings(profile, pause_until_day, updated_at)
               VALUES(?, NULL, ?)
               ON CONFLICT(profile) DO UPDATE SET
                 pause_until_day=NULL,
                 updated_at=excluded.updated_at''',
            (prof, clk.utc_now_iso()),
        )
    return get_pause_state(conn, profile=prof, clock=clk)


def _format_origin(origin: str | None) -> tuple[str, str]:
    val = (origin or 'legacy').lower()
    if val == 'manual':
        return 'manual', 'Manual'
    if val == 'scheduled':
        return 'scheduled', 'Agendada'
    return 'legacy', 'Legado'


def _summarize_attempt_metadata(row: sqlite3.Row | None, tz_name: str) -> dict | None:
    if row is None:
        return None
    origin_code, _ = _format_origin(row['origin'])
    err_code, _ = classify_error(row['error']) if row['error'] else (None, '')
    return {
        'id': row['id'],
        'status': row['status'],
        'origin': origin_code,
        'effective_day': row['observed_local_day'] or row['local_day'],
        'local_day': row['local_day'],
        'observed_hhmm': _format_local_hhmm(row['observed_at'], tz_name),
        'started_hhmm': _format_local_hhmm(row['started_at'], tz_name),
        'error_code': err_code,
    }


def _format_attempt_status(status: str) -> str:
    return {
        'posted': 'Publicado',
        'failed': 'Falhou antes do envio',
        'unknown': 'Resultado incerto',
        'claimed': 'Em andamento',
    }.get(status, status)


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
) -> dict:
    """Consulta paginada e somente leitura do Histórico diretamente no SQLite (sem disco, ffprobe ou Agendador)."""
    tz_name = timezone or stories.TIMEZONE
    if not _use_precomputed_retry_context:
        clk = clock or Clock()
        today_day = today or clk.local_now().date().isoformat()
        stuck_row = conn.execute(
            "SELECT id FROM attempts WHERE status IN ('claimed', 'unknown') ORDER BY id DESC LIMIT 1"
        ).fetchone()
        today_posted_row = pipeline.find_posted_attempt_for_day(conn, today_day)
        cycle_id = stories.current_cycle(conn)
        next_row = stories.next_video(conn, cycle_id) if cycle_id is not None else None
        next_video_id = next_row['video_id'] if next_row is not None else None

    page = max(1, int(page))
    page_size = max(1, min(100, int(page_size)))
    where_clauses: list[str] = []
    params: list[object] = []
    if status_filter and status_filter != 'all':
        where_clauses.append('a.status = ?')
        params.append(status_filter)
    if date_filter:
        where_clauses.append('COALESCE(a.observed_local_day, a.local_day) = ?')
        params.append(date_filter)
    where_sql = ('WHERE ' + ' AND '.join(where_clauses)) if where_clauses else ''
    total_history = conn.execute(
        f'SELECT COUNT(*) AS n FROM attempts a {where_sql}',
        params,
    ).fetchone()['n']
    offset = (page - 1) * page_size
    hist_rows = conn.execute(
        f'''SELECT a.*, v.filename, v.sha256
            FROM attempts a
            JOIN videos v ON v.id = a.video_id
            {where_sql}
            ORDER BY a.id DESC
            LIMIT ? OFFSET ?''',
        [*params, page_size, offset],
    ).fetchall()

    history_items = []
    for r in hist_rows:
        origin_code, origin_label = _format_origin(r['origin'])
        err_code, err_msg = classify_error(r['error']) if r['error'] else (None, '')
        eff_day = r['observed_local_day'] or r['local_day']
        can_retry = (
            r['status'] == 'failed'
            and stuck_row is None
            and today_posted_row is None
            and next_video_id is not None
            and next_video_id == r['video_id']
        )
        history_items.append({
            'id': r['id'],
            'local_day': r['local_day'],
            'observed_local_day': r['observed_local_day'],
            'effective_day': eff_day,
            'plausible_end_day': r['plausible_end_day'],
            'cycle_id': r['cycle_id'],
            'video_id': r['video_id'],
            'filename': r['filename'],
            'status': r['status'],
            'status_label': _format_attempt_status(r['status']),
            'origin': origin_code,
            'origin_label': origin_label,
            'started_at_utc': r['started_at'],
            'started_at_local': _format_local_dt(r['started_at'], tz_name),
            'started_hhmm': _format_local_hhmm(r['started_at'], tz_name),
            'finished_at_utc': r['finished_at'],
            'observed_at_utc': r['observed_at'],
            'observed_at_local': _format_local_dt(r['observed_at'], tz_name),
            'observed_hhmm': _format_local_hhmm(r['observed_at'], tz_name),
            'resolved_at_utc': r['resolved_at'],
            'story_pk': r['story_pk'],
            'error_code': err_code,
            'error_message': err_msg,
            'framing_mode': r['framing_mode'],
            'can_retry_manual': can_retry,
        })

    return {
        'items': history_items,
        'page': page,
        'page_size': page_size,
        'total': total_history,
        'status_filter': status_filter or 'all',
        'date_filter': date_filter,
    }


def _derive_dashboard_state(
    *,
    stuck_row: sqlite3.Row | None,
    today_posted_row: sqlite3.Row | None,
    pause: dict,
    active_count: int,
    has_next_candidate: bool,
    cycle_id: int | None,
    sync_stale: bool,
    schedule: dict,
    now_loc: datetime,
    tz_name: str,
    post_time: str,
) -> tuple[str, str, dict | None, str, str]:
    """Deriva tray_state, tray_label, blocking_reason, today_status e headline a partir dos mesmos predicados."""
    blocking_reason: dict | None = None

    if stuck_row is not None:
        o_code, o_label = _format_origin(stuck_row['origin'])
        blocking_reason = {
            'code': 'uncertain_attempt',
            'attempt_id': stuck_row['id'],
            'status': stuck_row['status'],
            'filename': stuck_row['filename'],
            'local_day': stuck_row['local_day'],
            'plausible_end_day': stuck_row['plausible_end_day'],
            'started_hhmm': _format_local_hhmm(stuck_row['started_at'], tz_name),
            'origin': o_code,
            'origin_label': o_label,
            'message': 'Possivelmente publicado; confira no Instagram antes de tentar novamente.',
        }
        tray_state = 'needs_attention'
        tray_label = 'Aguardando verificação'
        today_status = 'attention'
        headline = 'Precisa de atenção'
    elif today_posted_row is not None:
        hhmm = (
            _format_local_hhmm(
                today_posted_row['observed_at'] or today_posted_row['finished_at'] or today_posted_row['started_at'],
                tz_name,
            )
            or '--:--'
        )
        tray_state = 'ready'
        tray_label = f'Publicado às {hhmm}'
        today_status = 'posted'
        headline = f'Publicado hoje às {hhmm}'
    elif pause['active']:
        tray_state = 'paused'
        tray_label = f'Pausado até {pause["pause_until_display"]}'
        today_status = 'paused'
        headline = f'Pausado até {pause["pause_until_display"]}'
    elif active_count == 0 or not has_next_candidate:
        tray_state = 'no_videos'
        tray_label = 'Sem vídeos'
        today_status = 'idle'
        headline = (
            'Ordem da próxima rodada ainda não definida'
            if (cycle_id is None and active_count > 0)
            else 'Sem vídeos disponíveis na fila'
        )
        if active_count == 0:
            blocking_reason = {
                'code': 'empty_queue',
                'message': 'Nenhum vídeo MP4 ativo no cache local. Sincronize o Google Drive ou adicione arquivos.',
            }
    elif sync_stale:
        tray_state = 'offline'
        tray_label = 'Sem conexão'
        today_status = 'idle'
        headline = 'Fila em cache (última sincronização falhou)'
    elif schedule.get('exists') and schedule.get('enabled') and not schedule.get('timezone_mismatch'):
        next_dt = compute_next_scheduled_run(now_loc, post_time, today_posted=False)
        tray_state = 'ready'
        tray_label = f'Próximo previsto às {post_time}'
        today_status = 'scheduled'
        day_label = 'hoje' if next_dt.date() == now_loc.date() else next_dt.strftime('%d/%m')
        headline = f'Próximo previsto {day_label} às {post_time}'
    else:
        tray_state = 'ready'
        tray_label = 'Pronto'
        today_status = 'idle'
        headline = 'Pronto para prévia e confirmação manual'

    return tray_state, tray_label, blocking_reason, today_status, headline


def get_tray_status_snapshot(
    conn: sqlite3.Connection,
    *,
    clock: Clock | None = None,
    schedule_inspector: Callable[[], dict] | None = None,
    allow_schedule_subprocess: bool = False,
) -> dict:
    """Consulta leve e somente leitura apenas com os campos usados pela bandeja e IncidentTracker."""
    clk = clock or Clock()
    now_loc = clk.local_now()
    today = now_loc.date().isoformat()
    account = stories.current_profile_name()
    tz_name = stories.TIMEZONE

    cycle_id = stories.current_cycle(conn)
    has_next_candidate = False
    if cycle_id is not None:
        has_next_candidate = (
            conn.execute(
                '''SELECT 1
                   FROM cycle_items ci
                   JOIN videos v ON v.id = ci.video_id
                   WHERE ci.cycle_id=? AND ci.status='pending' AND v.active=1
                   LIMIT 1''',
                (cycle_id,),
            ).fetchone()
            is not None
        )

    stuck_row = conn.execute(
        '''SELECT a.*, v.filename
           FROM attempts a JOIN videos v ON v.id = a.video_id
           WHERE a.status IN ('claimed', 'unknown')
           ORDER BY a.id DESC LIMIT 1'''
    ).fetchone()
    today_posted_row = pipeline.find_posted_attempt_for_day(conn, today)
    latest_attempt_row = conn.execute(
        '''SELECT a.*
           FROM attempts a
           ORDER BY a.id DESC LIMIT 1'''
    ).fetchone()
    today_scheduled_row = conn.execute(
        '''SELECT a.*
           FROM attempts a
           WHERE LOWER(COALESCE(a.origin, '')) = 'scheduled'
             AND COALESCE(a.observed_local_day, a.local_day) = ?
           ORDER BY a.id DESC LIMIT 1''',
        (today,),
    ).fetchone()

    sync_row = conn.execute('SELECT stale FROM sync_metadata WHERE id=1').fetchone()
    sync_stale = bool(sync_row['stale']) if sync_row else False
    schedule = (
        schedule_inspector()
        if schedule_inspector is not None
        else inspect_windows_task(expected_timezone=tz_name, allow_subprocess=allow_schedule_subprocess)
    )
    pause = get_pause_state(conn, profile=account, clock=clk)
    active_count = conn.execute('SELECT COUNT(*) AS n FROM videos WHERE active=1').fetchone()['n']

    tray_state, tray_label, blocking_reason, today_status, headline = _derive_dashboard_state(
        stuck_row=stuck_row,
        today_posted_row=today_posted_row,
        pause=pause,
        active_count=active_count,
        has_next_candidate=has_next_candidate,
        cycle_id=cycle_id,
        sync_stale=sync_stale,
        schedule=schedule,
        now_loc=now_loc,
        tz_name=tz_name,
        post_time=stories.POST_TIME,
    )

    return {
        'version': CONTRACT_VERSION,
        'generated_at_utc': clk.utc_now_iso(),
        'timezone': tz_name,
        'local_now': now_loc.isoformat(timespec='seconds'),
        'account': account,
        'tray_state': tray_state,
        'tray_label': tray_label,
        'today_status': today_status,
        'headline': headline,
        'cycle': {'id': cycle_id} if cycle_id is not None else None,
        'attempt_summary': {
            'latest': _summarize_attempt_metadata(latest_attempt_row, tz_name),
            'today_scheduled': _summarize_attempt_metadata(today_scheduled_row, tz_name),
        },
        'pause': pause,
        'blocking_reason': blocking_reason,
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
) -> dict:
    """Consulta 100% somente leitura e sem efeitos colaterais para a bandeja e o painel."""
    clk = clock or Clock()
    now_loc = clk.local_now()
    today = now_loc.date().isoformat()
    vdir = video_dir or stories.VIDEO_DIR
    proj_root = root or stories.ROOT
    sess_path = session_path or stories.SESSION_PATH
    account = stories.current_profile_name()
    tz_name = stories.TIMEZONE

    # 1. Estado da rodada atual (SEM chamar ensure_cycle!)
    cycle_id = stories.current_cycle(conn)
    cycle_info = None
    remaining_items: list[dict] = []
    unavailable_items: list[dict] = []
    pending_next_cycle: list[dict] = []

    if cycle_id is not None:
        cyc_row = conn.execute('SELECT id, started_at, completed_at FROM cycles WHERE id=?', (cycle_id,)).fetchone()
        rows = conn.execute(
            '''SELECT ci.cycle_id, ci.video_id, ci.position, ci.status, ci.posted_at,
                      v.filename, v.sha256, v.active
               FROM cycle_items ci
               JOIN videos v ON v.id = ci.video_id
               WHERE ci.cycle_id=?
               ORDER BY ci.position''',
            (cycle_id,),
        ).fetchall()
        completed_count = 0
        skipped_count = 0
        existing_files: set[str] = set()
        try:
            with os.scandir(vdir) as entries:
                existing_files = {entry.name for entry in entries if entry.is_file()}
        except OSError:
            existing_files = set()
        for r in rows:
            entry = {
                'cycle_id': r['cycle_id'],
                'video_id': r['video_id'],
                'position': r['position'],
                'status': r['status'],
                'filename': r['filename'],
                'sha256': r['sha256'],
                'active': bool(r['active']),
                'file_exists': r['filename'] in existing_files,
            }
            if r['status'] == 'posted':
                completed_count += 1
            elif r['status'] == 'skipped' or not r['active']:
                skipped_count += 1
                unavailable_items.append(entry)
            else:
                remaining_items.append(entry)

        # Vídeos ativos que entraram depois e só participam da próxima rodada.
        extra_rows = conn.execute(
            '''SELECT v.id, v.filename, v.sha256, v.first_seen_at
               FROM videos v
               WHERE v.active = 1
                 AND v.id NOT IN (SELECT video_id FROM cycle_items WHERE cycle_id=?)
               ORDER BY lower(v.filename)''',
            (cycle_id,),
        ).fetchall()
        for r in extra_rows:
            pending_next_cycle.append({
                'video_id': r['id'],
                'filename': r['filename'],
                'sha256': r['sha256'],
                'first_seen_at': r['first_seen_at'],
            })
        cycle_info = {
            'id': cycle_id,
            'started_at': cyc_row['started_at'] if cyc_row else None,
            'started_at_local': _format_local_dt(cyc_row['started_at'], tz_name) if cyc_row else None,
            'total': len(rows),
            'completed': completed_count,
            'remaining': len(remaining_items),
            'skipped': skipped_count,
        }
    else:
        active_rows = conn.execute(
            'SELECT id, filename, sha256, first_seen_at FROM videos WHERE active=1 ORDER BY lower(filename)'
        ).fetchall()
        for r in active_rows:
            pending_next_cycle.append({
                'video_id': r['id'],
                'filename': r['filename'],
                'sha256': r['sha256'],
                'first_seen_at': r['first_seen_at'],
            })

    # 2. Candidato próximo (somente leitura)
    next_candidate = None
    next_row = stories.next_video(conn, cycle_id) if cycle_id is not None else None
    if next_row is not None:
        source_path = vdir / next_row['filename']
        media_info = (
            inspect_media_file(source_path)
            if probe_media
            else {
                'checked': False,
                'ok': source_path.is_file(),
                'status': 'pending' if source_path.is_file() else 'missing',
                'orientation': 'desconhecida',
                'width': 0,
                'height': 0,
                'rotation': 0,
                'duration': 0.0,
                'size_bytes': source_path.stat().st_size if source_path.is_file() else 0,
                'codec': None,
                'has_audio': False,
                'issues': [] if source_path.is_file() else ['Arquivo não encontrado no cache local.'],
                'summary': 'Verificação pendente' if source_path.is_file() else 'Arquivo ausente no cache local',
                'needs_framing': False,
            }
        )
        next_candidate = {
            'identity': {
                'account': account,
                'cycle_id': next_row['cycle_id'],
                'position': next_row['position'],
                'video_id': next_row['video_id'],
                'original_sha256': next_row['sha256'],
            },
            'cycle_id': next_row['cycle_id'],
            'video_id': next_row['video_id'],
            'position': next_row['position'],
            'total_in_cycle': cycle_info['total'] if cycle_info else 0,
            'filename': next_row['filename'],
            'sha256': next_row['sha256'],
            'path': str(source_path),
            'account': account,
            'media_check': media_info,
        }

    # 3. Bloqueios e tentativas de hoje
    stuck_row = conn.execute(
        '''SELECT a.*, v.filename
           FROM attempts a JOIN videos v ON v.id = a.video_id
           WHERE a.status IN ('claimed', 'unknown')
           ORDER BY a.id DESC LIMIT 1'''
    ).fetchone()
    today_posted_row = pipeline.find_posted_attempt_for_day(conn, today, include_filename=True)
    latest_attempt_row = conn.execute(
        '''SELECT a.*
           FROM attempts a
           ORDER BY a.id DESC LIMIT 1'''
    ).fetchone()
    today_scheduled_row = conn.execute(
        '''SELECT a.*
           FROM attempts a
           WHERE LOWER(COALESCE(a.origin, '')) = 'scheduled'
             AND COALESCE(a.observed_local_day, a.local_day) = ?
           ORDER BY a.id DESC LIMIT 1''',
        (today,),
    ).fetchone()

    # 4. Histórico paginado e filtros
    history_payload = get_history_page(
        conn,
        page=page,
        page_size=page_size,
        status_filter=status_filter,
        date_filter=date_filter,
        timezone=tz_name,
        today=today,
        stuck_row=stuck_row,
        today_posted_row=today_posted_row,
        next_video_id=next_candidate['video_id'] if next_candidate is not None else None,
        _use_precomputed_retry_context=True,
    )

    # 5. Sync cache & schedule & pause
    sync_row = conn.execute('SELECT * FROM sync_metadata WHERE id=1').fetchone()
    last_sync = {
        'last_attempt_at': sync_row['last_attempt_at'] if sync_row else None,
        'last_success_at': sync_row['last_success_at'] if sync_row else None,
        'last_success_local': _format_local_dt(sync_row['last_success_at'], tz_name) if sync_row else None,
        'stale': bool(sync_row['stale']) if sync_row else False,
        'error': sanitize_text(sync_row['last_error'], root=proj_root) if (sync_row and sync_row['last_error']) else None,
    }
    schedule = (
        schedule_inspector()
        if schedule_inspector is not None
        else inspect_windows_task(expected_timezone=tz_name, allow_subprocess=allow_schedule_subprocess)
    )
    schedule['start_with_windows'] = get_start_with_windows(proj_root)
    schedule['configured_post_time'] = stories.POST_TIME
    pause = get_pause_state(conn, profile=account, clock=clk)

    # 6. Estado consolidado e bloqueios
    active_count = conn.execute('SELECT COUNT(*) AS n FROM videos WHERE active=1').fetchone()['n']
    session_missing = not sess_path.is_file()

    tray_state, tray_label, blocking_reason, today_status, headline = _derive_dashboard_state(
        stuck_row=stuck_row,
        today_posted_row=today_posted_row,
        pause=pause,
        active_count=active_count,
        has_next_candidate=next_candidate is not None,
        cycle_id=cycle_id,
        sync_stale=bool(last_sync['stale']),
        schedule=schedule,
        now_loc=now_loc,
        tz_name=tz_name,
        post_time=stories.POST_TIME,
    )

    if session_missing and (blocking_reason is None or blocking_reason.get('code') != 'uncertain_attempt'):
        session_warning = 'Sessão do Instagram ainda não validada neste computador.'
    else:
        session_warning = None

    queue_empty_msg = None
    if cycle_id is None:
        queue_empty_msg = (
            'Ordem da próxima rodada ainda não definida'
            if active_count > 0
            else 'Sem vídeos no cache'
        )

    return {
        'version': CONTRACT_VERSION,
        'generated_at_utc': clk.utc_now_iso(),
        'timezone': tz_name,
        'local_now': now_loc.isoformat(timespec='seconds'),
        'account': account,
        'tray_state': tray_state,
        'tray_label': tray_label,
        'today_status': today_status,
        'headline': headline,
        'cycle': cycle_info,
        'next_candidate': next_candidate,
        'queue': {
            'remaining': remaining_items,
            'unavailable': unavailable_items,
            'pending_next_cycle': pending_next_cycle,
            'empty_message': queue_empty_msg,
        },
        'history': history_payload,
        'attempt_summary': {
            'latest': _summarize_attempt_metadata(latest_attempt_row, tz_name),
            'today_scheduled': _summarize_attempt_metadata(today_scheduled_row, tz_name),
        },
        'schedule': schedule,
        'pause': pause,
        'last_sync': last_sync,
        'blocking_reason': blocking_reason,
        'session_ready': not session_missing,
        'session_warning': session_warning,
    }


def sync_queue(
    conn: sqlite3.Connection,
    *,
    video_dir: Path | None = None,
    lock_path: Path | None = None,
    drive_sync_fn: Callable[[], None] | None = None,
    clock: Clock | None = None,
) -> dict:
    """Sincroniza Drive -> cache e atualiza inventário sob lock, preservando cache em erro de rede."""
    clk = clock or Clock()
    vdir = video_dir or stories.VIDEO_DIR
    lpath = lock_path or (stories.STATE_DIR / 'process.lock')
    lpath.parent.mkdir(parents=True, exist_ok=True)
    sync_fn = drive_sync_fn or stories.sync_drive
    with FileLock(str(lpath), timeout=0):
        sync_res = pipeline.sync_and_record(
            conn,
            drive_sync_fn=sync_fn,
            sync_files_fn=stories.sync_files,
            record_sync_status_fn=stories.record_sync_status,
            video_dir=vdir,
            when_utc_fn=clk.utc_now_iso,
            error_formatter=lambda exc: classify_error(exc)[1],
        )
        if sync_res.ok:
            return {'ok': True, 'count': sync_res.count, 'message': f'Fila atualizada: {sync_res.count} vídeo(s) no cache.'}
        code, msg = classify_error(sync_res.exception or sync_res.error_message or '')
        return {'ok': False, 'code': code, 'message': msg}


def publish_confirmed(
    conn: sqlite3.Connection,
    candidate_identity: dict,
    *,
    allow_during_pause: bool = False,
    do_sync: bool = False,
    drive_sync_fn: Callable[[], None] | None = None,
    uploader: Callable[[Path, Path, str], object] | None = None,
    cl_factory: Callable[[], StoryUploadClient] | None = None,
    clock: Clock | None = None,
    video_dir: Path | None = None,
    work_dir: Path | None = None,
    thumb_dir: Path | None = None,
    lock_path: Path | None = None,
) -> dict:
    """Executa publicação manual estritamente vinculada ao candidato visto na prévia."""
    clk = clock or Clock()
    vdir = video_dir or stories.VIDEO_DIR
    wdir = work_dir or stories.WORK_DIR
    lpath = lock_path or (stories.STATE_DIR / 'process.lock')
    lpath.parent.mkdir(parents=True, exist_ok=True)

    with FileLock(str(lpath), timeout=0):
        if do_sync:
            sync_res = pipeline.sync_and_record(
                conn,
                drive_sync_fn=drive_sync_fn or stories.sync_drive,
                sync_files_fn=stories.sync_files,
                record_sync_status_fn=stories.record_sync_status,
                video_dir=vdir,
                when_utc_fn=clk.utc_now_iso,
                error_formatter=lambda exc: classify_error(exc)[1],
            )
            if not sync_res.ok:
                code, msg = classify_error(sync_res.exception or sync_res.error_message or '')
                return {'ok': False, 'code': code, 'message': msg}

        now_loc = clk.local_now()
        today = now_loc.date().isoformat()
        account = stories.current_profile_name()

        stuck = conn.execute(
            "SELECT id, local_day, status FROM attempts WHERE status IN ('claimed', 'unknown') ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if stuck:
            return {
                'ok': False,
                'code': 'uncertain_attempt',
                'attempt_id': stuck['id'],
                'message': 'Há uma publicação com resultado incerto aguardando verificação no Instagram.',
            }

        pause_state = get_pause_state(conn, profile=account, clock=clk)
        if pause_state['active'] and not allow_during_pause:
            return {
                'ok': False,
                'code': 'paused_confirmation_required',
                'message': f'O agendamento está pausado até {pause_state["pause_until_display"]}. Confirme que deseja publicar agora mantendo a pausa.',
            }

        already = pipeline.find_posted_attempt_for_day(conn, today)
        if already:
            return {
                'ok': False,
                'code': 'already_posted_today',
                'message': 'Já existe um Story publicado e confirmado hoje.',
            }

        if candidate_identity.get('account') != account:
            return {
                'ok': False,
                'code': 'account_changed',
                'message': 'A conta de destino mudou após a prévia. Atualize e confirme novamente.',
            }

        cycle_id = stories.current_cycle(conn)
        item = stories.next_video(conn, cycle_id) if cycle_id is not None else None
        if (
            item is None
            or cycle_id != candidate_identity.get('cycle_id')
            or item['video_id'] != candidate_identity.get('video_id')
            or item['position'] != candidate_identity.get('position')
            or item['sha256'] != candidate_identity.get('original_sha256')
        ):
            return {
                'ok': False,
                'code': 'candidate_changed',
                'message': 'O próximo vídeo da fila mudou após a prévia. Nenhuma publicação foi feita; confira o novo vídeo.',
            }

        source = vdir / item['filename']
        if not source.is_file():
            return {
                'ok': False,
                'code': 'source_missing',
                'message': 'O arquivo original não está mais no cache local. Atualize a fila.',
            }
        actual_orig_sha = stories.sha256_file(source)
        if actual_orig_sha != candidate_identity.get('original_sha256'):
            return {
                'ok': False,
                'code': 'source_modified',
                'message': 'O arquivo foi modificado após a prévia. Atualize e confirme novamente.',
            }

        framed_copy_path_raw = candidate_identity.get('framed_copy_path')
        framed_copy_sha = candidate_identity.get('framed_copy_sha256')
        framing_mode = candidate_identity.get('framing_mode')
        upload_source = source
        expected_upload_sha = actual_orig_sha
        upload_probe_data: dict | None = None
        if framed_copy_path_raw or framed_copy_sha or framing_mode:
            if not framed_copy_path_raw or not framed_copy_sha or framing_mode not in ('fit', 'fill'):
                return {
                    'ok': False,
                    'code': 'framed_copy_invalid',
                    'message': 'Referência de cópia enquadrada incompleta ou inválida. Gere a cópia novamente.',
                }
            framed_path = Path(framed_copy_path_raw)
            if not framed_path.is_file():
                return {
                    'ok': False,
                    'code': 'framed_copy_missing',
                    'message': 'A cópia enquadrada não existe mais. Gere a cópia novamente antes de enviar.',
                }
            if stories.sha256_file(framed_path) != framed_copy_sha:
                return {
                    'ok': False,
                    'code': 'framed_copy_modified',
                    'message': 'A cópia enquadrada foi alterada após a geração. Gere e confirme novamente.',
                }
            try:
                framed_probe_data = stories.media_probe(framed_path)
            except (OSError, RuntimeError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as exc:
                return {
                    'ok': False,
                    'code': 'framed_copy_invalid',
                    'message': 'Cópia enquadrada inválida: ' + str(exc),
                }
            framed_issues = stories.media_validate(framed_path, probe_data=framed_probe_data)
            if framed_issues:
                return {
                    'ok': False,
                    'code': 'framed_copy_invalid',
                    'message': 'Cópia enquadrada inválida: ' + '; '.join(framed_issues),
                }
            upload_source = framed_path
            expected_upload_sha = framed_copy_sha
            upload_probe_data = framed_probe_data

        start_utc = clk.utc_now_iso()
        claim = stories.claim_one(
            conn,
            today,
            scheduled=False,
            origin='manual',
            started_at=start_utc,
            profile=account,
            allow_during_pause=allow_during_pause,
            framed_copy_sha256=framed_copy_sha,
            framing_mode=framing_mode,
        )
        if claim is None:
            return {'ok': False, 'code': 'not_eligible', 'message': 'Nenhum vídeo elegível para publicar hoje.'}
        attempt_id, _ = claim
        thumb_out = (thumb_dir / f'{attempt_id}.jpg') if thumb_dir else None
        result = pipeline.stage_and_upload_attempt(
            conn,
            attempt_id,
            upload_source,
            today,
            work_dir=wdir,
            local_now_fn=clk.local_now,
            media_validate_fn=stories.media_validate,
            media_probe_fn=stories.media_probe,
            video_display_dimensions_fn=stories.video_display_dimensions,
            make_thumbnail_fn=stories.make_thumbnail,
            mark_result_fn=stories.mark_result,
            auth_client_fn=stories.auth_client,
            cl_factory=cl_factory,
            uploader=uploader,
            thumbnail_output=thumb_out,
            expected_sha256=expected_upload_sha,
            sha256_fn=stories.sha256_file,
            utc_now_fn=clk.utc_now_iso,
            error_formatter=lambda exc: classify_error(exc)[1],
            probe_data=upload_probe_data,
        )
        if result.status == 'failed':
            code, msg = classify_error(result.exception or result.error_message or '')
            return {'ok': False, 'code': code, 'status': 'failed', 'attempt_id': attempt_id, 'message': msg}
        if result.status == 'unknown':
            code, _ = classify_error(result.exception or result.error_message or '')
            return {
                'ok': False,
                'code': 'uncertain_result',
                'status': 'unknown',
                'attempt_id': attempt_id,
                'message': 'Não foi possível confirmar a publicação. Confira no aplicativo oficial do Instagram.',
                'detail_code': code,
            }
        return {
            'ok': True,
            'status': 'posted',
            'attempt_id': attempt_id,
            'story_pk': result.story_pk,
            'filename': item['filename'],
            'observed_hhmm': result.observed_local.strftime('%H:%M') if result.observed_local is not None else '',
            'message': f'Publicado: {item["filename"]}',
        }


def resolve_attempt(
    conn: sqlite3.Connection,
    attempt_id: int,
    resolution: str,
    *,
    observed_local_day: str | None = None,
    work_dir: Path | None = None,
    clock: Clock | None = None,
) -> dict:
    """Resolve tentativa específica após verificação humana explícita no Instagram."""
    clk = clock or Clock()
    wdir = work_dir or stories.WORK_DIR
    res = pipeline.resolve_uncertain_attempt(
        conn,
        resolution,
        attempt_id=attempt_id,
        observed_local_day=observed_local_day,
        work_dir=wdir,
        mark_result_fn=stories.mark_result,
        now_utc_fn=clk.utc_now_iso,
    )
    if not res.found:
        return {'ok': False, 'message': 'Tentativa não encontrada ou já resolvida.'}
    if res.status == 'posted':
        return {'ok': True, 'status': 'posted', 'attempt_id': attempt_id, 'message': 'Tentativa confirmada como publicada.'}
    return {'ok': True, 'status': 'failed', 'attempt_id': attempt_id, 'message': 'Tentativa marcada como não publicada; vídeo voltou à fila.'}


def get_protected_framed_hashes(conn: sqlite3.Connection) -> set[str]:
    """Retorna hashes SHA-256 dos vídeos originais com tentativas enquadradas ativas ou incertas."""
    rows = conn.execute(
        '''
        SELECT v.sha256
        FROM attempts a
        JOIN videos v ON v.id = a.video_id
        WHERE a.status IN ('claimed', 'unknown')
          AND a.framed_copy_sha256 IS NOT NULL
        '''
    ).fetchall()
    return {str(r['sha256']) for r in rows if r['sha256']}


class IncidentTracker:
    """Garante no máximo uma notificação por incidente (mesmo após reiniciar o aplicativo)."""

    def __init__(self, conn: sqlite3.Connection, clock: Clock | None = None) -> None:
        self.conn = conn
        self.clock = clock or Clock()

    def pending_notification(self, snapshot: dict) -> dict | None:
        """Retorna um único aviso seguro (sem nome de vídeo/conta) se houver incidente novo."""
        for incident in self._detect_incidents(snapshot):
            key = incident[0]
            row = self.conn.execute('SELECT notified_at FROM ui_incidents WHERE incident_key=?', (key,)).fetchone()
            if not (row and row['notified_at']):
                return self._mark_notified(*incident)
        return None

    def _mark_notified(self, key: str, kind: str, title: str, body: str, target_tab: str) -> dict:
        now_iso = self.clock.utc_now_iso()
        with self.conn:
            self.conn.execute(
                '''INSERT INTO ui_incidents(incident_key, kind, first_seen_at, notified_at)
                   VALUES(?, ?, ?, ?)
                   ON CONFLICT(incident_key) DO UPDATE SET notified_at=excluded.notified_at''',
                (key, kind, now_iso, now_iso),
            )
        return {'incident_key': key, 'kind': kind, 'title': title, 'body': body, 'target_tab': target_tab}

    def _detect_incidents(self, snapshot: dict) -> list[tuple[str, str, str, str, str]]:
        found = [i for i in (self._detect_incident(snapshot), self._detect_scheduled_result(snapshot)) if i]
        return found

    @staticmethod
    def _unfiltered_attempt(snapshot: dict, key: str) -> dict | None:
        summary = snapshot.get('attempt_summary')
        if isinstance(summary, dict):
            attempt = summary.get(key)
            return attempt if isinstance(attempt, dict) else None
        items = (snapshot.get('history') or {}).get('items') or []
        return items[0] if items else None

    def _detect_scheduled_result(self, snapshot: dict) -> tuple[str, str, str, str, str] | None:
        """Envio automático de hoje terminou: avisa uma vez (a tarefa roda sem janela)."""
        latest = self._unfiltered_attempt(snapshot, 'today_scheduled')
        if not latest:
            return None
        today = self.clock.local_now().date().isoformat()
        if latest.get('origin') != 'scheduled' or (latest.get('effective_day') or latest.get('local_day')) != today:
            return None
        hhmm = latest.get('observed_hhmm') or latest.get('started_hhmm') or ''
        when = f' às {hhmm}' if hhmm else ''
        if latest.get('status') == 'posted':
            return (f'posted:{latest["id"]}', 'scheduled_posted', 'Story publicado',
                    f'O Story de hoje foi publicado{when}.', 'history')
        if latest.get('status') == 'failed':
            return (f'failed:{latest["id"]}', 'scheduled_failed', 'Envio automático falhou',
                    f'O envio de hoje{when} não foi feito. Abra o Histórico para ver o motivo.', 'history')
        return None

    def _detect_incident(self, snapshot: dict) -> tuple[str, str, str, str, str] | None:
        block = snapshot.get('blocking_reason') or {}
        code = block.get('code')
        if code == 'uncertain_attempt':
            attempt_id = block.get('attempt_id')
            return (
                f'uncertain:{attempt_id}',
                'uncertain_attempt',
                'Stories Pessoal',
                'Há uma tentativa aguardando sua verificação no aplicativo oficial.',
                'history',
            )
        if code == 'empty_queue':
            cycle_id = (snapshot.get('cycle') or {}).get('id') or 'none'
            return (
                f'empty_queue:{cycle_id}',
                'empty_queue',
                'Stories Pessoal',
                'A fila de vídeos está vazia. Adicione vídeos ou atualize o cache.',
                'queue',
            )
        # Verifica sessão expirada confirmada no último erro de tentativa
        latest = self._unfiltered_attempt(snapshot, 'latest')
        if latest and latest.get('error_code') in ('session_expired', 'two_factor_required', 'challenge_required'):
            return (
                f'session:{latest["id"]}:{latest["error_code"]}',
                'session_expired',
                'Stories Pessoal',
                'A sessão precisa de revisão antes do próximo envio.',
                'history',
            )
        return None
