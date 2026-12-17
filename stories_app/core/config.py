"""Configuração explícita de execução (RuntimeConfig) e relógio sem dependências de UI."""
from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

DEFAULT_TIMEZONE = 'America/Sao_Paulo'
DEFAULT_POST_TIME = '09:00'
DEFAULT_DRIVE_ENABLED = True
DEFAULT_DRIVE_REMOTE = 'gdrive:InstagramStories/Entrada'


@dataclass
class RuntimeConfig:
    """Configuração explícita de caminhos e parâmetros operacionais do núcleo."""

    root: Path
    video_dir: Path
    state_dir: Path
    work_dir: Path
    db_path: Path
    session_path: Path
    thumb_path: Path
    timezone: str = DEFAULT_TIMEZONE
    post_time: str = DEFAULT_POST_TIME
    drive_enabled: bool = DEFAULT_DRIVE_ENABLED
    drive_remote: str = DEFAULT_DRIVE_REMOTE

    @classmethod
    def from_env(
        cls,
        root: Path | None = None,
        *,
        load_dotenv_file: bool = False,
        env: Mapping[str, str] | None = None,
    ) -> RuntimeConfig:
        return build_runtime_config(root=root, load_dotenv_file=load_dotenv_file, env=env)

    @classmethod
    def from_stories_module(cls, stories_module) -> RuntimeConfig:
        return runtime_config_from_stories(stories_module)

    def with_settings(self, values: Mapping[str, str]) -> RuntimeConfig:
        return runtime_config_from_settings(values, base=self)


def default_root() -> Path:
    if getattr(sys, 'frozen', False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def _parse_bool(raw: object, default: bool = DEFAULT_DRIVE_ENABLED) -> bool:
    if isinstance(raw, bool):
        return raw
    if raw is None:
        return default
    return str(raw).strip().lower() in ('1', 'true', 'yes', 'sim')


def build_runtime_config(
    root: Path | None = None,
    *,
    load_dotenv_file: bool = False,
    env: Mapping[str, str] | None = None,
) -> RuntimeConfig:
    """Constrói um RuntimeConfig a partir do diretório raiz e variáveis de ambiente/.env."""
    base_root = Path(root).resolve() if root is not None else default_root()
    if load_dotenv_file:
        load_dotenv(base_root / '.env')
    source = env if env is not None else os.environ
    state_dir = base_root / 'state'
    return RuntimeConfig(
        root=base_root,
        video_dir=base_root / 'data' / 'cache',
        state_dir=state_dir,
        work_dir=state_dir / 'work',
        db_path=state_dir / 'stories.sqlite3',
        session_path=state_dir / 'session.json',
        thumb_path=state_dir / 'thumbnail.jpg',
        timezone=str(source.get('TIMEZONE') or DEFAULT_TIMEZONE).strip() or DEFAULT_TIMEZONE,
        post_time=str(source.get('POST_TIME') or DEFAULT_POST_TIME).strip() or DEFAULT_POST_TIME,
        drive_enabled=_parse_bool(source.get('DRIVE_ENABLED'), DEFAULT_DRIVE_ENABLED),
        drive_remote=str(source.get('DRIVE_REMOTE') or DEFAULT_DRIVE_REMOTE).strip() or DEFAULT_DRIVE_REMOTE,
    )


def runtime_config_from_stories(stories_module) -> RuntimeConfig:
    """Constrói um RuntimeConfig refletindo os atributos atuais do módulo stories (compatibilidade)."""
    root = Path(getattr(stories_module, 'ROOT', default_root()))
    state_dir = Path(getattr(stories_module, 'STATE_DIR', root / 'state'))
    return RuntimeConfig(
        root=root,
        video_dir=Path(getattr(stories_module, 'VIDEO_DIR', root / 'data' / 'cache')),
        state_dir=state_dir,
        work_dir=Path(getattr(stories_module, 'WORK_DIR', state_dir / 'work')),
        db_path=Path(getattr(stories_module, 'DB_PATH', state_dir / 'stories.sqlite3')),
        session_path=Path(getattr(stories_module, 'SESSION_PATH', state_dir / 'session.json')),
        thumb_path=Path(getattr(stories_module, 'THUMB_PATH', state_dir / 'thumbnail.jpg')),
        timezone=str(getattr(stories_module, 'TIMEZONE', DEFAULT_TIMEZONE)),
        post_time=str(getattr(stories_module, 'POST_TIME', DEFAULT_POST_TIME)),
        drive_enabled=bool(getattr(stories_module, 'DRIVE_ENABLED', DEFAULT_DRIVE_ENABLED)),
        drive_remote=str(getattr(stories_module, 'DRIVE_REMOTE', DEFAULT_DRIVE_REMOTE)),
    )


def runtime_config_from_settings(
    values: Mapping[str, str],
    *,
    base: RuntimeConfig | None = None,
) -> RuntimeConfig:
    """Cria novo RuntimeConfig aplicando campos de configuração do .env sobre uma base."""
    cfg = base or get_runtime_config()
    return replace(
        cfg,
        drive_enabled=_parse_bool(values.get('DRIVE_ENABLED'), cfg.drive_enabled),
        drive_remote=str(values.get('DRIVE_REMOTE', cfg.drive_remote)).strip(),
        timezone=str(values.get('TIMEZONE', cfg.timezone)).strip() or cfg.timezone,
        post_time=str(values.get('POST_TIME', cfg.post_time)).strip() or cfg.post_time,
    )


_ACTIVE_CONFIG: RuntimeConfig | None = None


def get_runtime_config() -> RuntimeConfig:
    global _ACTIVE_CONFIG
    if _ACTIVE_CONFIG is None:
        _ACTIVE_CONFIG = build_runtime_config(load_dotenv_file=True)
    return _ACTIVE_CONFIG


def set_runtime_config(config: RuntimeConfig) -> RuntimeConfig:
    global _ACTIVE_CONFIG
    _ACTIVE_CONFIG = config
    return _ACTIVE_CONFIG


def update_runtime_config(values: Mapping[str, str], *, config: RuntimeConfig | None = None) -> RuntimeConfig:
    """Atualiza um RuntimeConfig in-place (ou o ativo global) com novos valores normalizados."""
    target = config if config is not None else get_runtime_config()
    target.drive_enabled = _parse_bool(values.get('DRIVE_ENABLED'), target.drive_enabled)
    if 'DRIVE_REMOTE' in values:
        target.drive_remote = str(values['DRIVE_REMOTE']).strip()
    if 'TIMEZONE' in values and str(values['TIMEZONE']).strip():
        target.timezone = str(values['TIMEZONE']).strip()
    if 'POST_TIME' in values and str(values['POST_TIME']).strip():
        target.post_time = str(values['POST_TIME']).strip()
    return target


def now_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def local_now(tz_name: str | None = None) -> datetime:
    tz = tz_name or get_runtime_config().timezone
    return datetime.now(ZoneInfo(tz))


def current_profile_name() -> str:
    return os.getenv('IG_USERNAME', '').strip() or 'default'
