"""Motor estruturado (contrato V1/V2) para leitura segura, publicação confirmada e pausa."""

from __future__ import annotations

import os

from ..scheduler_info import get_start_with_windows
from .incidents import IncidentTracker
from .operations import (
    get_protected_framed_hashes,
    publish_confirmed,
    resolve_attempt,
    sync_queue,
)
from .pause import (
    clear_pause,
    compute_next_scheduled_run,
    get_pause_state,
    set_pause_until,
)
from .runtime import (
    CONTRACT_VERSION,
    Clock,
    clear_media_inspect_cache,
    inspect_media_file,
)
from .snapshots import (
    get_dashboard_snapshot,
    get_dashboard_state_fingerprint,
    get_history_page,
    get_tray_status_snapshot,
)

__all__ = [
    "CONTRACT_VERSION",
    "Clock",
    "IncidentTracker",
    "clear_media_inspect_cache",
    "clear_pause",
    "compute_next_scheduled_run",
    "get_dashboard_snapshot",
    "get_dashboard_state_fingerprint",
    "get_history_page",
    "get_pause_state",
    "get_protected_framed_hashes",
    "get_start_with_windows",
    "get_tray_status_snapshot",
    "inspect_media_file",
    "os",
    "publish_confirmed",
    "resolve_attempt",
    "set_pause_until",
    "sync_queue",
]
