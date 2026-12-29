"""Ponte entre a interface gráfica e o motor SQLite/FFmpeg."""

from __future__ import annotations

import copy
import os
import sqlite3
import subprocess
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices

from stories_app import settings_store
from stories_app.core.publish import auth_client as _core_auth_client
from stories_app.core.queries import database as _core_database
from stories_app.engine import (
    Clock,
    IncidentTracker,
    clear_pause,
    get_dashboard_snapshot,
    get_dashboard_state_fingerprint,
    get_history_page,
    get_protected_framed_hashes,
    get_tray_status_snapshot,
    publish_confirmed,
    resolve_attempt,
    set_pause_until,
    sync_queue,
)
from stories_app.engine.runtime import (
    _loaded_stories_module,
    _resolve_config,
    _resolve_make_thumbnail_fn,
)
from stories_app.framing import FramedCopyResult
from stories_app.health import HealthService
from stories_app.sanitizer import sanitize_text
from stories_app.scheduler_info import (
    TASK_NAME,
    build_schedule_status,
    inspect_windows_task,
    set_start_with_windows,
)


class AppBackend:
    """Ponte entre a UI e o motor SQLite/FFmpeg (suporta ambiente real ou isolado de testes)."""

    def __init__(
        self,
        *,
        db_path: Path | None = None,
        video_dir: Path | None = None,
        work_dir: Path | None = None,
        thumb_dir: Path | None = None,
        lock_path: Path | None = None,
        session_path: Path | None = None,
        clock: Clock | None = None,
        drive_sync_fn: Callable[[], None] | None = None,
        uploader: Callable[[Path, Path, str], object] | None = None,
        schedule_inspector: Callable[[], dict] | None = None,
        open_video_fn: Callable[[Path], None] | None = None,
        startup_toggle_fn: Callable[[bool], bool] | None = None,
        health_service: HealthService | None = None,
        two_factor_code_provider: Callable[[], str | None] | None = None,
        register_task_fn: Callable[[str], tuple[bool, str]] | None = None,
        is_demo: bool = False,
    ) -> None:
        cfg = _resolve_config()
        self.db_path = db_path or cfg.db_path
        self.video_dir = video_dir or cfg.video_dir
        self.work_dir = work_dir or cfg.work_dir
        self.thumb_dir = thumb_dir or (cfg.state_dir / "ui_thumbs")
        self.lock_path = lock_path or (cfg.state_dir / "process.lock")
        self.session_path = session_path or cfg.session_path
        self.clock = clock or Clock()
        self.drive_sync_fn = drive_sync_fn
        self.uploader = uploader
        self.schedule_inspector = schedule_inspector
        self.open_video_fn = open_video_fn or self._default_open_video
        self.startup_toggle_fn = startup_toggle_fn or (
            lambda enabled: set_start_with_windows(enabled, _resolve_config().root)
        )
        self.two_factor_code_provider = two_factor_code_provider
        self.register_task_fn = register_task_fn
        self.is_demo = is_demo
        self._health_service = health_service
        self._cached_schedule: dict | None = None
        self._last_snapshot_fingerprint: tuple | None = None
        self._cached_tray_status: dict | None = None
        self._cached_tray_fingerprint: tuple | None = None
        self._notifications_drained: bool = False
        self.last_framed_thumb_error: str | None = None

    def _login_instagram(self):
        stories_mod = _loaded_stories_module()
        if stories_mod is not None and hasattr(stories_mod, "auth_client"):
            return stories_mod.auth_client(
                interactive=False, code_provider=self.two_factor_code_provider
            )
        return _core_auth_client(
            interactive=False,
            code_provider=self.two_factor_code_provider,
            config=_resolve_config(),
        )

    @property
    def health_service(self) -> HealthService:
        """Serviço de configuração/diagnóstico; por padrão usa o .env e o ambiente reais."""
        if self._health_service is None:
            cfg = _resolve_config()
            self._health_service = HealthService(
                env_path=cfg.root / ".env",
                video_dir=self.video_dir,
                state_dir=self.db_path.parent,
                session_path=self.session_path,
                db_path=self.db_path,
                stories_module=_loaded_stories_module(),
                schedule_inspector=self.schedule_inspector or inspect_windows_task,
                register_task_fn=self.register_task_fn,
                login_fn=self._login_instagram,
                app_root=cfg.root,
            )
        return self._health_service

    def _connect(self) -> sqlite3.Connection:
        stories_mod = _loaded_stories_module()
        if stories_mod is not None and hasattr(stories_mod, "database"):
            return stories_mod.database(self.db_path)
        return _core_database(self.db_path, config=_resolve_config())

    def _default_open_video(self, path: Path) -> None:
        if os.name == "nt":
            try:
                os.startfile(str(path))  # type: ignore[attr-defined]
            except OSError as exc:
                raise RuntimeError(
                    f"Não foi possível abrir o vídeo no player padrão: {sanitize_text(str(exc))}"
                ) from exc
        else:
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
                raise RuntimeError(
                    "Não foi possível abrir o vídeo no player padrão do sistema."
                )

    def _tray_schedule_inspector(self) -> Callable[[], dict] | None:
        cached = self._cached_schedule
        if cached is not None:
            cached_copy = dict(cached)

            def _cached_provider() -> dict:
                return dict(cached_copy)

            return _cached_provider
        if self.schedule_inspector is not None:

            def _unknown_provider() -> dict:
                return build_schedule_status(
                    supported=os.name == "nt",
                    task_name=TASK_NAME,
                    state="unknown",
                    stale=True,
                )

            return _unknown_provider
        return None

    @staticmethod
    def _is_non_empty_file(path: Path) -> bool:
        try:
            return path.is_file() and path.stat().st_size > 0
        except OSError:
            return False

    @staticmethod
    def _extract_tray_envelope(snap: dict) -> dict:
        keys = (
            "version",
            "generated_at_utc",
            "timezone",
            "local_now",
            "account",
            "tray_state",
            "tray_label",
            "today_status",
            "headline",
            "cycle",
            "attempt_summary",
            "pause",
            "blocking_reason",
        )
        return copy.deepcopy({k: snap.get(k) for k in keys if k in snap})

    def _schedule_cache_key(self) -> tuple | None:
        sched = self._cached_schedule
        if sched is None:
            return None
        return (
            bool(sched.get("supported")),
            bool(sched.get("exists")),
            bool(sched.get("enabled")),
            sched.get("state"),
            bool(sched.get("timezone_mismatch")),
            bool(sched.get("time_mismatch")),
            sched.get("scheduled_time"),
        )

    def _build_cached_tray_response(
        self,
        conn: sqlite3.Connection,
        *,
        unchanged: bool = False,
    ) -> tuple[dict, None, dict | None]:
        assert self._cached_tray_status is not None
        status = copy.deepcopy(self._cached_tray_status)
        status["generated_at_utc"] = self.clock.utc_now_iso()
        status["local_now"] = self.clock.local_now().isoformat(timespec="seconds")
        if unchanged:
            status["unchanged"] = True
        if self._notifications_drained:
            notif: dict | None = None
        else:
            notif = IncidentTracker(conn, clock=self.clock).pending_notification(status)
            self._notifications_drained = notif is None
        return status, None, notif

    def load_tray_status(self) -> tuple[dict, str | None, dict | None]:
        """Carrega apenas o estado leve da bandeja e notificações (sem disco, .env, keyring ou histórico)."""
        conn = self._connect()
        try:
            fingerprint = self._compute_state_fingerprint(conn)
            if (
                self._cached_tray_fingerprint is not None
                and fingerprint == self._cached_tray_fingerprint
                and self._cached_tray_status is not None
            ):
                return self._build_cached_tray_response(conn, unchanged=False)
            status = get_tray_status_snapshot(
                conn,
                clock=self.clock,
                schedule_inspector=self._tray_schedule_inspector(),
                allow_schedule_subprocess=False,
            )
            notif = IncidentTracker(conn, clock=self.clock).pending_notification(status)
            self._cached_tray_status = self._extract_tray_envelope(status)
            self._cached_tray_fingerprint = fingerprint
            self._notifications_drained = notif is None
            return status, None, notif
        finally:
            conn.close()

    @staticmethod
    def _path_stat_key(path: Path) -> tuple[bool, int, int]:
        try:
            st = os.stat(path)
            return (True, st.st_mtime_ns, st.st_size)
        except OSError:
            return (False, 0, 0)

    def _compose_state_fingerprint(self, db_fingerprint: tuple) -> tuple:
        env_path = (
            self._health_service.env_path
            if self._health_service is not None
            else (_resolve_config().root / ".env")
        )
        cache_version = (
            self._health_service.cache_version
            if (not self.is_demo and self._health_service is not None)
            else 0
        )
        return (
            db_fingerprint,
            self._path_stat_key(self.video_dir),
            self._path_stat_key(env_path),
            self._path_stat_key(self.session_path),
            cache_version,
            self.is_demo,
            self._schedule_cache_key(),
        )

    def invalidate_snapshot_cache(self) -> None:
        """Invalida a assinatura do último snapshot para forçar recarga completa no próximo poll."""
        self._last_snapshot_fingerprint = None

    def _compute_state_fingerprint(self, conn: sqlite3.Connection) -> tuple:
        return self._compose_state_fingerprint(
            get_dashboard_state_fingerprint(conn, clock=self.clock)
        )

    def load_snapshot(
        self,
        *,
        page: int = 1,
        page_size: int = 20,
        status_filter: str | None = None,
        date_filter: str | None = None,
        probe_media: bool = True,
        light_poll: bool = False,
        periodic: bool = False,
        include_history: bool = True,
    ) -> tuple[dict, str | None, dict | None]:
        if light_poll:
            return self.load_tray_status()
        conn = self._connect()
        try:
            db_fingerprint: tuple | None = None
            if periodic:
                db_fingerprint = get_dashboard_state_fingerprint(conn, clock=self.clock)
                fingerprint = self._compose_state_fingerprint(db_fingerprint)
                if (
                    self._last_snapshot_fingerprint is not None
                    and fingerprint == self._last_snapshot_fingerprint
                    and self._cached_tray_status is not None
                ):
                    return self._build_cached_tray_response(conn, unchanged=True)
            else:
                self._cached_tray_status = None
                self._cached_tray_fingerprint = None
                self._notifications_drained = False

            dir_stats: dict[str, int] = {}
            fingerprint_out: list[tuple] = []
            snap = get_dashboard_snapshot(
                conn,
                page=page,
                page_size=page_size,
                status_filter=status_filter,
                date_filter=date_filter,
                video_dir=self.video_dir,
                clock=self.clock,
                schedule_inspector=self.schedule_inspector,
                probe_media=probe_media,
                allow_schedule_subprocess=True,
                session_path=self.session_path,
                include_history=include_history,
                _dir_stats=dir_stats,
                _fingerprint_out=fingerprint_out if db_fingerprint is None else None,
            )
            if isinstance(snap.get("schedule"), dict):
                self._cached_schedule = dict(snap["schedule"])
            thumb_file: str | None = None
            thumb_error: str | None = None
            cand = snap.get("next_candidate")
            if cand and cand.get("file_exists", Path(cand["path"]).is_file()):
                target_thumb: Path | None = (
                    self.thumb_dir / f"{cand['sha256'][:16]}.jpg"
                )
                if target_thumb is not None and not self._is_non_empty_file(
                    target_thumb
                ):
                    try:
                        target_thumb.unlink(missing_ok=True)
                    except OSError:
                        pass
                    try:
                        _resolve_make_thumbnail_fn(_resolve_config())(
                            Path(cand["path"]), output_path=target_thumb
                        )
                    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
                        thumb_error = (
                            sanitize_text(str(exc))
                            or "Não foi possível gerar a prévia local do vídeo."
                        )
                        target_thumb = None
                if target_thumb is not None and self._is_non_empty_file(target_thumb):
                    thumb_file = str(target_thumb)
                elif thumb_error is None:
                    thumb_error = "Não foi possível gerar a prévia local do vídeo."
            snap["thumb_error"] = thumb_error
            notif = IncidentTracker(conn, clock=self.clock).pending_notification(snap)
            if not self.is_demo:
                service = self.health_service
                cfg = service.settings()
                errors = settings_store.validate(cfg)
                username = cfg.get("IG_USERNAME", "").strip()
                user_valid = bool(username) and "IG_USERNAME" not in errors
                pwd_ok = user_valid and service.has_password(username=username)
                snap["setup_state"] = {
                    "username": username,
                    "user_valid": user_valid,
                    "has_password": pwd_ok,
                    "mp4_count": dir_stats.get("mp4_count", 0),
                    "post_time": cfg.get("POST_TIME") or "09:00",
                }
            else:
                snap["setup_state"] = None
            if db_fingerprint is None:
                db_fingerprint = (
                    fingerprint_out[0]
                    if fingerprint_out
                    else get_dashboard_state_fingerprint(conn, clock=self.clock)
                )
            final_fingerprint = self._compose_state_fingerprint(db_fingerprint)
            self._last_snapshot_fingerprint = final_fingerprint
            self._cached_tray_status = self._extract_tray_envelope(snap)
            self._cached_tray_fingerprint = final_fingerprint
            self._notifications_drained = notif is None
            return snap, thumb_file, notif
        finally:
            conn.close()

    def load_history_page(
        self,
        *,
        page: int = 1,
        page_size: int = 10,
        status_filter: str | None = None,
        date_filter: str | None = None,
    ) -> dict:
        conn = self._connect()
        try:
            return get_history_page(
                conn,
                page=page,
                page_size=page_size,
                status_filter=status_filter,
                date_filter=date_filter,
                clock=self.clock,
            )
        finally:
            conn.close()

    def sync_now(self) -> dict:
        conn = self._connect()
        try:
            return sync_queue(
                conn,
                video_dir=self.video_dir,
                lock_path=self.lock_path,
                drive_sync_fn=self.drive_sync_fn,
                clock=self.clock,
            )
        finally:
            conn.close()

    def publish(
        self, candidate_identity: dict, *, allow_during_pause: bool = False
    ) -> dict:
        conn = self._connect()
        try:
            return publish_confirmed(
                conn,
                candidate_identity,
                allow_during_pause=allow_during_pause,
                do_sync=False,
                drive_sync_fn=self.drive_sync_fn,
                uploader=self.uploader,
                clock=self.clock,
                video_dir=self.video_dir,
                work_dir=self.work_dir,
                thumb_dir=self.thumb_dir,
                lock_path=self.lock_path,
            )
        finally:
            conn.close()

    def resolve(self, attempt_id: int, resolution: str) -> dict:
        conn = self._connect()
        try:
            return resolve_attempt(
                conn,
                attempt_id,
                resolution,
                work_dir=self.work_dir,
                clock=self.clock,
            )
        finally:
            conn.close()

    def pause_until(self, day_iso: str) -> dict:
        conn = self._connect()
        try:
            return set_pause_until(conn, day_iso, clock=self.clock)
        finally:
            conn.close()

    def resume(self) -> dict:
        conn = self._connect()
        try:
            return clear_pause(conn, clock=self.clock)
        finally:
            conn.close()

    def load_framed_thumb(self, framed_copy: FramedCopyResult) -> str | None:
        self.last_framed_thumb_error = None
        if not framed_copy.copy_path.is_file():
            self.last_framed_thumb_error = (
                "A cópia local 9:16 não foi encontrada para gerar a prévia."
            )
            return None
        target_thumb = self.thumb_dir / f"framed_{framed_copy.copy_sha256[:16]}.jpg"
        if not self._is_non_empty_file(target_thumb):
            try:
                target_thumb.unlink(missing_ok=True)
            except OSError:
                pass
            try:
                _resolve_make_thumbnail_fn(_resolve_config())(
                    framed_copy.copy_path, output_path=target_thumb
                )
            except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
                self.last_framed_thumb_error = (
                    sanitize_text(str(exc))
                    or "Não foi possível gerar a prévia da cópia 9:16."
                )
                return None
        if self._is_non_empty_file(target_thumb):
            return str(target_thumb)
        self.last_framed_thumb_error = "Não foi possível gerar a prévia da cópia 9:16."
        return None

    def protected_framed_hashes(self) -> set[str]:
        conn = self._connect()
        try:
            return get_protected_framed_hashes(conn)
        finally:
            conn.close()
