"""Helpers compartilhados para workers QThread na interface."""
from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QThread, Signal

_ACTIVE_WORKERS: set[QThread] = set()


class CallableWorker(QThread):
    """Executa um callable sem argumentos em segundo plano e sinaliza resultado ou erro."""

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
