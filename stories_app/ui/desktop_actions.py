"""Ações locais de desktop e ciclo de vida da janela principal."""

from __future__ import annotations

import functools
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtWidgets import QMessageBox

if TYPE_CHECKING:
    from stories_app.ui._action_host import _ActionSubMixinHost
    from stories_app.ui.config_tab import ConfigTab
    from stories_app.ui.diagnostics_tab import DiagnosticsTab
    from stories_app.ui.shell_widgets import FooterBar
else:
    _ActionSubMixinHost = object


class WindowDesktopActionsMixin(_ActionSubMixinHost):
    """Mixin com ações locais de sistema (inicialização, agendamento, pasta, player e fechamento)."""

    if TYPE_CHECKING:
        config_tab: ConfigTab
        diag_tab: DiagnosticsTab
        footer: FooterBar

    def _on_startup_toggled(self, checked: bool) -> None:
        try:
            self.backend.startup_toggle_fn(checked)
            self.banners.clear_action_error()
        except Exception as exc:  # noqa: BLE001  # UI boundary: warn user on startup preference error
            self.footer.chk_startup.blockSignals(True)
            self.footer.chk_startup.setChecked(not checked)
            self.footer.chk_startup.blockSignals(False)
            self._show_action_error(
                str(exc),
                default_message="Não foi possível alterar a preferência de inicialização.",
                prefix="Não foi possível alterar a preferência: ",
                action_text="Tentar novamente",
                on_action=functools.partial(self._retry_startup_toggle, checked),
                secondary_text="Abrir Diagnóstico",
                on_secondary=functools.partial(self.show_tab, "diagnostics"),
                technical_details=str(exc),
            )

    def _retry_startup_toggle(self, checked: bool) -> None:
        self.footer.chk_startup.blockSignals(True)
        self.footer.chk_startup.setChecked(checked)
        self.footer.chk_startup.blockSignals(False)
        self._on_startup_toggled(checked)

    def trigger_register_task(self) -> None:
        self._run_action(
            self.backend.health_service.register_task,
            self._on_register_task_done,
            "Ativando agendamento diário no Windows…",
            op_id="register_task",
            on_retry=self.trigger_register_task,
        )

    def _on_register_task_done(self, result: object) -> None:
        self._set_busy(False)
        ok, message = (
            result
            if isinstance(result, tuple)
            else (False, "Falha ao ativar agendamento.")
        )
        if ok:
            self.banners.clear_action_error()
            self.ui_controller.notify_feedback(
                str(message) or "Agendamento diário ativado no Windows."
            )
        else:
            self._show_action_error(
                str(message),
                default_message="Não foi possível ativar o agendamento diário.",
                action_text="Tentar novamente",
                on_action=self.trigger_register_task,
                secondary_text="Abrir Diagnóstico",
                on_secondary=lambda: self.show_tab("diagnostics"),
                technical_details=str(message),
            )
        self.refresh_snapshot()
        self.diag_tab.run_offline(include_schedule=True)

    def _open_video_folder(self) -> None:
        try:
            self.backend.video_dir.mkdir(parents=True, exist_ok=True)
            self.backend.open_video_fn(self.backend.video_dir)
            self.banners.clear_action_error()
        except Exception as exc:  # noqa: BLE001  # UI boundary: warn user on video folder open failure
            self._show_action_error(
                str(exc),
                default_message="Não foi possível abrir a pasta de vídeos.",
                prefix="Não foi possível abrir a pasta de vídeos: ",
                action_text="Tentar novamente",
                on_action=self._open_video_folder,
                secondary_text="Abrir Diagnóstico",
                on_secondary=lambda: self.show_tab("diagnostics"),
                technical_details=str(exc),
            )

    def _open_local_video(self) -> None:
        cand = self.snapshot.get("next_candidate")
        if not cand:
            self.banners.show_feedback(
                "Nenhum vídeo carregado para exibir.", tone="attention"
            )
            return
        from stories_app.ui.actions import _resolve_symbol

        target = (
            self.active_framed_copy.copy_path
            if self.active_framed_copy
            else Path(cand["path"])
        )
        msgbox_cls = _resolve_symbol("QMessageBox", QMessageBox)
        if not target.is_file():
            box = msgbox_cls(self._parent_widget())
            box.setWindowTitle("Ver vídeo")
            box.setIcon(QMessageBox.Icon.Warning)
            box.setText(
                "O arquivo de vídeo não foi encontrado no disco. Atualize a fila ou abra a pasta de vídeos."
            )
            btn_folder = box.addButton(
                "Abrir pasta de vídeos", QMessageBox.ButtonRole.ActionRole
            )
            box.addButton("Fechar", QMessageBox.ButtonRole.RejectRole)
            box.exec()
            if box.clickedButton() is btn_folder:
                self._open_video_folder()
            return
        try:
            self.backend.open_video_fn(target)
        except Exception as exc:  # noqa: BLE001  # UI boundary: warn user on video playback launch failure
            self._show_action_error(
                str(exc),
                default_message="Não foi possível abrir o vídeo no player padrão.",
                prefix="Não foi possível abrir o vídeo no player padrão: ",
                action_text="Tentar novamente",
                on_action=self._open_local_video,
                secondary_text="Abrir pasta de vídeos",
                on_secondary=self._open_video_folder,
                technical_details=str(exc),
            )

    def _confirm_close_with_unsaved_config(self) -> bool:
        """Retorna True se o fechamento pode prosseguir; False para cancelar."""
        if not self.config_tab.has_unsaved_changes():
            return True
        from PySide6.QtWidgets import QApplication

        from stories_app.ui.actions import _resolve_symbol

        parent_widget = self._parent_widget()
        if parent_widget is not None and not parent_widget.isVisible():
            self.show_tab("config")

        msgbox_cls = _resolve_symbol("QMessageBox", QMessageBox)
        box = msgbox_cls(parent_widget)
        box.setWindowTitle("Alterações não salvas")
        box.setIcon(QMessageBox.Icon.Warning)
        box.setText("Você tem alterações não salvas na aba Configuração.")
        box.setInformativeText("Deseja salvar antes de sair?")
        btn_save = box.addButton("Salvar e sair", QMessageBox.ButtonRole.AcceptRole)
        btn_discard = box.addButton(
            "Descartar e sair", QMessageBox.ButtonRole.DestructiveRole
        )
        box.addButton("Cancelar", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        if clicked is btn_discard:
            return True
        if clicked is btn_save:
            self.config_tab.save()
            self.config_tab.wait()
            app = QApplication.instance()
            if app is not None:
                app.processEvents()
            if self.config_tab.has_unsaved_changes():
                self.show_tab("config")
                return False
            return True
        return False
