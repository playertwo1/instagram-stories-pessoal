"""Contratos de tipagem compartilhados (somente TYPE_CHECKING) para mixins de ações do MainWindow."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from PySide6.QtWidgets import QWidget

    from stories_app.framing import FramedCopyResult
    from stories_app.ui.backend import AppBackend
    from stories_app.ui.controller import UIStateController
    from stories_app.ui.shell_widgets import ShellBanners
    from stories_app.ui.workers import WorkerPool


class _ActionHostBase:
    """Superfície compartilhada de MainWindow/WindowRefreshMixin para mixins de ações."""

    if TYPE_CHECKING:
        backend: AppBackend
        snapshot: dict
        active_framed_copy: FramedCopyResult | None
        ui_controller: UIStateController
        banners: ShellBanners
        _worker_pool: WorkerPool

        @property
        def _busy(self) -> bool: ...

        def show_tab(self, name: str) -> None: ...
        def refresh_snapshot(
            self, *, light_poll: bool = False, periodic: bool = False
        ) -> int: ...
        def _set_busy(
            self,
            busy: bool,
            status_text: str | None = None,
            *,
            op_id: str = "main",
            publishing: bool = False,
            syncing: bool = False,
        ) -> bool: ...


class _ActionSubMixinHost(_ActionHostBase):
    """Superfície adicional fornecida por WindowActionsMixin aos sub-mixins de ação."""

    if TYPE_CHECKING:

        def _parent_widget(self) -> QWidget | None: ...
        def _run_action(
            self,
            fn: Callable[[], object],
            on_done: Callable[[Any], None],
            status_text: str,
            *,
            op_id: str = "main",
            publishing: bool = False,
            syncing: bool = False,
            on_retry: Callable[[], object] | None = None,
        ) -> bool: ...
        def _show_action_error(
            self,
            raw_message: str,
            *,
            default_message: str,
            action_text: str | None = None,
            on_action: Callable[[], object] | None = None,
            secondary_text: str | None = None,
            on_secondary: Callable[[], object] | None = None,
            classify: bool = True,
            prefix: str = "",
            technical_details: str | None = None,
        ) -> None: ...
