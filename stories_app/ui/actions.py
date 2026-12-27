"""Composição de mixins de ações assíncronas e execução compartilhada do MainWindow."""

from __future__ import annotations

import functools
import sys
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from PySide6.QtWidgets import QWidget

from stories_app.framing import cleanup_abandoned_copies
from stories_app.sanitizer import classify_error, sanitize_text
from stories_app.ui.desktop_actions import WindowDesktopActionsMixin
from stories_app.ui.dialogs import PauseDialog
from stories_app.ui.framing_actions import WindowFramingActionsMixin
from stories_app.ui.workers import CallableWorker
from stories_app.ui.workflow_actions import WindowWorkflowActionsMixin

if TYPE_CHECKING:
    from stories_app.ui.shell_widgets import ShellBanners
    from stories_app.ui.workers import WorkerPool

__all__ = [
    "PauseDialog",
    "WindowActionsMixin",
    "cleanup_abandoned_copies",
]

_APP_SYMBOLS = frozenset({"FramingDialog", "QMessageBox"})
_ACTIONS_SYMBOLS = frozenset({"PauseDialog", "cleanup_abandoned_copies"})


def _resolve_symbol(name: str, fallback: Any) -> Any:
    """Resolve símbolos monkeypatcháveis em stories_app.ui.app e stories_app.ui.actions."""
    if name in _APP_SYMBOLS:
        mod = sys.modules.get("stories_app.ui.app")
        return getattr(mod, name, fallback) if mod is not None else fallback
    if name in _ACTIONS_SYMBOLS:
        mod = sys.modules.get("stories_app.ui.actions")
        return getattr(mod, name, fallback) if mod is not None else fallback
    return fallback


_app_symbol = _resolve_symbol


class WindowActionsMixin(
    WindowDesktopActionsMixin,
    WindowFramingActionsMixin,
    WindowWorkflowActionsMixin,
):
    """Mixin composto com execução compartilhada de ações e fluxos de usuário do MainWindow."""

    if TYPE_CHECKING:
        _worker_pool: WorkerPool
        banners: ShellBanners
        _last_action_op_id: str
        _last_action_retry: Callable[[], object] | None

        def show_tab(self, name: str) -> None: ...
        def refresh_snapshot(self) -> int: ...
        def _set_busy(
            self,
            busy: bool,
            status_text: str | None = None,
            *,
            op_id: str = "main",
            publishing: bool = False,
            syncing: bool = False,
        ) -> bool: ...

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
    ) -> bool:
        if not self._set_busy(
            True, status_text, op_id=op_id, publishing=publishing, syncing=syncing
        ):
            return False
        self._last_action_op_id = op_id
        self._last_action_retry = on_retry
        self.banners.clear_action_error()
        worker = CallableWorker(fn)
        worker.completed.connect(on_done)
        worker.failed.connect(self._on_action_failed)
        self._worker_pool.start(worker)
        return True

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
    ) -> None:
        safe_raw = sanitize_text(raw_message)
        code, friendly = (
            classify_error(raw_message)
            if (classify and raw_message)
            else ("error", safe_raw)
        )
        display_msg = (
            f"{prefix}{friendly}"
            if (prefix and friendly)
            else (friendly or default_message)
        )
        if code in ("session_expired", "two_factor_required"):
            action_text = "Entrar no Instagram"
            on_action = self.trigger_login
            if secondary_text is None:
                secondary_text = "Abrir Diagnóstico"
                on_secondary = functools.partial(self.show_tab, "diagnostics")
        elif code in ("rclone_missing", "media_tool_error") and on_action is None:
            action_text = "Abrir Diagnóstico"
            on_action = functools.partial(self.show_tab, "diagnostics")

        safe_tech = sanitize_text(technical_details) if technical_details else ""
        if not safe_tech and safe_raw and safe_raw != display_msg:
            safe_tech = safe_raw
        self.banners.show_action_error(
            display_msg,
            action_text=action_text,
            on_action=on_action,
            secondary_text=secondary_text,
            on_secondary=on_secondary,
            technical_details=safe_tech or None,
        )

    def _parent_widget(self) -> QWidget | None:
        return self if isinstance(self, QWidget) else None

    def _on_action_failed(self, msg: str) -> None:
        self._set_busy(False)
        retry_cb = getattr(self, "_last_action_retry", None)
        self._show_action_error(
            msg,
            default_message="Não foi possível concluir a ação solicitada.",
            action_text="Tentar novamente"
            if retry_cb is not None
            else "Abrir Diagnóstico",
            on_action=retry_cb
            if retry_cb is not None
            else (lambda: self.show_tab("diagnostics")),
            secondary_text="Abrir Diagnóstico" if retry_cb is not None else None,
            on_secondary=(lambda: self.show_tab("diagnostics"))
            if retry_cb is not None
            else None,
            technical_details=msg,
        )
        self.refresh_snapshot()
