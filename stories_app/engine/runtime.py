"""Configuração em tempo de execução, relógio e inspeção de mídia do motor."""

from __future__ import annotations

import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from ..core.config import (
    RuntimeConfig,
    get_runtime_config,
    runtime_config_from_stories,
)
from ..core.config import (
    local_now as _core_local_now,
)
from ..core.media import (
    clear_media_inspect_cache as clear_media_inspect_cache,
)
from ..core.media import (
    inspect_media_file as _core_inspect_media_file,
)
from ..core.media import (
    make_thumbnail as _core_make_thumbnail,
)
from ..core.media import (
    media_probe as _core_media_probe,
)
from ..core.publish import (
    StoryUploadClient,
)
from ..core.publish import (
    auth_client as _core_auth_client,
)
from ..core.sync import (
    sync_drive as _core_sync_drive,
)

CONTRACT_VERSION = 1


def _loaded_stories_module():
    """Retorna o módulo `stories` apenas se já estiver carregado (sem importação circular)."""
    return sys.modules.get("stories")


def _resolve_config(config: RuntimeConfig | None = None) -> RuntimeConfig:
    if config is not None:
        return config
    stories_mod = _loaded_stories_module()
    if stories_mod is not None:
        return runtime_config_from_stories(stories_mod)
    return get_runtime_config()


def _resolve_local_now_fn(
    config: RuntimeConfig | None = None,
) -> Callable[[], datetime]:
    if config is None:
        stories_mod = _loaded_stories_module()
        if stories_mod is not None:
            return stories_mod.local_now
    tz = (config or get_runtime_config()).timezone
    return lambda: _core_local_now(tz)


def _resolve_media_probe_fn() -> Callable[[Path], dict]:
    stories_mod = _loaded_stories_module()
    if stories_mod is not None:
        default_probe = getattr(stories_mod, "_DEFAULT_MEDIA_PROBE", None)
        if stories_mod.media_probe is not default_probe:
            return stories_mod.media_probe
    return _core_media_probe


def _resolve_make_thumbnail_fn(config: RuntimeConfig) -> Callable[..., Path]:
    stories_mod = _loaded_stories_module()
    if stories_mod is not None:
        return stories_mod.make_thumbnail
    return lambda p, output_path=None, cancel_event=None: _core_make_thumbnail(
        p, output_path=output_path, config=config, cancel_event=cancel_event
    )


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
        return self.local_now().astimezone(UTC).isoformat(timespec="seconds")


def inspect_media_file(path: Path) -> dict:
    """Inspeção somente leitura com ffprobe em passagem única. Nunca altera o original."""
    return _core_inspect_media_file(path, probe_fn=_resolve_media_probe_fn())
