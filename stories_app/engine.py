"""Motor estruturado (contrato V1/V2) para leitura segura, publicação confirmada e pausa."""
from __future__ import annotations

import os
import sqlite3
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from filelock import FileLock

from .core.config import (
    RuntimeConfig,
    current_profile_name,
    get_runtime_config,
    runtime_config_from_stories,
)
from .core.config import (
    local_now as _core_local_now,
)
from .core.media import (
    clear_media_inspect_cache as clear_media_inspect_cache,
)
from .core.media import (
    inspect_media_file as _core_inspect_media_file,
)
from .core.media import (
    make_thumbnail as _core_make_thumbnail,
)
from .core.media import (
    media_probe as _core_media_probe,
)
from .core.media import (
    media_probe_and_validate as _core_media_probe_and_validate,
)
from .core.publish import (
    PublishResult,
    StoryUploadClient,
    execute_staged_publish,
    resolve_uncertain_attempt,
)
from .core.publish import (
    auth_client as _core_auth_client,
)
from .core.queries import (
    claim_one,
    current_cycle,
    find_posted_for_day,
    find_stuck_attempt,
    format_local_dt,
    format_local_hhmm,
    get_pause_until,
    next_video,
    sha256_file,
)
from .core.sync import (
    run_sync_sequence,
)
from .core.sync import (
    sync_drive as _core_sync_drive,
)
from .core.sync import (
    sync_files as _core_sync_files,
)
from .sanitizer import classify_error, sanitize_text
from .scheduler_info import get_start_with_windows, inspect_windows_task

CONTRACT_VERSION = 1


def _loaded_stories_module():
    """Retorna o módulo `stories` apenas se já estiver carregado (sem importação circular)."""
    return sys.modules.get('stories')


def _resolve_config(config: RuntimeConfig | None = None) -> RuntimeConfig:
    if config is not None:
        return config
    stories_mod = _loaded_stories_module()
    if stories_mod is not None:
        return runtime_config_from_stories(stories_mod)
    return get_runtime_config()


def _resolve_local_now_fn(config: RuntimeConfig | None = None) -> Callable[[], datetime]:
    if config is None:
        stories_mod = _loaded_stories_module()
        if stories_mod is not None:
            return stories_mod.local_now
    tz = (config or get_runtime_config()).timezone
    return lambda: _core_local_now(tz)


def _resolve_media_probe_fn() -> Callable[[Path], dict]:
    stories_mod = _loaded_stories_module()
    if stories_mod is not None:
        return stories_mod.media_probe
    return _core_media_probe


def _resolve_make_thumbnail_fn(config: RuntimeConfig) -> Callable[..., Path]:
    stories_mod = _loaded_stories_module()
    if stories_mod is not None:
        return stories_mod.make_thumbnail
    return lambda p, output_path=None: _core_make_thumbnail(p, output_path=output_path, config=config)


def _resolve_auth_client_fn(config: RuntimeConfig) -> Callable[[], StoryUploadClient]:
    stories_mod = _loaded_stories_module()
    if stories_mod is not None:
        return stories_mod.auth_client
    return lambda: _core_auth_client(config=config)


def _resolve_drive_sync_fn(config: RuntimeConfig) -> Callable[[], None]:
    stories_mod = _loaded_stories_module()
    if stories_mod is not None:
        return stories_mod.sync_drive
    return lambda: _core_sync_drive(config)


@dataclass
class Clock:
    """Relógio injetável para testes determinísticos (inclusive virada de meia-noite)."""

    now_fn: Callable[[], datetime] | None = None
    timezone_name: str | None = None

    def local_now(self) -> datetime:
        dt = self.now_fn() if self.now_fn is not None else _resolve_local_now_fn()()
        if dt.tzinfo is None:
            tz = self.timezone_name or _resolve_config().timezone
            dt = dt.replace(tzinfo=ZoneInfo(tz))
        return dt

    def utc_now_iso(self) -> str:
        return self.local_now().astimezone(UTC).isoformat(timespec='seconds')


def _format_local_dt(iso_utc: str | None, tz_name: str) -> str | None:
    return format_local_dt(iso_utc, tz_name)


def _format_local_hhmm(iso_utc: str | None, tz_name: str) -> str | None:
    return format_local_hhmm(iso_utc, tz_name)


def inspect_media_file(path: Path) -> dict:
    """Inspeção somente leitura com ffprobe em passagem única. Nunca altera o original."""
    return _core_inspect_media_file(path, probe_fn=_resolve_media_probe_fn())


def compute_next_scheduled_run(
    now_local: datetime,
    post_time: str,
    *,
    pause_until_day: str | None = None,
    today_posted: bool = False,
    timezone_name: str | None = None,
) -> datetime:
    """Calcula a próxima execução prevista em horário local (sem inventar se bloqueado)."""
    hour, minute = map(int, post_time.split(':'))
    candidate_date = now_local.date()
    if today_posted or (now_local.hour, now_local.minute) >= (hour, minute):
        candidate_date = candidate_date + timedelta(days=1)
    if pause_until_day:
        resume_d = date.fromisoformat(pause_until_day)
        candidate_date = max(candidate_date, resume_d)
    tz = timezone_name or _resolve_config().timezone
    return datetime.combine(candidate_date, time(hour, minute), tzinfo=ZoneInfo(tz))


def get_pause_state(
    conn: sqlite3.Connection,
    *,
    profile: str | None = None,
    clock: Clock | None = None,
    post_time: str | None = None,
    config: RuntimeConfig | None = None,
) -> dict:
    cfg = _resolve_config(config)
    clk = clock or Clock()
    now_loc = clk.local_now()
    today = now_loc.date().isoformat()
    prof = profile or current_profile_name()
    pause_until_day = get_pause_until(conn, profile=prof)
    active = bool(pause_until_day and today < pause_until_day)
    pt = post_time or cfg.post_time
    next_dt = compute_next_scheduled_run(
        now_loc,
        pt,
        pause_until_day=pause_until_day if active else None,
        timezone_name=cfg.timezone,
    )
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
    config: RuntimeConfig | None = None,
) -> dict:
    """Grava pausa durável no SQLite até o início do dia selecionado em Brasília."""
    target_date = date.fromisoformat(pause_until_day)
    clk = clock or Clock()
    now_loc = clk.local_now()
    if target_date <= now_loc.date():
        raise ValueError('Escolha uma data futura para pausar o agendamento.')
    prof = profile or current_profile_name()
    with conn:
        conn.execute(
            '''INSERT INTO profile_settings(profile, pause_until_day, updated_at)
               VALUES(?, ?, ?)
               ON CONFLICT(profile) DO UPDATE SET
                 pause_until_day=excluded.pause_until_day,
                 updated_at=excluded.updated_at''',
            (prof, target_date.isoformat(), clk.utc_now_iso()),
        )
    return get_pause_state(conn, profile=prof, clock=clk, config=config)


def clear_pause(
    conn: sqlite3.Connection,
    *,
    profile: str | None = None,
    clock: Clock | None = None,
    config: RuntimeConfig | None = None,
) -> dict:
    """Remove a pausa sem publicar automaticamente."""
    clk = clock or Clock()
    prof = profile or current_profile_name()
    with conn:
        conn.execute(
            '''INSERT INTO profile_settings(profile, pause_until_day, updated_at)
               VALUES(?, NULL, ?)
               ON CONFLICT(profile) DO UPDATE SET
                 pause_until_day=NULL,
                 updated_at=excluded.updated_at''',
            (prof, clk.utc_now_iso()),
        )
    return get_pause_state(conn, profile=prof, clock=clk, config=config)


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
        'observed_hhmm': format_local_hhmm(row['observed_at'], tz_name),
        'started_hhmm': format_local_hhmm(row['started_at'], tz_name),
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
        next_video_id = next_row['video_id'] if next_row is not None else None

    norm_page = max(1, int(page))
    norm_size = max(1, min(100, int(page_size)))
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
    offset = (norm_page - 1) * norm_size
    hist_rows = conn.execute(
        f'''SELECT a.*, v.filename, v.sha256
            FROM attempts a
            JOIN videos v ON v.id = a.video_id
            {where_sql}
            ORDER BY a.id DESC
            LIMIT ? OFFSET ?''',
        [*params, norm_size, offset],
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
            'started_at_local': format_local_dt(r['started_at'], tz_name),
            'started_hhmm': format_local_hhmm(r['started_at'], tz_name),
            'finished_at_utc': r['finished_at'],
            'observed_at_utc': r['observed_at'],
            'observed_at_local': format_local_dt(r['observed_at'], tz_name),
            'observed_hhmm': format_local_hhmm(r['observed_at'], tz_name),
            'resolved_at_utc': r['resolved_at'],
            'story_pk': r['story_pk'],
            'error_code': err_code,
            'error_message': err_msg,
            'framing_mode': r['framing_mode'],
            'can_retry_manual': can_retry,
        })
    return {
        'items': history_items,
        'page': norm_page,
        'page_size': norm_size,
        'total': total_history,
        'status_filter': status_filter or 'all',
        'date_filter': date_filter,
    }


def _scan_video_dir(video_dir: Path) -> tuple[set[str], int]:
    """Varre video_dir em passagem única retornando arquivos regulares e contagem de .mp4."""
    existing_files: set[str] = set()
    mp4_count = 0
    try:
        with os.scandir(video_dir) as entries:
            for entry in entries:
                if entry.is_file():
                    existing_files.add(entry.name)
                    if entry.name.lower().endswith('.mp4') and len(entry.name) > 4:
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
    cycle_info = None
    remaining_items: list[dict] = []
    unavailable_items: list[dict] = []
    pending_next_cycle: list[dict] = []
    existing_files, mp4_count = _scan_video_dir(video_dir)

    if cycle_id is None:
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
        return None, None, remaining_items, unavailable_items, pending_next_cycle, existing_files, mp4_count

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
        'started_at_local': format_local_dt(cyc_row['started_at'], tz_name) if cyc_row else None,
        'total': len(rows),
        'completed': completed_count,
        'remaining': len(remaining_items),
        'skipped': skipped_count,
    }
    return cycle_id, cycle_info, remaining_items, unavailable_items, pending_next_cycle, existing_files, mp4_count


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
    source_path = video_dir / next_row['filename']
    file_exists = (next_row['filename'] in existing_files) if existing_files is not None else source_path.is_file()
    if probe_media:
        media_info = inspect_media_file(source_path)
    else:
        exists = file_exists
        media_info = {
            'checked': False,
            'ok': exists,
            'status': 'pending' if exists else 'missing',
            'orientation': 'desconhecida',
            'width': 0,
            'height': 0,
            'rotation': 0,
            'duration': 0.0,
            'size_bytes': source_path.stat().st_size if exists else 0,
            'codec': None,
            'has_audio': False,
            'issues': [] if exists else ['Arquivo não encontrado no cache local.'],
            'summary': 'Verificação pendente' if exists else 'Arquivo ausente no cache local',
            'needs_framing': False,
        }
    return {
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
        'file_exists': file_exists,
        'account': account,
        'media_check': media_info,
    }


def _build_history_snapshot(
    conn: sqlite3.Connection,
    *,
    page: int,
    page_size: int,
    status_filter: str | None,
    date_filter: str | None,
    tz_name: str,
    stuck_row: sqlite3.Row | None,
    today_posted_row: sqlite3.Row | None,
    next_candidate: dict | None,
) -> dict:
    """Monta a página filtrada do histórico de tentativas."""
    return get_history_page(
        conn,
        page=page,
        page_size=page_size,
        status_filter=status_filter,
        date_filter=date_filter,
        timezone=tz_name,
        stuck_row=stuck_row,
        today_posted_row=today_posted_row,
        next_video_id=next_candidate['video_id'] if next_candidate is not None else None,
        _use_precomputed_retry_context=True,
    )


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
    sync_row = conn.execute('SELECT * FROM sync_metadata WHERE id=1').fetchone()
    last_sync = {
        'last_attempt_at': sync_row['last_attempt_at'] if sync_row else None,
        'last_success_at': sync_row['last_success_at'] if sync_row else None,
        'last_success_local': format_local_dt(sync_row['last_success_at'], tz_name) if sync_row else None,
        'stale': bool(sync_row['stale']) if sync_row else False,
        'error': sanitize_text(sync_row['last_error'], root=proj_root) if (sync_row and sync_row['last_error']) else None,
    }
    schedule = (
        schedule_inspector()
        if schedule_inspector is not None
        else inspect_windows_task(expected_timezone=tz_name, allow_subprocess=allow_schedule_subprocess)
    )
    schedule['start_with_windows'] = get_start_with_windows(proj_root)
    schedule['configured_post_time'] = post_time
    pause = get_pause_state(conn, profile=account, clock=clock, post_time=post_time, config=config)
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
        o_code, o_label = _format_origin(stuck_row['origin'])
        blocking_reason = {
            'code': 'uncertain_attempt',
            'attempt_id': stuck_row['id'],
            'status': stuck_row['status'],
            'filename': stuck_row['filename'],
            'local_day': stuck_row['local_day'],
            'plausible_end_day': stuck_row['plausible_end_day'],
            'started_hhmm': format_local_hhmm(stuck_row['started_at'], tz_name),
            'origin': o_code,
            'origin_label': o_label,
            'message': 'Possivelmente publicado; confira no Instagram antes de tentar novamente.',
        }
        tray_state = 'needs_attention'
        tray_label = 'Aguardando verificação'
        today_status = 'attention'
        headline = 'Precisa de atenção'
    elif today_posted_row is not None:
        hhmm = format_local_hhmm(
            today_posted_row['observed_at'] or today_posted_row['finished_at'] or today_posted_row['started_at'],
            tz_name,
        ) or '--:--'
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
        next_dt = compute_next_scheduled_run(now_loc, post_time, today_posted=False, timezone_name=tz_name)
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

    if session_missing and (blocking_reason is None or blocking_reason.get('code') != 'uncertain_attempt'):
        session_warning = 'Sessão do Instagram ainda não validada neste computador.'
    else:
        session_warning = None
    return tray_state, tray_label, today_status, headline, blocking_reason, session_warning


@dataclass(frozen=True)
class _SnapshotAttemptState:
    stuck_row: sqlite3.Row | None
    today_posted_row: sqlite3.Row | None
    latest_attempt_row: sqlite3.Row | None
    today_scheduled_row: sqlite3.Row | None
    active_count: int


def _load_snapshot_attempt_state(conn: sqlite3.Connection, today: str) -> _SnapshotAttemptState:
    """Carrega tentativas relevantes e contagem de vídeos ativos compartilhadas entre snapshots."""
    stuck_row = find_stuck_attempt(conn, include_video=True)
    today_posted_row = find_posted_for_day(conn, today, include_video=True)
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
    active_count = int(conn.execute('SELECT COUNT(*) AS n FROM videos WHERE active=1').fetchone()['n'])
    return _SnapshotAttemptState(
        stuck_row=stuck_row,
        today_posted_row=today_posted_row,
        latest_attempt_row=latest_attempt_row,
        today_scheduled_row=today_scheduled_row,
        active_count=active_count,
    )


def _build_common_snapshot_envelope(
    *,
    attempt_state: _SnapshotAttemptState,
    pause: dict,
    cycle_id: int | None,
    cycle: dict | None,
    has_next_candidate: bool,
    sync_stale: bool,
    schedule: dict,
    clock: Clock,
    now_loc: datetime,
    post_time: str,
    tz_name: str,
    account: str,
    session_missing: bool = False,
) -> tuple[dict, str | None]:
    """Deriva o estado comum e monta o envelope compartilhado entre bandeja e painel."""
    tray_state, tray_label, today_status, headline, blocking_reason, session_warning = _derive_dashboard_status(
        stuck_row=attempt_state.stuck_row,
        today_posted_row=attempt_state.today_posted_row,
        pause=pause,
        active_count=attempt_state.active_count,
        cycle_id=cycle_id,
        has_next_candidate=has_next_candidate,
        sync_stale=sync_stale,
        schedule=schedule,
        now_loc=now_loc,
        post_time=post_time,
        tz_name=tz_name,
        session_missing=session_missing,
    )
    envelope = {
        'version': CONTRACT_VERSION,
        'generated_at_utc': clock.utc_now_iso(),
        'timezone': tz_name,
        'local_now': now_loc.isoformat(timespec='seconds'),
        'account': account,
        'tray_state': tray_state,
        'tray_label': tray_label,
        'today_status': today_status,
        'headline': headline,
        'cycle': cycle,
        'attempt_summary': {
            'latest': _summarize_attempt_metadata(attempt_state.latest_attempt_row, tz_name),
            'today_scheduled': _summarize_attempt_metadata(attempt_state.today_scheduled_row, tz_name),
        },
        'pause': pause,
        'blocking_reason': blocking_reason,
    }
    return envelope, session_warning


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
    account = current_profile_name()
    tz_name = cfg.timezone

    cycle_id = current_cycle(conn)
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

    attempt_state = _load_snapshot_attempt_state(conn, today)

    sync_row = conn.execute('SELECT stale FROM sync_metadata WHERE id=1').fetchone()
    sync_stale = bool(sync_row['stale']) if sync_row else False
    schedule = (
        schedule_inspector()
        if schedule_inspector is not None
        else inspect_windows_task(expected_timezone=tz_name, allow_subprocess=allow_schedule_subprocess)
    )
    pause = get_pause_state(conn, profile=account, clock=clk, post_time=cfg.post_time, config=cfg)

    envelope, _ = _build_common_snapshot_envelope(
        attempt_state=attempt_state,
        pause=pause,
        cycle_id=cycle_id,
        cycle={'id': cycle_id} if cycle_id is not None else None,
        has_next_candidate=has_next_candidate,
        sync_stale=sync_stale,
        schedule=schedule,
        clock=clk,
        now_loc=now_loc,
        post_time=cfg.post_time,
        tz_name=tz_name,
        account=account,
        session_missing=False,
    )
    return envelope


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
        hour, minute = map(int, cfg.post_time.split(':'))
        post_time_passed = (now_loc.hour, now_loc.minute) >= (hour, minute)
    except ValueError:
        post_time_passed = False

    row = conn.execute(
        '''SELECT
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
               (SELECT updated_at FROM profile_settings WHERE profile = ?) AS pause_updated_at''',
        (account, account),
    ).fetchone()

    active_cycle_id = row['active_cycle_id']
    cycle_counts: tuple[int, int, int, int] | None = None
    if active_cycle_id is not None:
        c_row = conn.execute(
            '''SELECT COUNT(*) AS total,
                      SUM(CASE WHEN status = 'pending' THEN 1 ELSE 0 END) AS pending,
                      SUM(CASE WHEN status = 'posted' THEN 1 ELSE 0 END) AS posted,
                      SUM(CASE WHEN status = 'skipped' THEN 1 ELSE 0 END) AS skipped
               FROM cycle_items WHERE cycle_id = ?''',
            (active_cycle_id,),
        ).fetchone()
        cycle_counts = (
            c_row['total'] or 0,
            c_row['pending'] or 0,
            c_row['posted'] or 0,
            c_row['skipped'] or 0,
        )

    pause_until_day = row['pause_until_day']
    pause_active = bool(pause_until_day and today < pause_until_day)
    return (
        today,
        post_time_passed,
        cfg.post_time,
        account,
        row['latest_attempt_id'],
        row['latest_attempt_status'],
        row['latest_attempt_finished_at'],
        row['latest_attempt_observed_at'],
        row['latest_attempt_resolved_at'],
        row['attempt_count'],
        row['max_resolved_at'],
        row['stuck_attempt_id'],
        row['stuck_attempt_status'],
        active_cycle_id,
        cycle_counts,
        row['active_video_count'],
        row['max_active_video_id'],
        row['sum_active_video_id'],
        row['sync_last_attempt_at'],
        row['sync_last_success_at'],
        row['sync_last_error'],
        row['sync_stale'],
        pause_until_day,
        row['pause_updated_at'],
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
    vdir = video_dir or cfg.video_dir
    proj_root = root or cfg.root
    sess_path = session_path or cfg.session_path
    account = current_profile_name()
    tz_name = cfg.timezone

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
        _dir_stats['mp4_count'] = mp4_count
    next_candidate = _build_next_candidate(
        conn,
        cycle_id,
        cycle_info,
        vdir,
        account,
        probe_media=probe_media,
        existing_files=existing_files,
    )
    attempt_state = _load_snapshot_attempt_state(conn, today)
    history = (
        _build_history_snapshot(
            conn,
            page=page,
            page_size=page_size,
            status_filter=status_filter,
            date_filter=date_filter,
            tz_name=tz_name,
            stuck_row=attempt_state.stuck_row,
            today_posted_row=attempt_state.today_posted_row,
            next_candidate=next_candidate,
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
    envelope, session_warning = _build_common_snapshot_envelope(
        attempt_state=attempt_state,
        pause=pause,
        cycle_id=cycle_id,
        cycle=cycle_info,
        has_next_candidate=next_candidate is not None,
        sync_stale=bool(last_sync['stale']),
        schedule=schedule,
        clock=clk,
        now_loc=now_loc,
        post_time=cfg.post_time,
        tz_name=tz_name,
        account=account,
        session_missing=session_missing,
    )
    queue_empty_msg = None
    if cycle_id is None:
        queue_empty_msg = (
            'Ordem da próxima rodada ainda não definida'
            if attempt_state.active_count > 0
            else 'Sem vídeos no cache'
        )

    return {
        **envelope,
        'next_candidate': next_candidate,
        'queue': {
            'remaining': remaining_items,
            'unavailable': unavailable_items,
            'pending_next_cycle': pending_next_cycle,
            'empty_message': queue_empty_msg,
        },
        'history': history,
        'schedule': schedule,
        'last_sync': last_sync,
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
    config: RuntimeConfig | None = None,
) -> dict:
    """Sincroniza Drive -> cache e atualiza inventário sob lock, preservando cache em erro de rede."""
    cfg = _resolve_config(config)
    clk = clock or Clock(timezone_name=cfg.timezone)
    vdir = video_dir or cfg.video_dir
    lpath = lock_path or (cfg.state_dir / 'process.lock')
    lpath.parent.mkdir(parents=True, exist_ok=True)
    sync_fn = drive_sync_fn or _resolve_drive_sync_fn(cfg)
    with FileLock(str(lpath), timeout=0):
        res = run_sync_sequence(
            conn,
            config=cfg,
            video_dir=vdir,
            drive_sync_fn=sync_fn,
            sync_files_fn=lambda c, folder: _core_sync_files(c, folder, config=cfg),
            when_utc_fn=clk.utc_now_iso,
            sanitize_errors=True,
            reraise=False,
        )
    if res.ok:
        return {'ok': True, 'count': res.count, 'message': f'Fila atualizada: {res.count} vídeo(s) no cache.'}
    return {'ok': False, 'code': res.error_code, 'message': res.error_message}


def _validate_publish_preconditions(
    conn: sqlite3.Connection,
    candidate_identity: dict,
    *,
    account: str,
    today: str,
    allow_during_pause: bool,
    clock: Clock,
    config: RuntimeConfig,
) -> tuple[sqlite3.Row | None, dict | None]:
    """Valida bloqueios de tentativa incerta, pausa, postagem diária, conta e identidade do candidato."""
    stuck = find_stuck_attempt(conn)
    if stuck:
        return None, {
            'ok': False,
            'code': 'uncertain_attempt',
            'attempt_id': stuck['id'],
            'message': 'Há uma publicação com resultado incerto aguardando verificação no Instagram.',
        }

    pause_state = get_pause_state(conn, profile=account, clock=clock, config=config)
    if pause_state['active'] and not allow_during_pause:
        return None, {
            'ok': False,
            'code': 'paused_confirmation_required',
            'message': f'O agendamento está pausado até {pause_state["pause_until_display"]}. Confirme que deseja publicar agora mantendo a pausa.',
        }

    if find_posted_for_day(conn, today) is not None:
        return None, {
            'ok': False,
            'code': 'already_posted_today',
            'message': 'Já existe um Story publicado e confirmado hoje.',
        }

    if candidate_identity.get('account') != account:
        return None, {
            'ok': False,
            'code': 'account_changed',
            'message': 'A conta de destino mudou após a prévia. Atualize e confirme novamente.',
        }

    cycle_id = current_cycle(conn)
    item = next_video(conn, cycle_id) if cycle_id is not None else None
    if (
        item is None
        or cycle_id != candidate_identity.get('cycle_id')
        or item['video_id'] != candidate_identity.get('video_id')
        or item['position'] != candidate_identity.get('position')
        or item['sha256'] != candidate_identity.get('original_sha256')
    ):
        return None, {
            'ok': False,
            'code': 'candidate_changed',
            'message': 'O próximo vídeo da fila mudou após a prévia. Nenhuma publicação foi feita; confira o novo vídeo.',
        }
    return item, None


def _resolve_upload_source(
    candidate_identity: dict,
    item: sqlite3.Row,
    video_dir: Path,
    probe_fn: Callable[[Path], dict],
) -> tuple[tuple[Path, str, str | None, str | None, dict | None] | None, dict | None]:
    """Verifica existência, SHA-256 do original e (se houver) integridade e mídia da cópia enquadrada."""
    source = video_dir / item['filename']
    if not source.is_file():
        return None, {
            'ok': False,
            'code': 'source_missing',
            'message': 'O arquivo original não está mais no cache local. Atualize a fila.',
        }
    actual_orig_sha = sha256_file(source)
    if actual_orig_sha != candidate_identity.get('original_sha256'):
        return None, {
            'ok': False,
            'code': 'source_modified',
            'message': 'O arquivo foi modificado após a prévia. Atualize e confirme novamente.',
        }

    framed_copy_path_raw = candidate_identity.get('framed_copy_path')
    framed_copy_sha = candidate_identity.get('framed_copy_sha256')
    framing_mode = candidate_identity.get('framing_mode')
    upload_source = source
    expected_upload_sha = actual_orig_sha
    pre_probed_data: dict | None = None

    if framed_copy_path_raw or framed_copy_sha or framing_mode:
        if not framed_copy_path_raw or not framed_copy_sha or framing_mode not in ('fit', 'fill'):
            return None, {
                'ok': False,
                'code': 'framed_copy_invalid',
                'message': 'Referência de cópia enquadrada incompleta ou inválida. Gere a cópia novamente.',
            }
        framed_path = Path(framed_copy_path_raw)
        if not framed_path.is_file():
            return None, {
                'ok': False,
                'code': 'framed_copy_missing',
                'message': 'A cópia enquadrada não existe mais. Gere a cópia novamente antes de enviar.',
            }
        if sha256_file(framed_path) != framed_copy_sha:
            return None, {
                'ok': False,
                'code': 'framed_copy_modified',
                'message': 'A cópia enquadrada foi alterada após a geração. Gere e confirme novamente.',
            }
        framed_probe_data, framed_issues = _core_media_probe_and_validate(framed_path, probe_fn=probe_fn)
        if framed_issues:
            return None, {
                'ok': False,
                'code': 'framed_copy_invalid',
                'message': 'Cópia enquadrada inválida: ' + '; '.join(framed_issues),
            }
        upload_source = framed_path
        expected_upload_sha = framed_copy_sha
        pre_probed_data = framed_probe_data

    return (upload_source, expected_upload_sha, framed_copy_sha, framing_mode, pre_probed_data), None


def _publish_result_to_contract(result: PublishResult) -> dict:
    """Converte PublishResult do núcleo para o dicionário de contrato V1/V2."""
    if result.ok:
        return {
            'ok': True,
            'status': 'posted',
            'attempt_id': result.attempt_id,
            'story_pk': result.story_pk,
            'filename': result.filename,
            'observed_hhmm': result.observed_hhmm,
            'message': f'Publicado: {result.filename}',
        }
    if result.status == 'unknown':
        return {
            'ok': False,
            'code': 'uncertain_result',
            'status': 'unknown',
            'attempt_id': result.attempt_id,
            'message': 'Não foi possível confirmar a publicação. Confira no aplicativo oficial do Instagram.',
            'detail_code': result.error_code,
        }
    return {
        'ok': False,
        'code': result.error_code,
        'status': 'failed',
        'attempt_id': result.attempt_id,
        'message': result.error_message,
    }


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
    config: RuntimeConfig | None = None,
) -> dict:
    """Executa publicação manual estritamente vinculada ao candidato visto na prévia."""
    cfg = _resolve_config(config)
    clk = clock or Clock(timezone_name=cfg.timezone)
    vdir = video_dir or cfg.video_dir
    wdir = work_dir or cfg.work_dir
    lpath = lock_path or (cfg.state_dir / 'process.lock')
    lpath.parent.mkdir(parents=True, exist_ok=True)
    probe_fn = _resolve_media_probe_fn()

    with FileLock(str(lpath), timeout=0):
        if do_sync:
            sync_res = run_sync_sequence(
                conn,
                config=cfg,
                video_dir=vdir,
                drive_sync_fn=drive_sync_fn or _resolve_drive_sync_fn(cfg),
                sync_files_fn=lambda c, folder: _core_sync_files(c, folder, config=cfg),
                when_utc_fn=clk.utc_now_iso,
                sanitize_errors=True,
                reraise=False,
            )
            if not sync_res.ok:
                return {'ok': False, 'code': sync_res.error_code, 'message': sync_res.error_message}

        now_loc = clk.local_now()
        today = now_loc.date().isoformat()
        account = current_profile_name()

        item, pre_err = _validate_publish_preconditions(
            conn,
            candidate_identity,
            account=account,
            today=today,
            allow_during_pause=allow_during_pause,
            clock=clk,
            config=cfg,
        )
        if pre_err is not None:
            return pre_err
        assert item is not None

        resolved_source, src_err = _resolve_upload_source(candidate_identity, item, vdir, probe_fn)
        if src_err is not None:
            return src_err
        assert resolved_source is not None
        upload_source, expected_upload_sha, framed_copy_sha, framing_mode, pre_probed_data = resolved_source

        claim = claim_one(
            conn,
            today,
            scheduled=False,
            origin='manual',
            started_at=clk.utc_now_iso(),
            profile=account,
            allow_during_pause=allow_during_pause,
            framed_copy_sha256=framed_copy_sha,
            framing_mode=framing_mode,
        )
        if claim is None:
            return {'ok': False, 'code': 'not_eligible', 'message': 'Nenhum vídeo elegível para publicar hoje.'}
        attempt_id, _ = claim
        thumb_out = (thumb_dir / f'{attempt_id}.jpg') if thumb_dir else None
        result = execute_staged_publish(
            conn,
            attempt_id=attempt_id,
            upload_source=upload_source,
            expected_sha256=expected_upload_sha,
            start_local_day=today,
            filename=item['filename'],
            cycle_id=item['cycle_id'],
            config=cfg,
            work_dir=wdir,
            thumb_output=thumb_out,
            local_now_fn=clk.local_now,
            probe_fn=probe_fn,
            pre_probed_data=pre_probed_data,
            thumbnail_fn=_resolve_make_thumbnail_fn(cfg),
            uploader=uploader,
            cl_factory=cl_factory,
            auth_client_fn=_resolve_auth_client_fn(cfg),
        )
        return _publish_result_to_contract(result)


def resolve_attempt(
    conn: sqlite3.Connection,
    attempt_id: int,
    resolution: str,
    *,
    observed_local_day: str | None = None,
    work_dir: Path | None = None,
    clock: Clock | None = None,
    config: RuntimeConfig | None = None,
) -> dict:
    """Resolve tentativa específica após verificação humana explícita no Instagram."""
    cfg = _resolve_config(config)
    clk = clock or Clock(timezone_name=cfg.timezone)
    res = resolve_uncertain_attempt(
        conn,
        resolution,
        attempt_id=attempt_id,
        observed_local_day=observed_local_day,
        work_dir=work_dir or cfg.work_dir,
        config=cfg,
        when_utc=clk.utc_now_iso(),
    )
    if not res.ok:
        return {'ok': False, 'message': res.message}
    return {'ok': True, 'status': res.status, 'attempt_id': res.attempt_id, 'message': res.message}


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
            return (
                f'posted:{latest["id"]}',
                'scheduled_posted',
                'Story publicado',
                f'O Story de hoje foi publicado{when}.',
                'history',
            )
        if latest.get('status') == 'failed':
            return (
                f'failed:{latest["id"]}',
                'scheduled_failed',
                'Envio automático falhou',
                f'O envio de hoje{when} não foi feito. Abra o Histórico para ver o motivo.',
                'history',
            )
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
