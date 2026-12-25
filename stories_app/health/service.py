"""Serviço de saúde, cache de configurações e remediação sem acoplamento ao Qt."""

from __future__ import annotations

import os
import shutil
import subprocess
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .. import settings_store as ss
from .. import tools
from .active import check_instagram_login, run_active_checks
from .models import SKIP, CheckResult
from .offline import _resolve_db_check, run_offline_checks


class HealthService:
    """Reúne caminhos e dependências para a interface (e os testes) sem acoplar ao Qt."""

    def __init__(
        self,
        *,
        env_path: Path,
        video_dir: Path,
        state_dir: Path,
        session_path: Path,
        db_path: Path,
        stories_module=None,
        runtime_config=None,
        which: Callable[[str], str | None] = shutil.which,
        runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
        password_get: Callable[[str, str], str | None] | None = None,
        password_set: Callable[[str, str, str], None] | None = None,
        schedule_inspector: Callable[[], dict] | None = None,
        register_task_fn: Callable[[str], tuple[bool, str]] | None = None,
        login_fn: Callable[[], object] | None = None,
        enable_active: bool = True,
        app_root: Path | None = None,
    ) -> None:
        self.app_root = app_root
        self.env_path = env_path
        self.video_dir = video_dir
        self.state_dir = state_dir
        self.session_path = session_path
        self.db_path = db_path
        self.stories_module = stories_module
        self.runtime_config = runtime_config
        self.which = which
        self.runner = runner
        self.password_get = password_get
        self.password_set = password_set
        self.schedule_inspector = schedule_inspector
        self.register_task_fn = register_task_fn
        self.login_fn = login_fn
        self.enable_active = enable_active
        self._cache_lock = threading.RLock()
        self._cache_version = 0
        self._settings_cache_key: tuple[bool, int, int] | None = None
        self._settings_cache_value: dict[str, str] | None = None
        self._password_cache: dict[tuple[tuple[bool, int, int], str], bool] = {}

    @property
    def cache_version(self) -> int:
        with self._cache_lock:
            return self._cache_version

    def _env_stat_key(self) -> tuple[bool, int, int]:
        try:
            st = os.stat(self.env_path)
            return (True, st.st_mtime_ns, st.st_size)
        except OSError:
            return (False, 0, 0)

    def invalidate_cache(self) -> None:
        with self._cache_lock:
            self._settings_cache_key = None
            self._settings_cache_value = None
            self._password_cache.clear()
            self._cache_version += 1

    def settings(self) -> dict[str, str]:
        stat_key = self._env_stat_key()
        with self._cache_lock:
            if (
                self._settings_cache_value is not None
                and self._settings_cache_key == stat_key
            ):
                return dict(self._settings_cache_value)
            version_before = self._cache_version
        data = ss.read_settings(self.env_path)
        with self._cache_lock:
            if self._cache_version == version_before:
                self._settings_cache_key = stat_key
                self._settings_cache_value = dict(data)
        return dict(data)

    def save(self, values: dict[str, str]) -> dict[str, str]:
        saved = ss.save_settings(self.env_path, values)
        if self.runtime_config is not None or self.stories_module is not None:
            ss.apply_to_runtime(saved, self.stories_module, config=self.runtime_config)
        self.invalidate_cache()
        from ..scheduler_info import invalidate_windows_task_cache

        invalidate_windows_task_cache()
        return saved

    def has_password(self, username: str | None = None) -> bool:
        target_user = (
            (username if username is not None else self.settings()["IG_USERNAME"])
            .strip()
            .lstrip("@")
        )
        cache_key = (self._env_stat_key(), target_user)
        with self._cache_lock:
            if cache_key in self._password_cache:
                return self._password_cache[cache_key]
            version_before = self._cache_version
        result = ss.has_password(target_user, get=self.password_get)
        with self._cache_lock:
            if self._cache_version == version_before:
                self._password_cache[cache_key] = result
        return result

    def save_password(self, password: str, *, username: str | None = None) -> None:
        target_user = (
            (username if username is not None else self.settings()["IG_USERNAME"])
            .strip()
            .lstrip("@")
        )
        ss.store_password(target_user, password, set_fn=self.password_set)
        self.invalidate_cache()

    def offline(self, *, include_schedule: bool = True) -> list[CheckResult]:
        if self.enable_active:
            tools.refresh_path(self.app_root)
        return run_offline_checks(
            env_path=self.env_path,
            video_dir=self.video_dir,
            state_dir=self.state_dir,
            session_path=self.session_path,
            db_path=self.db_path,
            which=self.which,
            password_get=self.password_get,
            schedule_inspector=self.schedule_inspector if include_schedule else None,
        )

    def active(self) -> list[CheckResult]:
        if not self.enable_active:
            return [
                CheckResult(
                    "active",
                    "Testes de ferramentas e Drive",
                    SKIP,
                    "Indisponíveis neste modo.",
                )
            ]
        cfg = self.settings()
        db_check_fn = _resolve_db_check()
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_active = pool.submit(
                run_active_checks,
                settings=cfg,
                video_dir=self.video_dir,
                run=self.runner,
                which=self.which,
            )
            f_db = pool.submit(db_check_fn, self.db_path, deep=True)
            return f_active.result() + [f_db.result()]

    def run_all(self) -> list[CheckResult]:
        if self.enable_active:
            tools.refresh_path(self.app_root)
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_off = pool.submit(self.offline)
            f_act = pool.submit(self.active)
            return f_off.result() + f_act.result()

    def install_tool(
        self, tool: str, *, cancel_event: threading.Event | None = None
    ) -> tuple[bool, str]:
        if not self.enable_active:
            return False, "Indisponível no modo de demonstração."
        return tools.install(
            tool,
            run=self.runner,
            which=self.which,
            app_root=self.app_root,
            cancel_event=cancel_event,
        )

    def connect_drive(
        self, *, cancel_event: threading.Event | None = None
    ) -> tuple[bool, str]:
        if not self.enable_active:
            return False, "Indisponível no modo de demonstração."
        if not self.which("rclone"):
            return False, "Instale o conector do Google Drive primeiro."
        return tools.connect_drive(
            self.settings()["DRIVE_REMOTE"],
            run=self.runner,
            cancel_event=cancel_event,
        )

    def register_task(self) -> tuple[bool, str]:
        hhmm = self.settings().get("POST_TIME") or "09:00"
        if self.register_task_fn is not None:
            return self.register_task_fn(hhmm)
        if not self.enable_active:
            return False, "Indisponível no modo de demonstração."
        from ..scheduler_info import register_windows_task

        return register_windows_task(hhmm, self.app_root or self.env_path.parent)

    def login(self) -> CheckResult:
        if self.login_fn is None:
            return CheckResult(
                "ig_login", "Login no Instagram", SKIP, "Indisponível neste modo."
            )
        return check_instagram_login(self.login_fn)
