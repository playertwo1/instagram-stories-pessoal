"""Fluxos principais de backend acionados a partir do MainWindow."""

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QMessageBox, QWidget

from stories_app import health
from stories_app.engine.runtime import _resolve_config
from stories_app.sanitizer import sanitize_text
from stories_app.ui.controller import UIStateController, confirm_instagram_login
from stories_app.ui.dialogs import (
    ConfirmPublishDialog,
    PauseDialog,
    ResolveAttemptDialog,
)

if TYPE_CHECKING:
    from stories_app.framing import FramedCopyResult
    from stories_app.ui.backend import AppBackend
    from stories_app.ui.diagnostics_tab import DiagnosticsTab
    from stories_app.ui.shell_widgets import ShellBanners


class WindowWorkflowActionsMixin:
    """Mixin com fluxos de publicação, sincronização, pausa, login, agendamento e resolução."""

    if TYPE_CHECKING:
        backend: AppBackend
        snapshot: dict
        current_thumb: QPixmap | None
        framed_thumb: QPixmap | None
        _framed_thumb_key: tuple[str, int, int] | None
        _framed_thumb_error: str | None
        active_framed_copy: FramedCopyResult | None
        ui_controller: UIStateController
        diag_tab: DiagnosticsTab
        banners: ShellBanners

        @property
        def _busy(self) -> bool: ...
        def show_tab(self, name: str) -> None: ...
        def refresh_snapshot(self) -> int: ...
        def _parent_widget(self) -> QWidget | None: ...
        def _set_busy(
            self,
            busy: bool,
            status_text: str | None = None,
            *,
            op_id: str = "",
            publishing: bool = False,
            syncing: bool = False,
        ) -> bool: ...
        def _run_action(
            self,
            fn: Callable[[], object],
            on_done: Callable[[Any], None],
            status_text: str,
            *,
            op_id: str = "",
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

    def _open_publish_confirmation(self) -> None:
        if self._busy:
            return
        cand = self.snapshot.get("next_candidate")
        if not cand:
            self.banners.show_feedback(
                "Nenhum vídeo carregado para publicar.", tone="attention"
            )
            return
        from stories_app.ui.actions import _resolve_symbol

        framed_at_open = self.active_framed_copy
        pause_state = self.snapshot.get("pause") or {}
        confirm_thumb = (
            self.framed_thumb
            if (
                framed_at_open is not None
                and self.framed_thumb
                and not self.framed_thumb.isNull()
            )
            else self.current_thumb
        )
        dlg = ConfirmPublishDialog(
            cand,
            confirm_thumb,
            framed_copy=framed_at_open,
            pause_state=pause_state,
            parent=self._parent_widget(),
        )
        if dlg.exec() != ConfirmPublishDialog.DialogCode.Accepted:
            return
        current_cand = self.snapshot.get("next_candidate")
        if (
            not current_cand
            or current_cand.get("identity") != cand.get("identity")
            or self.active_framed_copy != framed_at_open
        ):
            msgbox = _resolve_symbol("QMessageBox", QMessageBox)
            msgbox.warning(
                self._parent_widget(),
                "Atenção",
                "O vídeo ou enquadramento mudou após a prévia. Confira novamente antes de enviar.",
            )
            return

        identity = dict(cand["identity"])
        if framed_at_open is not None:
            identity["framed_copy_path"] = str(framed_at_open.copy_path)
            identity["framed_copy_sha256"] = framed_at_open.copy_sha256
            identity["framing_mode"] = framed_at_open.mode

        allow_pause = bool(pause_state.get("active"))
        self._run_action(
            lambda: self.backend.publish(identity, allow_during_pause=allow_pause),
            self._on_publish_done,
            "Enviando vídeo confirmado…",
            op_id="publish",
            publishing=True,
            on_retry=self._open_publish_confirmation,
        )

    def _on_publish_done(self, res: dict) -> None:
        self._set_busy(False)
        if res.get("ok"):
            self.active_framed_copy = None
            self.framed_thumb = None
            self._framed_thumb_key = None
            self._framed_thumb_error = None
            self.banners.clear_action_error()
            self.ui_controller.notify_feedback(res.get("message") or "Story publicado.")
        else:
            raw_msg = str(res.get("message") or "")
            self._show_action_error(
                raw_msg,
                default_message="Não foi possível concluir a publicação.",
                action_text="Tentar novamente",
                on_action=self._open_publish_confirmation,
                secondary_text="Abrir Diagnóstico",
                on_secondary=lambda: self.show_tab("diagnostics"),
                technical_details=raw_msg,
            )
        self.refresh_snapshot()

    def trigger_sync(self) -> None:
        self._run_action(
            self.backend.sync_now,
            self._on_sync_done,
            "Atualizando fila…",
            op_id="sync",
            syncing=True,
            on_retry=self.trigger_sync,
        )

    def _on_sync_done(self, res: dict) -> None:
        self._set_busy(False)
        if not res.get("ok"):
            raw_msg = str(res.get("message") or "")
            self._show_action_error(
                raw_msg,
                default_message="Falha ao atualizar fila.",
                action_text="Tentar novamente",
                on_action=self.trigger_sync,
                secondary_text="Abrir Diagnóstico",
                on_secondary=lambda: self.show_tab("diagnostics"),
                technical_details=raw_msg,
            )
        else:
            self.banners.clear_action_error()
            self.ui_controller.notify_feedback(
                res.get("message") or "Fila atualizada com sucesso."
            )
        self.refresh_snapshot()

    def trigger_pause_or_resume(self) -> None:
        if self._busy:
            return
        from stories_app.ui.actions import _resolve_symbol

        if (self.snapshot.get("pause") or {}).get("active"):
            self._run_action(
                self.backend.resume,
                self._on_resume_done,
                "Retomando agendamento…",
                op_id="resume",
            )
            return
        settings = self.backend.health_service.settings()
        cfg = _resolve_config()
        post_time = settings.get("POST_TIME") or cfg.post_time
        tz_name = settings.get("TIMEZONE") or cfg.timezone
        pause_dlg_cls = _resolve_symbol("PauseDialog", PauseDialog)
        dlg = pause_dlg_cls(
            self.backend.clock.local_now(),
            post_time,
            parent=self._parent_widget(),
            timezone_name=tz_name,
        )
        if dlg.exec() == pause_dlg_cls.DialogCode.Accepted:
            day_iso = dlg.selected_iso_day()
            self._run_action(
                lambda: self.backend.pause_until(day_iso),
                self._on_pause_done,
                "Salvando pausa do agendamento…",
                op_id="pause",
            )

    def _on_resume_done(self, _res: dict) -> None:
        self._set_busy(False)
        self.ui_controller.notify_feedback(
            "Agendamento retomado. Nenhum vídeo foi publicado agora."
        )
        self.refresh_snapshot()

    def _on_pause_done(self, res: dict) -> None:
        self._set_busy(False)
        until = res.get("pause_until_display") if isinstance(res, dict) else ""
        msg = f"Agendamento pausado até {until}." if until else "Agendamento pausado."
        self.ui_controller.notify_feedback(msg)
        self.refresh_snapshot()

    def trigger_login(self) -> None:
        if self._busy:
            return
        if not confirm_instagram_login(self._parent_widget()):
            return
        self._run_action(
            self.backend.health_service.login,
            self._on_login_done,
            "Entrando no Instagram…",
            op_id="login",
            on_retry=self.trigger_login,
        )

    def _on_login_done(self, result: object) -> None:
        self._set_busy(False)
        if isinstance(result, health.CheckResult) and result.status != health.OK:
            parts = [p for p in (result.detail, result.fix) if p]
            msg = " ".join(parts) or "Não foi possível entrar no Instagram."
            sec_text = (
                "Abrir Configuração" if result.tab == "config" else "Abrir Diagnóstico"
            )
            sec_tab = "config" if result.tab == "config" else "diagnostics"
            self.banners.show_action_error(
                sanitize_text(msg) or "Não foi possível entrar no Instagram.",
                action_text="Entrar no Instagram",
                on_action=self.trigger_login,
                secondary_text=sec_text,
                on_secondary=functools.partial(self.show_tab, sec_tab),
                technical_details=sanitize_text(result.technical_detail) or None,
            )
        else:
            self.banners.clear_action_error()
            ok_msg = (
                result.detail
                if isinstance(result, health.CheckResult) and result.detail
                else "Login no Instagram validado e sessão salva."
            )
            self.ui_controller.notify_feedback(ok_msg)
        self.diag_tab.run_offline()
        self.refresh_snapshot()

    def _open_blocking_resolution(self) -> None:
        block = self.snapshot.get("blocking_reason") or {}
        attempt_id = block.get("attempt_id")
        for item in (self.snapshot.get("history") or {}).get("items") or []:
            if item["id"] == attempt_id:
                self._open_resolve_dialog(item)
                return
        if attempt_id is not None:
            self._open_resolve_dialog(
                {
                    "id": attempt_id,
                    "filename": block.get("filename", ""),
                    "local_day": block.get("local_day", ""),
                    "started_hhmm": block.get("started_hhmm", ""),
                    "origin_label": block.get("origin_label", "Legado"),
                }
            )
            return
        self.show_tab("history")

    def _open_resolve_dialog(self, attempt: dict) -> None:
        if self._busy:
            return
        dlg = ResolveAttemptDialog(attempt, parent=self._parent_widget())
        if (
            dlg.exec() == ResolveAttemptDialog.DialogCode.Accepted
            and dlg.chosen_resolution
        ):
            attempt_id, resolution = attempt["id"], dlg.chosen_resolution
            self._run_action(
                lambda: self.backend.resolve(attempt_id, resolution),
                self._on_resolve_done,
                "Registrando verificação…",
                op_id="resolve",
                on_retry=self._open_blocking_resolution,
            )

    def _on_resolve_done(self, res: dict) -> None:
        self._set_busy(False)
        if isinstance(res, dict) and res.get("ok") is False:
            raw_msg = str(res.get("message") or "")
            self._show_action_error(
                raw_msg,
                default_message="Não foi possível registrar a verificação.",
                action_text="Tentar novamente",
                on_action=self._open_blocking_resolution,
                secondary_text="Abrir Diagnóstico",
                on_secondary=lambda: self.show_tab("diagnostics"),
                technical_details=raw_msg,
            )
        else:
            self.banners.clear_action_error()
            msg = res.get("message") if isinstance(res, dict) else ""
            self.ui_controller.notify_feedback(msg or "Verificação registrada.")
        self.refresh_snapshot()
