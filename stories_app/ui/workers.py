"""Workers Qt (QThread) e pool de ciclo de vida na thread principal."""
from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, QThread, Signal

if TYPE_CHECKING:
    from stories_app.ui.backend import AppBackend

_ACTIVE_WORKERS: set[QThread] = set()


class CallableWorker(QThread):
    """Executa um callable sem argumentos fora da thread principal da UI."""

    completed = Signal(object)
    failed = Signal(str)

    def __init__(self, fn: Callable[[], object]) -> None:
        super().__init__()
        self._fn = fn

    def run(self) -> None:
        try:
            self.completed.emit(self._fn())
        except Exception as exc:  # noqa: BLE001  # UI boundary: surface worker error without crashing thread
            self.failed.emit(str(exc))


def prune_finished_workers(pool: set[QThread] | None = None) -> int:
    """Remove referências de QThreads já finalizadas na thread principal.

    Retorna a quantidade de threads removidas.
    """
    target = _ACTIVE_WORKERS if pool is None else pool
    finished = {t for t in target if not t.isRunning()}
    target.difference_update(finished)
    return len(finished)


def track_worker(worker: QThread, *, pool: set[QThread] | None = None) -> QThread:
    """Poda threads já finalizadas e retém a referência do worker ativo na thread principal."""
    target = _ACTIVE_WORKERS if pool is None else pool
    prune_finished_workers(target)
    target.add(worker)
    return worker


class SnapshotWorker(QThread):
    """Carrega o snapshot do painel fora da thread principal."""

    loaded = Signal(int, dict, object, object, bool)
    failed = Signal(int, str)

    def __init__(
        self,
        backend: AppBackend,
        page: int,
        status_filter: str,
        date_filter: str,
        request_id: int = 0,
        *,
        light_poll: bool = False,
    ) -> None:
        super().__init__()
        self.backend = backend
        self.page = page
        self.status_filter = status_filter
        self.date_filter = date_filter
        self.request_id = request_id
        self.light_poll = light_poll

    def run(self) -> None:
        try:
            if self.light_poll:
                snap, thumb_file, notif = self.backend.load_snapshot(
                    page=self.page,
                    page_size=10,
                    status_filter=self.status_filter,
                    date_filter=self.date_filter or None,
                    light_poll=True,
                )
            else:
                snap, thumb_file, notif = self.backend.load_snapshot(
                    page=self.page,
                    page_size=10,
                    status_filter=self.status_filter,
                    date_filter=self.date_filter or None,
                )
            self.loaded.emit(self.request_id, snap, thumb_file, notif, self.light_poll)
        except Exception as exc:  # noqa: BLE001  # UI boundary: surface snapshot load error without crashing thread
            self.failed.emit(self.request_id, str(exc))


class HistoryWorker(QThread):
    """Carrega apenas a página filtrada do histórico fora da thread principal."""

    loaded = Signal(int, dict)
    failed = Signal(int, str)

    def __init__(
        self,
        backend: AppBackend,
        page: int,
        status_filter: str,
        date_filter: str,
        request_id: int = 0,
    ) -> None:
        super().__init__()
        self.backend = backend
        self.page = page
        self.status_filter = status_filter
        self.date_filter = date_filter
        self.request_id = request_id

    def run(self) -> None:
        try:
            hist = self.backend.load_history_page(
                page=self.page,
                page_size=10,
                status_filter=self.status_filter,
                date_filter=self.date_filter or None,
            )
            self.loaded.emit(self.request_id, hist)
        except Exception as exc:  # noqa: BLE001  # UI boundary: surface history load error without crashing thread
            self.failed.emit(self.request_id, str(exc))


class WorkerPool(QObject):
    """Rastreia e recolhe instâncias de QThread finalizadas na thread principal."""

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.workers: list[QThread] = []

    def start(self, worker: QThread) -> None:
        # Método do QObject => roda na thread principal. Soltar a última referência de dentro da
        # própria thread (como fazia um lambda) destrói o QThread ainda rodando e o Qt aborta o app.
        self.workers.append(worker)
        worker.finished.connect(self.reap)
        worker.start()

    def reap(self) -> None:
        for w in list(self.workers):
            if w.isFinished():
                w.wait()
                self.workers.remove(w)

    def wait_all(self, timeout_ms: int | None = None) -> None:
        for w in list(self.workers):
            if timeout_ms is None:
                w.wait()
            else:
                w.wait(timeout_ms)
        self.reap()
