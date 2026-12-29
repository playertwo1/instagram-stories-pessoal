"""Janela principal e ícone da bandeja do Windows (PySide6/Qt)."""

from __future__ import annotations

import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QMainWindow,
    QMessageBox,
    QSystemTrayIcon,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from stories_app.core.config import current_profile_name
from stories_app.engine.runtime import _resolve_config
from stories_app.framing import FramedCopyResult
from stories_app.scheduler_info import invalidate_windows_task_cache, update_task_time
from stories_app.ui.actions import WindowActionsMixin
from stories_app.ui.backend import AppBackend
from stories_app.ui.config_tab import ConfigTab
from stories_app.ui.controller import UIStateController
from stories_app.ui.crash_log import install_crash_log
from stories_app.ui.demo import create_demo_backend
from stories_app.ui.diagnostics_tab import DiagnosticsTab
from stories_app.ui.dialogs import TwoFactorBridge
from stories_app.ui.framing_dialog import FramingDialog
from stories_app.ui.history_tab import HistoryTab
from stories_app.ui.next_tab import NextTab, ThumbKey
from stories_app.ui.queue_tab import QueueTab
from stories_app.ui.refresh import WindowRefreshMixin
from stories_app.ui.shell_widgets import (
    FooterBar,
    HeaderBar,
    ShellBanners,
    WindowTrayMixin,
    setup_tray,
)
from stories_app.ui.single_instance import SingleInstanceGuard
from stories_app.ui.theme import APP_QSS, PALETTE
from stories_app.ui.updates import UpdateManager
from stories_app.ui.widgets import update_badge
from stories_app.ui.workers import WorkerPool

__all__ = ["AppBackend", "FramingDialog", "MainWindow", "QMessageBox", "run_gui"]


class MainWindow(WindowTrayMixin, WindowRefreshMixin, WindowActionsMixin, QMainWindow):
    """Painel principal com abas Próximo, Fila, Histórico, Configuração e Diagnóstico."""

    def __init__(self, backend: AppBackend, *, tray_available: bool = True) -> None:
        super().__init__()
        self.backend, self.tray_available, self.allow_quit = (
            backend,
            tray_available,
            False,
        )
        self.snapshot: dict = {}
        self.current_thumb: QPixmap | None = None
        self.framed_thumb: QPixmap | None = None
        self._current_thumb_key: ThumbKey | None = None
        self._framed_thumb_key: ThumbKey | None = None
        self._current_thumb_error: str | None = None
        self._framed_thumb_error: str | None = None
        self.active_framed_copy: FramedCopyResult | None = None
        self.ui_controller = UIStateController(self)
        self._framing_busy = self._shutting_down = False
        self._init_refresh_state()
        self._init_tray_state()
        self._was_hidden_in_tray = self._needs_full_refresh_on_show = False
        self._worker_pool = WorkerPool(self)
        self._two_factor_bridge = TwoFactorBridge(parent=self)
        if not self.backend.is_demo and self.backend.two_factor_code_provider is None:
            self.backend.two_factor_code_provider = self._two_factor_bridge.request_code
        self.setWindowTitle(
            "Stories Pessoal" + (" · Demonstração" if backend.is_demo else "")
        )
        self.setMinimumSize(760, 560)
        self.resize(960, 740)
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(18, 16, 18, 14)
        root.setSpacing(12)
        self.header = HeaderBar()
        self.header.sync_requested.connect(self.trigger_sync)
        self.header.pause_requested.connect(self.trigger_pause_or_resume)
        self.banners = ShellBanners()
        self.updates = UpdateManager(
            self, state_dir=backend.lock_path.parent, app_dir=_resolve_config().root
        )
        for w in (self.header, self.banners, self.updates.bar):
            root.addWidget(w)
        self._build_tabs(root)
        self.footer = FooterBar()
        self.footer.register_task_requested.connect(self.trigger_register_task)
        self.footer.startup_toggled.connect(self._on_startup_toggled)
        root.addWidget(self.footer)
        self.updates.bind_ui()
        self.ui_controller.busy_changed.connect(self._on_busy_changed)
        self.ui_controller.feedback_requested.connect(self.banners.show_feedback)
        self._setup_shortcuts()
        self.poll_timer = QTimer(self)
        self.poll_timer.setInterval(60_000)
        self.poll_timer.timeout.connect(self._on_poll_timer)
        self.poll_timer.start()
        self.refresh_snapshot()
        self._startup_diag_timer = QTimer(self)
        self._startup_diag_timer.setSingleShot(True)
        self._startup_diag_timer.timeout.connect(self.diag_tab.run_offline)
        self._startup_diag_timer.start(1500)

    @property
    def _busy(self) -> bool:
        return self.ui_controller.is_busy

    @property
    def history_page(self) -> int:
        return self.history_tab.page

    @history_page.setter
    def history_page(self, value: int) -> None:
        self.history_tab.page = value

    def _build_tabs(self, root: QVBoxLayout) -> None:
        self.tabs = QTabWidget()
        self.tabs.setAccessibleName("Navegação principal do painel")
        root.addWidget(self.tabs, 1)

        self.next_tab = NextTab()
        self.next_tab.configure_account_requested.connect(
            lambda: self.show_tab("config")
        )
        self.next_tab.login_requested.connect(self.trigger_login)
        self.next_tab.sync_requested.connect(self.trigger_sync)
        self.next_tab.register_task_requested.connect(self.trigger_register_task)
        self.next_tab.open_video_folder_requested.connect(self._open_video_folder)
        self.next_tab.watch_video_requested.connect(self._open_local_video)
        self.next_tab.frame_video_requested.connect(self._open_framing_dialog)
        self.next_tab.discard_framed_copy_requested.connect(self._discard_framed_copy)
        self.next_tab.retry_preview_requested.connect(self._retry_preview)
        self.next_tab.retry_snapshot_requested.connect(self.refresh_snapshot)
        self.next_tab.open_diagnostics_requested.connect(
            lambda: self.show_tab("diagnostics")
        )
        self.next_tab.publish_requested.connect(self._open_publish_confirmation)
        self.next_tab.setup_toggled.connect(self._on_setup_toggled)

        self.queue_tab = QueueTab()
        self.queue_tab.sync_requested.connect(self.trigger_sync)
        self.queue_tab.open_video_folder_requested.connect(self._open_video_folder)
        self.queue_tab.retry_snapshot_requested.connect(self.refresh_snapshot)

        self.history_tab = HistoryTab(
            initial_date=self.backend.clock.local_now().date()
        )
        self.history_tab.filters_changed.connect(self.refresh_history)
        self.history_tab.resolve_requested.connect(self._open_resolve_dialog)
        self.history_tab.goto_next_requested.connect(lambda: self.show_tab("next"))
        self.history_tab.retry_snapshot_requested.connect(self.refresh_snapshot)

        service = self.backend.health_service
        self.config_tab = ConfigTab(
            service,
            task_time_fn=None if self.backend.is_demo else update_task_time,
            controller=self.ui_controller,
        )
        self.diag_tab = DiagnosticsTab(service, controller=self.ui_controller)
        self.diag_tab.request_sync.connect(self.trigger_sync)
        self.diag_tab.goto_config.connect(lambda: self.show_tab("config"))
        self.diag_tab.task_registered.connect(self.refresh_snapshot)
        self.diag_tab.login_succeeded.connect(self.refresh_snapshot)
        self.diag_tab.finished.connect(self._on_diagnostics_finished)
        self.config_tab.saved.connect(self._on_config_saved)
        self.config_tab.dirty_changed.connect(self._on_config_dirty_changed)
        self.config_tab.open_video_folder_requested.connect(self._open_video_folder)

        for widget, label in (
            (self.next_tab, "Próximo"),
            (self.queue_tab, "Fila"),
            (self.history_tab, "Histórico"),
            (self.config_tab, "Configuração"),
            (self.diag_tab, "Diagnóstico"),
        ):
            self.tabs.addTab(widget, label)

        self._tab_map: dict[str, QWidget] = {
            "next": self.next_tab,
            "queue": self.queue_tab,
            "history": self.history_tab,
            "config": self.config_tab,
            "diagnostics": self.diag_tab,
            "diag": self.diag_tab,
        }
        self.tabs.currentChanged.connect(self._on_tab_changed)

    def _on_config_saved(self) -> None:
        invalidate_windows_task_cache()
        if not self._busy:
            self.diag_tab.run_offline()
        self.refresh_snapshot()

    def _on_config_dirty_changed(self, dirty: bool) -> None:
        idx = self.tabs.indexOf(self.config_tab)
        self.tabs.setTabText(idx, "Configuração •" if dirty else "Configuração")

    def _on_diagnostics_finished(self, level: str) -> None:
        idx = self.tabs.indexOf(self.diag_tab)
        self.tabs.setTabText(
            idx, "Diagnóstico" + {"fail": " ⚠", "warn": " •"}.get(level, "")
        )

    def _on_setup_toggled(self) -> None:
        if (
            not self._busy
            and self._has_loaded_snapshot()
            and self.next_tab.onboarding.strip_collapsed
        ):
            self.header.lbl_subtitle.setText(self.snapshot.get("headline") or "")
        if self._has_loaded_snapshot():
            self._update_banner(self.snapshot)
            self._update_footer(self.snapshot)

    def _setup_shortcuts(self) -> None:
        self._shortcuts: dict[str, QShortcut] = {}

        def _add(
            key: str, slot: Callable[[], None], parent: QWidget | None = None
        ) -> None:
            sc = QShortcut(QKeySequence(key), parent or self)
            sc.setContext(Qt.ShortcutContext.WindowShortcut)
            sc.activated.connect(slot)
            self._shortcuts[key] = sc

        def _sync_if_enabled() -> None:
            if self.header.btn_sync.isEnabled():
                self.trigger_sync()

        def _save_config_if_active() -> None:
            if (
                self.tabs.currentWidget() is self.config_tab
                and self.config_tab.btn_save.isEnabled()
            ):
                self.config_tab.save()

        _add("F5", _sync_if_enabled)
        _add("Ctrl+R", _sync_if_enabled)
        for key, tab_name in (
            ("Ctrl+1", "next"),
            ("Ctrl+2", "queue"),
            ("Ctrl+3", "history"),
            ("Ctrl+4", "config"),
            ("Ctrl+5", "diagnostics"),
        ):

            def _open_tab(name: str = tab_name) -> None:
                if self.tabs.isEnabled():
                    self.show_tab(name)

            _add(key, _open_tab)
        _add("Ctrl+S", _save_config_if_active, parent=self.config_tab)

    def show_tab(self, name: str) -> None:
        self.show_and_focus()
        self.tabs.setCurrentWidget(self._tab_map.get(name, self.next_tab))

    def show_and_focus(self) -> None:
        was_visible = self.isVisible()
        self.showNormal()
        self.raise_()
        self.activateWindow()
        if was_visible and (
            self._was_hidden_in_tray or self._needs_full_refresh_on_show
        ):
            self._was_hidden_in_tray = self._needs_full_refresh_on_show = False
            self.refresh_snapshot()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._was_hidden_in_tray or self._needs_full_refresh_on_show:
            self._was_hidden_in_tray = self._needs_full_refresh_on_show = False
            self.refresh_snapshot()

    def shutdown_workers(self, *, wait_for_completion: bool = False) -> None:
        self._shutting_down = True
        self._snapshot_pending = self._history_pending = False
        self._snapshot_pending_light = self._snapshot_pending_periodic = None
        self.poll_timer.stop()
        self.updates.stop()
        self._startup_diag_timer.stop()
        self.banners.stop_timers()
        self.history_tab.stop_timers()
        self._two_factor_bridge.cancel_pending()
        self.config_tab.wait()
        self.diag_tab.wait()
        self._worker_pool.wait_all(None if wait_for_completion else 2000)

    def request_quit(self, app: QApplication) -> bool:
        """Encerra o aplicativo após confirmar alterações não salvas na aba Configuração."""
        self.allow_quit = True
        if self.config_tab.has_unsaved_changes() and not self.isVisible():
            self.show_tab("config")
        if not self.close():
            self.allow_quit = False
            return False
        if self._tray is not None:
            self._tray.hide()
        self.shutdown_workers(wait_for_completion=True)
        app.quit()
        return True

    def closeEvent(self, event) -> None:
        if (
            not self.allow_quit
            and self.tray_available
            and self._tray is not None
            and self._tray.isVisible()
        ):
            event.ignore()
            self._was_hidden_in_tray = True
            self.hide()
            return
        if not self._confirm_close_with_unsaved_config():
            self.allow_quit = False
            event.ignore()
            return
        self.shutdown_workers()
        event.accept()

    def _apply_snapshot(
        self,
        snap: dict,
        thumb_file: object,
        notif: object,
        *,
        request_id: int | None = None,
        light_poll: bool = False,
    ) -> None:
        if request_id is not None and (
            request_id < self._snapshot_seq or request_id < self._applied_snapshot_seq
        ):
            return
        if request_id is not None:
            self._applied_snapshot_seq = request_id
        pause = snap.get("pause") or {}
        if light_poll:
            self._needs_full_refresh_on_show = True
            self._sync_tray_pause_menu(pause)
            self._update_tray_appearance(
                snap.get("tray_state", "ready"),
                f"Stories Pessoal — {snap.get('tray_label', 'Pronto')}",
            )
            self._emit_tray_notification(notif)
            return
        if snap.get("unchanged"):
            if self._snapshot_state == "failed" and self.snapshot:
                self._restore_shell_from_snapshot(include_ui=not self._busy)
            self._sync_tray_pause_menu(pause)
            if not self._busy:
                self._update_tray_appearance(
                    snap.get("tray_state", "ready"),
                    f"Stories Pessoal — {snap.get('tray_label', 'Pronto')}",
                )
            self._emit_tray_notification(notif)
            return

        history_included = snap.get("history") is not None
        if not history_included:
            if self.snapshot and self.snapshot.get("history") is not None:
                snap["history"] = self.snapshot["history"]
            self._history_dirty = True
        else:
            self._history_dirty = False
        self._snapshot_state, self._snapshot_error = "ready", ""
        self.snapshot = snap
        self.current_thumb, self._current_thumb_key, load_err = (
            self.next_tab.load_cached_pixmap_with_error(thumb_file)
        )
        self._current_thumb_error = (
            load_err or snap.get("thumb_error") if self.current_thumb is None else None
        )
        cand = snap.get("next_candidate")
        if self.active_framed_copy is not None and (
            not cand or cand["sha256"] != self.active_framed_copy.original_sha256
        ):
            self.active_framed_copy = self.framed_thumb = self._framed_thumb_key = (
                self._framed_thumb_error
            ) = None

        if not self._busy:
            self.header.lbl_subtitle.setText(snap.get("headline") or "")
            self.header.update_status_badge(snap)
            self.header.btn_pause.setEnabled(True)
            self.footer.chk_startup.setEnabled(True)
        self._update_next_tab(snap)
        self._update_banner(snap)
        if self._is_queue_tab_active() or not self._queue_initialized:
            self._queue_initialized, self._queue_dirty = True, False
            self._update_queue_tab(snap)
        else:
            self._queue_dirty = True
        if history_included:
            self._update_history_tab(snap)
        self._update_footer(snap)

        self.header.btn_pause.setText(
            "Retomar agendamento" if pause.get("active") else "Pausar até…"
        )
        self._sync_tray_pause_menu(pause)
        if not self._busy:
            self._update_tray_appearance(
                snap.get("tray_state", "ready"),
                f"Stories Pessoal — {snap.get('tray_label', 'Pronto')}",
            )
        self._emit_tray_notification(notif)

    def _update_queue_tab(self, snap: dict) -> None:
        self.queue_tab.update_view(snap, busy=self._busy)

    def _update_history_tab(self, snap: dict) -> None:
        self.history_tab.update_view(snap, busy=self._busy)

    def _update_footer(self, snap: dict) -> None:
        schedule_in_strip = (
            not self.backend.is_demo
        ) and self.next_tab.onboarding.step_visible("schedule")
        self.footer.update_from_snapshot(snap, schedule_in_strip=schedule_in_strip)

    def _update_banner(self, snap: dict) -> None:
        suppress_session = False
        if not self.backend.is_demo and snap.get("session_warning"):
            ob = self.next_tab.onboarding
            steps = ob.steps or ob.compute_steps(snap)
            account_done = any(s["id"] == "account" and s["done"] for s in steps)
            suppress_session = (not account_done) or ob.step_visible("session")
        self.banners.update_from_snapshot(
            snap,
            tray_available=self.tray_available,
            on_resolve=self._open_blocking_resolution,
            on_login=self.trigger_login,
            suppress_session_banner=suppress_session,
        )

    def _update_next_tab(self, snap: dict) -> None:
        subtitle = self.next_tab.update_view(
            snap,
            backend=self.backend,
            current_thumb=self.current_thumb,
            framed_thumb=self.framed_thumb,
            active_framed_copy=self.active_framed_copy,
            busy=self._busy,
            framing_busy=self._framing_busy,
            current_thumb_key=self._current_thumb_key,
            framed_thumb_key=self._framed_thumb_key,
            current_thumb_error=self._current_thumb_error,
            framed_thumb_error=self._framed_thumb_error,
        )
        if subtitle is not None:
            self.header.lbl_subtitle.setText(subtitle)

    def _set_busy(
        self,
        busy: bool,
        status_text: str | None = None,
        *,
        op_id: str = "main",
        publishing: bool = False,
        syncing: bool = False,
    ) -> bool:
        if busy:
            pill = "Em envio" if publishing else ("Sincronizando" if syncing else None)
            return self.ui_controller.begin_operation(
                op_id,
                status_text or "Processando em segundo plano…",
                pill_label=pill,
                tray_state="publishing" if publishing else None,
                tray_label="Em envio" if publishing else None,
                show_main_progress=True,
                update_subtitle=True,
            )
        self.ui_controller.end_operation()
        return True

    def _restore_shell_from_snapshot(
        self, *, include_ui: bool = True, include_tabs: bool = False
    ) -> None:
        self._snapshot_state, self._snapshot_error = "ready", ""
        if not include_ui:
            return
        snap = self.snapshot
        self.header.lbl_subtitle.setText(snap.get("headline") or "")
        self.header.update_status_badge(snap)
        self._update_banner(snap)
        if include_tabs:
            self._update_next_tab(snap)
            self._update_footer(snap)
            self._update_tray_appearance(
                snap.get("tray_state", "ready"),
                f"Stories Pessoal — {snap.get('tray_label', 'Pronto')}",
            )

    def _on_busy_changed(self, busy: bool) -> None:
        for w in (
            self.header.btn_sync,
            self.banners.btn_banner_action,
            self.footer.btn_register_task,
        ):
            w.setEnabled(not busy)
        ready = self._has_loaded_snapshot() and not busy
        self.header.btn_pause.setEnabled(ready)
        self.footer.chk_startup.setEnabled(ready)
        self.banners.action_error_banner.set_actions_enabled(not busy)
        self._sync_tray_actions_enabled(busy)
        self.next_tab.set_busy(busy)
        self.queue_tab.set_busy(busy)
        self.history_tab.set_busy(busy)
        if busy:
            ctrl = self.ui_controller
            if ctrl.show_main_progress:
                self.banners.progress_bar.start(
                    ctrl.status_text or "Processando em segundo plano…",
                    cancellable=False,
                )
            if ctrl.status_text and ctrl.update_subtitle:
                self.header.lbl_subtitle.setText(ctrl.status_text)
            if ctrl.pill_label:
                update_badge(
                    self.header.lbl_status_pill,
                    ctrl.pill_label,
                    PALETTE["scheduled"],
                    PALETTE["scheduled_bg"],
                )
            if ctrl.tray_state:
                self._update_tray_appearance(
                    ctrl.tray_state,
                    f"Stories Pessoal — {ctrl.tray_label or 'Processando'}",
                )
            return
        self.banners.progress_bar.stop()
        if self._has_loaded_snapshot():
            self._restore_shell_from_snapshot(include_tabs=True)
        else:
            self._sync_unloaded_shell_state()


def run_gui(*, minimized: bool = False, demo: bool = False) -> int:
    if not demo:
        install_crash_log(_resolve_config().root / "logs")
    inst = QApplication.instance()
    app = inst if isinstance(inst, QApplication) else QApplication(sys.argv)
    app.setApplicationName("Stories Pessoal")
    app.setStyleSheet(APP_QSS)
    demo_tmp = tempfile.TemporaryDirectory(prefix="stories_demo_") if demo else None
    backend = create_demo_backend(Path(demo_tmp.name)) if demo_tmp else AppBackend()
    guard = SingleInstanceGuard("demo" if demo else current_profile_name())
    if not guard.try_acquire():
        return 0
    tray_available = QSystemTrayIcon.isSystemTrayAvailable()
    win = MainWindow(backend, tray_available=tray_available)
    guard.activate_requested.connect(win.show_and_focus)
    if tray_available:
        setup_tray(win, app)
    app.setQuitOnLastWindowClosed(not tray_available)
    if not minimized or not tray_available:
        win.show()
    if not demo:
        win.updates.start()
    try:
        return app.exec()
    finally:
        try:
            try:
                win.shutdown_workers(wait_for_completion=True)
            finally:
                if demo_tmp is not None:
                    demo_tmp.cleanup()
        finally:
            guard.close()


if __name__ == "__main__":
    sys.exit(run_gui())
