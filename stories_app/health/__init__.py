"""Testes de saúde do Stories Pessoal: fachada de compatibilidade do pacote.

Os testes offline não tocam em rede, em conta ou em mídia. Os ativos (rclone/ffprobe) só leem.
O login no Instagram é uma função separada, chamada apenas por ação explícita do usuário.
Nada aqui publica, sincroniza ou altera arquivos de mídia.
"""

from __future__ import annotations

from .active import (
    _check_drive_list,
    _check_probe_sample,
    _check_tool_run,
    check_instagram_login,
    run_active_checks,
)
from .models import (
    _REQUIRED_PACKAGES,
    _TOOL_LABELS,
    FAIL,
    OK,
    SKIP,
    WARN,
    CheckResult,
    _has_package,
    _r,
    summarize,
)
from .offline import (
    _cache_media_check,
    _db_check,
    _schedule_check,
    _writable,
    run_offline_checks,
)
from .service import HealthService

__all__ = [
    "FAIL",
    "OK",
    "SKIP",
    "WARN",
    "CheckResult",
    "HealthService",
    "_REQUIRED_PACKAGES",
    "_TOOL_LABELS",
    "_cache_media_check",
    "_check_drive_list",
    "_check_probe_sample",
    "_check_tool_run",
    "_db_check",
    "_has_package",
    "_r",
    "_schedule_check",
    "_writable",
    "check_instagram_login",
    "run_active_checks",
    "run_offline_checks",
    "summarize",
]
