"""Orquestração assíncrona de atualização de snapshot e histórico do MainWindow."""

from __future__ import annotations

from typing import TYPE_CHECKING

from stories_app.ui.workers import HistoryWorker, SnapshotWorker

if TYPE_CHECKING:
    from PySide6.QtWidgets import QTabWidget

    from stories_app.ui.backend import AppBackend
    from stories_app.ui.history_tab import HistoryTab
    from stories_app.ui.next_tab import NextTab
    from stories_app.ui.queue_tab import QueueTab
    from stories_app.ui.shell_widgets import FooterBar, HeaderBar, ShellBanners
    from stories_app.ui.workers import WorkerPool


class WindowRefreshMixin:
    """Mixin com polling periódico, coalescing de snapshots e paginação escopada do histórico."""

    if TYPE_CHECKING:
        backend: AppBackend
        snapshot: dict
        header: HeaderBar
        footer: FooterBar
        banners: ShellBanners
        tabs: QTabWidget
        next_tab: NextTab
        queue_tab: QueueTab
        history_tab: HistoryTab
        _worker_pool: WorkerPool
        _shutting_down: bool
        _snapshot_state: str
        _snapshot_error: str
        _snapshot_seq: int
        _applied_snapshot_seq: int
        _snapshot_worker: SnapshotWorker | None
        _snapshot_pending: bool
        _snapshot_pending_light: bool | None
        _snapshot_pending_periodic: bool | None
        _history_seq: int
        _applied_history_seq: int
        _history_worker: HistoryWorker | None
        _history_pending: bool
        _history_dirty: bool
        _queue_dirty: bool
        _queue_initialized: bool

        @property
        def _busy(self) -> bool: ...

        def isVisible(self) -> bool: ...
        def _update_tray_appearance(self, state: str, tooltip: str) -> None: ...
        def _update_queue_tab(self, snap: dict) -> None: ...
        def _update_history_tab(self, snap: dict) -> None: ...
        def _apply_snapshot(
            self,
            snap: dict,
            thumb_file: object,
            notif: object,
            *,
            request_id: int | None = None,
            light_poll: bool = False,
        ) -> None: ...

    def _init_refresh_state(self) -> None:
        self._snapshot_state = "loading"
        self._snapshot_error = ""
        self._snapshot_seq = self._applied_snapshot_seq = 0
        self._snapshot_worker = None
        self._snapshot_pending = False
        self._snapshot_pending_light = None
        self._snapshot_pending_periodic = None
        self._history_seq = self._applied_history_seq = 0
        self._history_worker = None
        self._history_pending = False
        self._history_dirty = False
        self._queue_dirty = False
        self._queue_initialized = False

    def _has_loaded_snapshot(self) -> bool:
        return bool(self.snapshot)

    def _is_history_tab_active(self) -> bool:
        return self.tabs.currentWidget() is self.history_tab

    def _is_queue_tab_active(self) -> bool:
        return self.tabs.currentWidget() is self.queue_tab

    def _on_tab_changed(self, _index: int = 0) -> None:
        if (
            self._queue_dirty
            and self._is_queue_tab_active()
            and self._has_loaded_snapshot()
        ):
            self._queue_dirty = False
            self._queue_initialized = True
            self._update_queue_tab(self.snapshot)
        if (
            self._history_dirty
            and self._is_history_tab_active()
            and self._has_loaded_snapshot()
        ):
            self._history_dirty = False
            self.refresh_history()

    def _on_poll_timer(self) -> None:
        self.refresh_snapshot(light_poll=not self.isVisible(), periodic=True)

    def refresh_snapshot(
        self, *, light_poll: bool = False, periodic: bool = False
    ) -> int:
        self._snapshot_seq += 1
        req_id = self._snapshot_seq
        if self._snapshot_worker is not None and self._snapshot_worker.isRunning():
            self._snapshot_pending = True
            self._snapshot_pending_light = (
                light_poll
                if self._snapshot_pending_light is None
                else (self._snapshot_pending_light and light_poll)
            )
            self._snapshot_pending_periodic = (
                periodic
                if self._snapshot_pending_periodic is None
                else (self._snapshot_pending_periodic and periodic)
            )
            return req_id
        self._start_snapshot_worker(req_id, light_poll=light_poll, periodic=periodic)
        return req_id

    def _start_snapshot_worker(
        self,
        req_id: int,
        *,
        light_poll: bool = False,
        periodic: bool = False,
    ) -> None:
        self._snapshot_pending = False
        self._snapshot_pending_light = None
        self._snapshot_pending_periodic = None
        if not self._has_loaded_snapshot() and not light_poll:
            self._set_unloaded_loading_state()
        include_history = (not periodic) or self._is_history_tab_active()
        worker = SnapshotWorker(
            self.backend,
            self.history_tab.page,
            self.history_tab.status_filter(),
            self.history_tab.date_filter(),
            request_id=req_id,
            light_poll=light_poll,
            periodic=periodic,
            include_history=include_history,
        )
        worker.loaded.connect(
            lambda rid, snap, thumb, notif, lp: self._apply_snapshot(
                snap,
                thumb,
                notif,
                request_id=rid,
                light_poll=lp,
            )
        )
        worker.failed.connect(self._on_snapshot_failed)
        worker.finished.connect(self._on_snapshot_worker_finished)
        self._snapshot_worker = worker
        self._worker_pool.start(worker)

    def _on_snapshot_worker_finished(self) -> None:
        if self._snapshot_worker is not None and not self._snapshot_worker.isRunning():
            self._snapshot_worker = None
        if (
            self._snapshot_pending
            and not self._shutting_down
            and self._snapshot_worker is None
        ):
            self._start_snapshot_worker(
                self._snapshot_seq,
                light_poll=bool(self._snapshot_pending_light),
                periodic=bool(self._snapshot_pending_periodic),
            )

    def _set_unloaded_loading_state(self) -> None:
        self._snapshot_state = "loading"
        self._snapshot_error = ""
        if not self._busy:
            self.header.set_loading_state()
            self.footer.set_loading()
            self._update_tray_appearance("offline", "Stories Pessoal — Carregando")
        self.next_tab.set_loading_state()
        self.queue_tab.set_loading_state()
        self.history_tab.set_initial_loading_state()

    def _sync_unloaded_shell_state(self) -> None:
        if self._snapshot_state == "failed":
            self.header.set_error_state(self._snapshot_error)
            self.footer.set_error()
            self._update_tray_appearance(
                "needs_attention", "Stories Pessoal — Erro ao atualizar"
            )
        else:
            self.header.set_loading_state()
            self.footer.set_loading()
            self._update_tray_appearance("offline", "Stories Pessoal — Carregando")

    def _on_snapshot_failed(self, request_id: int, msg: str) -> None:
        if request_id < self._snapshot_seq:
            return
        self._snapshot_state = "failed"
        self._snapshot_error = msg
        self.backend.invalidate_snapshot_cache()
        if not self._has_loaded_snapshot():
            if not self._busy:
                self.header.set_error_state(msg)
                self.footer.set_error()
                self._update_tray_appearance(
                    "needs_attention", "Stories Pessoal — Erro ao atualizar"
                )
            self.next_tab.set_error_state(msg)
            self.queue_tab.set_error_state(msg)
            self.history_tab.set_initial_error_state(msg)
        elif not self._busy:
            self.header.set_error_state(msg)
            self._update_tray_appearance(
                "needs_attention", "Stories Pessoal — Erro ao atualizar"
            )
        self.banners.banner.show_message(
            f"Não foi possível atualizar o painel: {msg}",
            tone="attention",
            action_text="Tentar novamente",
            on_action=self.refresh_snapshot,
        )

    def refresh_history(self) -> int:
        if not self._has_loaded_snapshot():
            return self._history_seq
        self._history_seq += 1
        req_id = self._history_seq
        self.history_tab.clear_error()
        self.history_tab.set_loading(True)
        if self._history_worker is not None and self._history_worker.isRunning():
            self._history_pending = True
            return req_id
        self._start_history_worker(req_id)
        return req_id

    def _start_history_worker(self, req_id: int) -> None:
        self._history_pending = False
        self.history_tab.set_loading(True)
        worker = HistoryWorker(
            self.backend,
            self.history_tab.page,
            self.history_tab.status_filter(),
            self.history_tab.date_filter(),
            request_id=req_id,
        )
        worker.loaded.connect(self._on_history_loaded)
        worker.failed.connect(self._on_history_failed)
        worker.finished.connect(self._on_history_worker_finished)
        self._history_worker = worker
        self._worker_pool.start(worker)

    def _on_history_loaded(self, request_id: int, hist: dict) -> None:
        if request_id < self._history_seq or request_id < self._applied_history_seq:
            return
        if not self._has_loaded_snapshot():
            return
        self._applied_history_seq = request_id
        self._history_dirty = False
        self.history_tab.clear_error()
        self.snapshot["history"] = hist
        self._update_history_tab({"history": hist})

    def _on_history_worker_finished(self) -> None:
        if self._history_worker is not None and not self._history_worker.isRunning():
            self._history_worker = None
        if (
            self._history_pending
            and not self._shutting_down
            and self._history_worker is None
        ):
            self._start_history_worker(self._history_seq)
        elif self._history_worker is None and not self._history_pending:
            self.history_tab.set_loading(False)

    def _on_history_failed(self, request_id: int, msg: str) -> None:
        if request_id < self._history_seq:
            return
        self.history_tab.show_error(
            f"Não foi possível atualizar o histórico: {msg}",
            on_retry=self.refresh_history,
        )
