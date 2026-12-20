"""Fluxo compartilhado de sincronização, publicação, virada de meia-noite e resolução.

Módulo interno de baixo nível (apenas biblioteca padrão) compartilhado por
``stories.py`` (CLI/agendador) e ``stories_app/engine.py`` (painel desktop),
sem dependência de PySide6 e sem imports circulares.
"""
from __future__ import annotations

import inspect
import shutil
import sqlite3
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

MANUAL_POSTED_STORY_PK = 'confirmado-manualmente'
MANUAL_POSTED_NOTE = 'Confirmado manualmente após verificação no aplicativo'
MANUAL_NOT_POSTED_NOTE = 'Confirmado manualmente como não publicado'

_POSTED_FOR_DAY_ID_SQL = (
    'SELECT id FROM ('
    "SELECT id FROM attempts WHERE status = 'posted' AND observed_local_day = ? "
    'UNION ALL '
    "SELECT id FROM attempts WHERE status = 'posted' AND observed_local_day IS NULL AND local_day = ? "
    'UNION ALL '
    "SELECT id FROM attempts WHERE status = 'posted' AND observed_local_day IS NULL "
    'AND plausible_end_day IS NOT NULL AND plausible_end_day = ?'
    ') ORDER BY id DESC LIMIT 1'
)


@dataclass(frozen=True)
class SyncResult:
    ok: bool
    count: int = 0
    error_message: str | None = None
    exception: Exception | None = None


@dataclass(frozen=True)
class UploadResult:
    status: str  # 'posted' | 'failed' | 'unknown'
    attempt_id: int
    story_pk: str | None = None
    observed_local: datetime | None = None
    error_message: str | None = None
    exception: Exception | None = None


@dataclass(frozen=True)
class ResolutionResult:
    found: bool
    attempt_id: int | None = None
    status: str | None = None  # 'posted' | 'failed'


def sync_and_record(
    conn: sqlite3.Connection,
    *,
    drive_sync_fn: Callable[[], None],
    sync_files_fn: Callable[..., int],
    record_sync_status_fn: Callable[..., None],
    video_dir: Path | None = None,
    when_utc_fn: Callable[[], str] | None = None,
    error_formatter: Callable[[Exception], str] = str,
    reraise: bool = False,
) -> SyncResult:
    """Executa sincronização do Drive, atualiza inventário local e grava status."""
    try:
        drive_sync_fn()
        count = sync_files_fn(conn, video_dir) if video_dir is not None else sync_files_fn(conn)
        if when_utc_fn is not None:
            record_sync_status_fn(conn, True, when_utc=when_utc_fn())
        else:
            record_sync_status_fn(conn, True)
        return SyncResult(ok=True, count=count)
    except Exception as exc:
        err_msg = error_formatter(exc)
        if when_utc_fn is not None:
            record_sync_status_fn(conn, False, err_msg, when_utc=when_utc_fn())
        else:
            record_sync_status_fn(conn, False, err_msg)
        if reraise:
            raise
        return SyncResult(ok=False, error_message=err_msg, exception=exc)


def find_posted_attempt_for_day(
    conn: sqlite3.Connection,
    local_day: str,
    *,
    include_filename: bool = False,
) -> sqlite3.Row | None:
    """Retorna a tentativa 'posted' mais recente que conta para ``local_day``.

    Considera virada de meia-noite via ``observed_local_day`` com fallback para
    ``local_day`` e ``plausible_end_day`` quando ``observed_local_day`` for nulo.
    """
    if include_filename:
        sql = (
            'SELECT a.*, v.filename '
            'FROM attempts a JOIN videos v ON v.id = a.video_id '
            f'WHERE a.id = ({_POSTED_FOR_DAY_ID_SQL})'
        )
    else:
        sql = (
            'SELECT * '
            'FROM attempts '
            f'WHERE id = ({_POSTED_FOR_DAY_ID_SQL})'
        )
    return conn.execute(sql, (local_day, local_day, local_day)).fetchone()


def _supports_probe_data(fn: Callable[..., list[str]]) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    param = sig.parameters.get('probe_data')
    if param is not None and param.kind in (
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
        inspect.Parameter.KEYWORD_ONLY,
    ):
        return True
    return any(p.kind is inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())


def stage_and_upload_attempt(
    conn: sqlite3.Connection,
    attempt_id: int,
    source_path: Path,
    start_local_day: str,
    *,
    work_dir: Path,
    local_now_fn: Callable[[], datetime],
    media_validate_fn: Callable[..., list[str]],
    media_probe_fn: Callable[[Path], dict[str, Any]],
    video_display_dimensions_fn: Callable[[dict[str, Any]], tuple[int, int, int]],
    make_thumbnail_fn: Callable[..., Path],
    mark_result_fn: Callable[..., None],
    auth_client_fn: Callable[[], Any] | None = None,
    cl_factory: Callable[[], Any] | None = None,
    uploader: Callable[[Path, Path, str], Any] | None = None,
    thumbnail_output: Path | None = None,
    expected_sha256: str | None = None,
    sha256_fn: Callable[[Path], str] | None = None,
    utc_now_fn: Callable[[], str] | None = None,
    error_formatter: Callable[[Exception], str] = str,
    probe_data: dict[str, Any] | None = None,
) -> UploadResult:
    """Copia MP4 para área de trabalho, valida, envia Story, trata virada de dia e limpa arquivo."""
    work_dir.mkdir(parents=True, exist_ok=True)
    staged = work_dir / f'{attempt_id}.mp4'
    cl = None

    try:
        shutil.copy2(source_path, staged)
        sha_verified = False
        if expected_sha256 is not None:
            if sha256_fn is None:
                raise ValueError('sha256_fn é obrigatório quando expected_sha256 é informado.')
            if sha256_fn(staged) != expected_sha256:
                raise RuntimeError('Integridade da cópia de trabalho falhou (SHA-256 divergente).')
            sha_verified = True
        probed: dict[str, Any] | None = probe_data if (probe_data is not None and sha_verified) else None
        if _supports_probe_data(media_validate_fn):
            if probed is None:
                try:
                    probed = media_probe_fn(staged)
                except (OSError, RuntimeError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as exc:
                    raise RuntimeError('Vídeo fora do perfil recomendado: ' + str(exc)) from exc
            problems = media_validate_fn(staged, probe_data=probed)
        else:
            problems = media_validate_fn(staged)
        if problems:
            raise RuntimeError('Vídeo fora do perfil recomendado: ' + '; '.join(problems))
        if probed is None:
            probed = media_probe_fn(staged)
        video = next(
            stream
            for stream in probed['streams']
            if stream.get('codec_type') == 'video'
        )
        w, h, _ = video_display_dimensions_fn(video)
        resize_mode = 'fill' if w * 16 == h * 9 else 'fit'
        if thumbnail_output is not None:
            thumbnail = make_thumbnail_fn(staged, output_path=thumbnail_output)
        else:
            thumbnail = make_thumbnail_fn(staged)
        if uploader is None:
            if cl_factory is not None:
                cl = cl_factory()
            elif auth_client_fn is not None:
                cl = auth_client_fn()
            else:
                raise RuntimeError('Nenhum cliente ou uploader configurado.')
    except Exception as exc:  # noqa: BLE001  # boundary: pre-upload preparation/auth failure must mark attempt failed
        err_msg = error_formatter(exc)
        if utc_now_fn is not None:
            mark_result_fn(conn, attempt_id, 'failed', error=err_msg, finished_at=utc_now_fn())
        else:
            mark_result_fn(conn, attempt_id, 'failed', error=err_msg)
        staged.unlink(missing_ok=True)
        return UploadResult(status='failed', attempt_id=attempt_id, error_message=err_msg, exception=exc)

    try:
        if uploader is not None:
            story = uploader(staged, thumbnail, resize_mode)
        elif cl is not None:
            story = cl.video_upload_to_story(staged, thumbnail=thumbnail, resize_mode=resize_mode)
        else:
            raise RuntimeError('Nenhum cliente ou uploader configurado.')
        pk = str(getattr(story, 'pk', '') or '')
        if not pk:
            raise RuntimeError('A biblioteca não confirmou o identificador do Story.')
    except Exception as exc:  # noqa: BLE001  # boundary: uncertain upload result must never auto-retry
        # Não refazer upload automaticamente: o servidor pode ter publicado apesar do erro.
        end_moment = local_now_fn()
        end_day = end_moment.date().isoformat()
        plausible_end = end_day if end_day != start_local_day else None
        err_msg = error_formatter(exc)
        mark_result_fn(
            conn,
            attempt_id,
            'unknown',
            error=err_msg,
            plausible_end_day=plausible_end,
            finished_at=end_moment.astimezone(UTC).isoformat(timespec='seconds'),
        )
        return UploadResult(status='unknown', attempt_id=attempt_id, error_message=err_msg, exception=exc)

    obs_moment = local_now_fn()
    obs_utc = obs_moment.astimezone(UTC).isoformat(timespec='seconds')
    mark_result_fn(
        conn,
        attempt_id,
        'posted',
        story_pk=pk,
        observed_at=obs_utc,
        observed_local_day=obs_moment.date().isoformat(),
        finished_at=obs_utc,
    )
    staged.unlink(missing_ok=True)
    return UploadResult(status='posted', attempt_id=attempt_id, story_pk=pk, observed_local=obs_moment)


def resolve_uncertain_attempt(
    conn: sqlite3.Connection,
    resolution: str,
    *,
    attempt_id: int | None = None,
    observed_local_day: str | None = None,
    work_dir: Path,
    mark_result_fn: Callable[..., None],
    now_utc_fn: Callable[[], str],
) -> ResolutionResult:
    """Resolve tentativa ``claimed`` ou ``unknown`` após verificação manual no Instagram."""
    if resolution not in ('posted', 'not-posted'):
        raise ValueError('Resolução inválida')
    if attempt_id is not None:
        row = conn.execute(
            "SELECT * FROM attempts WHERE id=? AND status IN ('claimed', 'unknown')",
            (attempt_id,),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT * FROM attempts WHERE status IN ('claimed', 'unknown') ORDER BY id DESC LIMIT 1"
        ).fetchone()
    if not row:
        return ResolutionResult(found=False)

    target_id = row['id']
    res_utc = now_utc_fn()
    if resolution == 'posted':
        mark_result_fn(
            conn,
            target_id,
            'posted',
            story_pk=MANUAL_POSTED_STORY_PK,
            observed_local_day=observed_local_day,
            finished_at=res_utc,
            resolved_at=res_utc,
            resolution_note=MANUAL_POSTED_NOTE,
        )
        (work_dir / f'{target_id}.mp4').unlink(missing_ok=True)
        return ResolutionResult(found=True, attempt_id=target_id, status='posted')

    mark_result_fn(
        conn,
        target_id,
        'failed',
        error=MANUAL_NOT_POSTED_NOTE,
        finished_at=res_utc,
        resolved_at=res_utc,
        resolution_note=MANUAL_NOT_POSTED_NOTE,
    )
    (work_dir / f'{target_id}.mp4').unlink(missing_ok=True)
    return ResolutionResult(found=True, attempt_id=target_id, status='failed')
