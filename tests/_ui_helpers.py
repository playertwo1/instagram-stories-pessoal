"""Shared UI, media stub, and AppBackend test helpers."""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from stories_app.engine import Clock
from stories_app.health import HealthService
from stories_app.ui.backend import AppBackend
from stories_app.ui.demo import make_synthetic_mp4

__all__ = [
    "default_schedule_status",
    "make_synthetic_mp4",
    "make_test_backend",
    "probe_vertical_ok",
    "probe_vertical_summary",
    "pump_until",
]

_UNSET: Any = object()


def pump_until(
    predicate: Callable[[], object],
    *,
    app: QApplication | None = None,
    timeout_ms: int = 5000,
    poll_ms: int = 20,
    message: str = "Timeout aguardando atualização assíncrona da UI",
) -> None:
    """Process Qt events until ``predicate()`` becomes truthy or timeout expires."""
    qt_app = app or QApplication.instance()
    if qt_app is None:
        raise RuntimeError("Nenhuma instância de QApplication ativa.")
    deadline = time.monotonic() + (timeout_ms / 1000.0)
    while time.monotonic() < deadline:
        qt_app.processEvents()
        if predicate():
            return
        QTest.qWait(poll_ms)
    qt_app.processEvents()
    if not predicate():
        raise AssertionError(message)


def probe_vertical_ok(duration: str = "10.0") -> dict[str, Any]:
    """Return a valid 1080x1920 ffprobe JSON payload for vertical Story videos."""
    return {
        "format": {"duration": duration, "size": "1048576"},
        "streams": [
            {
                "codec_type": "video",
                "codec_name": "h264",
                "width": 1080,
                "height": 1920,
            },
            {"codec_type": "audio", "codec_name": "aac"},
        ],
    }


def probe_vertical_summary(duration: float = 5.0) -> dict[str, Any]:
    """Return a valid 1080x1920 inspect_media_file summary dict."""
    return {
        "ok": True,
        "status": "ok",
        "width": 1080,
        "height": 1920,
        "duration": duration,
        "summary": "OK",
        "error": None,
    }


def default_schedule_status() -> dict[str, Any]:
    """Return a ready Windows Task Scheduler status payload for UI tests."""
    return {
        "supported": True,
        "task_name": "InstagramStoriesPessoal",
        "exists": True,
        "enabled": True,
        "state": "Ready",
        "last_run_at": None,
        "next_run_at": "2026-12-03T09:00:00-03:00",
        "last_result": 0,
        "timezone_mismatch": False,
        "stale": False,
        "error": None,
    }


def make_test_backend(
    *,
    base_dir: Path | None = None,
    db_path: Path | None = None,
    video_dir: Path | None = None,
    work_dir: Path | None = None,
    thumb_dir: Path | None = None,
    lock_path: Path | None = None,
    session_path: Path | None = None,
    clock: Clock | None = None,
    drive_sync_fn: Callable[[], None] | None = _UNSET,
    uploader: Callable[[Path, Path, str], object] | None = _UNSET,
    schedule_inspector: Callable[[], dict[str, Any]] | None = _UNSET,
    startup_toggle_fn: Callable[[bool], bool] | None = _UNSET,
    health_service: HealthService | None = None,
    open_video_fn: Callable[[Path], None] | None = None,
    is_demo: bool = True,
) -> AppBackend:
    """Create an isolated AppBackend for UI tests with configurable overrides."""
    if base_dir is not None:
        db_path = db_path or (base_dir / "stories.sqlite3")
        video_dir = video_dir or (base_dir / "cache")
        work_dir = work_dir or (base_dir / "work")
        thumb_dir = thumb_dir or (base_dir / "thumbs")
        lock_path = lock_path or (base_dir / "process.lock")
        session_path = session_path or (base_dir / "session.json")
    return AppBackend(
        db_path=db_path,
        video_dir=video_dir,
        work_dir=work_dir,
        thumb_dir=thumb_dir,
        lock_path=lock_path,
        session_path=session_path,
        clock=clock,
        drive_sync_fn=(lambda: None) if drive_sync_fn is _UNSET else drive_sync_fn,
        uploader=(
            (lambda s, t, m: type("S", (), {"pk": "pk-1"})())
            if uploader is _UNSET
            else uploader
        ),
        schedule_inspector=(
            default_schedule_status
            if schedule_inspector is _UNSET
            else schedule_inspector
        ),
        startup_toggle_fn=(
            (lambda enabled: enabled)
            if startup_toggle_fn is _UNSET
            else startup_toggle_fn
        ),
        health_service=health_service,
        open_video_fn=open_video_fn,
        is_demo=is_demo,
    )
