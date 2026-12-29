#!/usr/bin/env python3
"""Fila circular de vídeos para Stories de Instagram pessoal (API NÃO oficial).

Executar a partir de cron ou Agendador de Tarefas:
    python stories.py post --scheduled

Não tenta contornar desafios, limites, 2FA ou verificações de segurança.
"""

from __future__ import annotations

import os as os
import shutil as shutil
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from stories_app import cli as _cli
from stories_app import health as health
from stories_app.cli import _DOCTOR_STATUS_TAGS as _DOCTOR_STATUS_TAGS
from stories_app.core import config as _core_config
from stories_app.core import media as _core_media
from stories_app.core import publish as _core_publish
from stories_app.core import queries as _core_queries
from stories_app.core import sync as _core_sync
from stories_app.core.config import RuntimeConfig
from stories_app.core.media import MediaProbeMetadata as MediaProbeMetadata
from stories_app.core.queries import sha256_file as _core_sha256_file
from stories_app.tools import hide_child_consoles as _hide_child_consoles
from stories_app.tools import refresh_path as _refresh_tools_path

MEDIA_ASPECT_TOLERANCE = _core_media.MEDIA_ASPECT_TOLERANCE
MEDIA_MAX_DURATION_SECONDS = _core_media.MEDIA_MAX_DURATION_SECONDS
MEDIA_MAX_SIZE_BYTES = _core_media.MEDIA_MAX_SIZE_BYTES
MEDIA_MIN_DURATION_SECONDS = _core_media.MEDIA_MIN_DURATION_SECONDS
MEDIA_REQUIRED_CODEC = _core_media.MEDIA_REQUIRED_CODEC
MEDIA_TARGET_ASPECT_RATIO = _core_media.MEDIA_TARGET_ASPECT_RATIO

ROOT = (
    Path(sys.executable).resolve().parent
    if getattr(sys, "frozen", False)
    else Path(__file__).resolve().parent
)
_INITIAL_CONFIG = _core_config.set_runtime_config(
    _core_config.build_runtime_config(root=ROOT, load_dotenv_file=True)
)

_refresh_tools_path(ROOT)
_hide_child_consoles()

# Diretório fixo: rclone sync apaga arquivos do DESTINO ausentes no Drive.
# Nunca apontar o cache para uma pasta pessoal!
VIDEO_DIR = _INITIAL_CONFIG.video_dir
STATE_DIR = _INITIAL_CONFIG.state_dir
WORK_DIR = _INITIAL_CONFIG.work_dir
DRIVE_ENABLED = _INITIAL_CONFIG.drive_enabled
DRIVE_REMOTE = _INITIAL_CONFIG.drive_remote
DB_PATH = _INITIAL_CONFIG.db_path
SESSION_PATH = _INITIAL_CONFIG.session_path
THUMB_PATH = _INITIAL_CONFIG.thumb_path
TIMEZONE = _INITIAL_CONFIG.timezone
POST_TIME = _INITIAL_CONFIG.post_time


def current_runtime_config() -> RuntimeConfig:
    """Constrói RuntimeConfig refletindo atributos atuais do módulo (inclui patches de testes)."""
    return _core_config.runtime_config_from_stories(sys.modules[__name__])


def now_utc() -> str:
    return _core_config.now_utc()


def local_now() -> datetime:
    return _core_config.local_now(TIMEZONE)


def utc_to_local_day(iso_utc: str, tz_name: str | None = None) -> str:
    return _core_queries.utc_to_local_day(iso_utc, tz_name or TIMEZONE)


def current_profile_name() -> str:
    return _core_config.current_profile_name()


def sha256_file(path: Path) -> str:
    return _core_sha256_file(path)


_DEFAULT_SHA256_FILE = sha256_file


def database(path: Path | None = None) -> sqlite3.Connection:
    return _core_queries.database(path=path, config=current_runtime_config())


def current_cycle(conn: sqlite3.Connection) -> int | None:
    return _core_queries.current_cycle(conn)


def finish_cycle_if_done(conn: sqlite3.Connection, cycle_id: int) -> None:
    _core_queries.finish_cycle_if_done(conn, cycle_id)


def sync_drive() -> None:
    """Somente Google Drive -> cache reservado. Nunca grava no Drive."""
    _core_sync.sync_drive(current_runtime_config())


def sync_files(conn: sqlite3.Connection, folder: Path | None = None) -> int:
    """Inventaria arquivos MP4 e mantém o ciclo atual congelado."""
    return _core_sync.sync_files(
        conn, folder=folder, config=current_runtime_config(), sha256_fn=sha256_file
    )


def ensure_cycle(conn: sqlite3.Connection) -> int | None:
    return _core_queries.ensure_cycle(conn)


def next_video(conn: sqlite3.Connection, cycle_id: int):
    return _core_queries.next_video(conn, cycle_id)


def get_pause_until(conn: sqlite3.Connection, profile: str | None = None) -> str | None:
    return _core_queries.get_pause_until(conn, profile=profile)


def claim_one(
    conn: sqlite3.Connection,
    day: str,
    scheduled: bool = False,
    *,
    origin: str | None = None,
    started_at: str | None = None,
    profile: str | None = None,
    allow_during_pause: bool = False,
    framed_copy_sha256: str | None = None,
    framing_mode: str | None = None,
):
    return _core_queries.claim_one(
        conn,
        day,
        scheduled=scheduled,
        origin=origin,
        started_at=started_at,
        profile=profile,
        allow_during_pause=allow_during_pause,
        framed_copy_sha256=framed_copy_sha256,
        framing_mode=framing_mode,
    )


def mark_result(
    conn: sqlite3.Connection,
    attempt_id: int,
    status: str,
    story_pk: str | None = None,
    error: str | None = None,
    *,
    observed_at: str | None = None,
    observed_local_day: str | None = None,
    plausible_end_day: str | None = None,
    finished_at: str | None = None,
    resolved_at: str | None = None,
    resolution_note: str | None = None,
) -> None:
    _core_queries.mark_result(
        conn,
        attempt_id,
        status,
        story_pk=story_pk,
        error=error,
        observed_at=observed_at,
        observed_local_day=observed_local_day,
        plausible_end_day=plausible_end_day,
        finished_at=finished_at,
        resolved_at=resolved_at,
        resolution_note=resolution_note,
        timezone_name=TIMEZONE,
    )


def auth_client(*, interactive: bool = False, code_provider=None):
    return _core_publish.auth_client(
        interactive=interactive,
        code_provider=code_provider,
        config=current_runtime_config(),
    )


def make_thumbnail(
    path: Path,
    output_path: Path | None = None,
    *,
    cancel_event: Any | None = None,
) -> Path:
    return _core_media.make_thumbnail(
        path,
        output_path=output_path,
        config=current_runtime_config(),
        cancel_event=cancel_event,
    )


def record_sync_status(
    conn: sqlite3.Connection,
    success: bool,
    error: str | None = None,
    *,
    when_utc: str | None = None,
) -> None:
    _core_sync.record_sync_status(conn, success, error=error, when_utc=when_utc)


def video_display_dimensions(video_stream: dict) -> tuple[int, int, int]:
    return _core_media.video_display_dimensions(video_stream)


def media_probe(path: Path) -> dict:
    return _core_media.media_probe(path)


_DEFAULT_MEDIA_PROBE = media_probe


def parse_and_validate_media_probe(
    path: Path, data: dict[str, Any]
) -> tuple[MediaProbeMetadata, list[str]]:
    """Extrai metadados do ffprobe e aplica os critérios conservadores do projeto."""
    return _core_media.parse_and_validate_media_probe(path, data)


def media_validate(
    path: Path, *, probe_data: dict[str, Any] | None = None
) -> list[str]:
    """Critérios conservadores do projeto, não limites garantidos da plataforma."""
    return _core_media.media_validate(path, probe_data=probe_data, probe_fn=media_probe)


publish = _cli.publish
status = _cli.status
resolve = _cli.resolve
media_check = _cli.media_check
_format_doctor_result = _cli._format_doctor_result
doctor = _cli.doctor
main = _cli.main


if __name__ == "__main__":
    main()
