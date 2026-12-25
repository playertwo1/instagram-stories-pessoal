"""Fluxos de ações assíncronas e diálogos acionados a partir do MainWindow."""

from __future__ import annotations

import functools
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QMessageBox, QWidget

import stories
from stories_app import health
from stories_app.framing import FramedCopyResult, cleanup_abandoned_copies
from stories_app.sanitizer import classify_error, sanitize_text
from stories_app.ui.controller import UIStateController, confirm_instagram_login
from stories_app.ui.dialogs import (
    ConfirmPublishDialog,
    PauseDialog,
    ResolveAttemptDialog,
)
from stories_app.ui.framing_dialog import FramingDialog
from stories_app.ui.workers import CallableWorker

if TYPE_CHECKING:
    from stories_app.ui.backend import AppBackend
    from stories_app.ui.config_tab import ConfigTab
    from stories_app.ui.diagnostics_tab import DiagnosticsTab
    from stories_app.ui.next_tab import NextTab
    from stories_app.ui.shell_widgets import FooterBar, ShellBanners
    from stories_app.ui.workers import WorkerPool


def _app_symbol(name: str, fallback: Any) -> Any:
    """Resolve símbolos monkeypatcháveis em stories_app.ui.app (ex.: FramingDialog, QMessageBox)."""
    mod = sys.modules.get("stories_app.ui.app")
    return getattr(mod, name, fallback) if mod is not None else fallback


class WindowActionsMixin:
    """Mixin com as ações de usuário (publicação, enquadramento, sincronização, pausa, login e resolução)."""

    if TYPE_CHECKING:
        backend: AppBackend
        snapshot: dict
        current_thumb: QPixmap | None
        framed_thumb: QPixmap | None
        _current_thumb_key: tuple[str, int, int] | None
        _framed_thumb_key: tuple[str, int, int] | None
        _current_thumb_error: str | None
        _framed_thumb_error: str | None
        active_framed_copy: FramedCopyResult | None
        _framing_busy: bool
        _worker_pool: WorkerPool
        ui_controller: UIStateController
        next_tab: NextTab
        config_tab: ConfigTab
        diag_tab: DiagnosticsTab
        banners: ShellBanners
        footer: FooterBar
        _last_action_op_id: str
        _last_action_retry: Callable[[], object] | None

        @property
        def _busy(self) -> bool: ...

        def show_tab(self, name: str) -> None: ...
        def refresh_snapshot(self) -> int: ...
        def _update_next_tab(self, snap: dict) -> None: ...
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
            return
        target = (
            self.active_framed_copy.copy_path
            if self.active_framed_copy
            else Path(cand["path"])
        )
        msgbox_cls = _app_symbol("QMessageBox", QMessageBox)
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

    def _schedule_framed_cleanup(
        self, framed_dir: Path, keep_copy: FramedCopyResult | None
    ) -> None:
        protected_paths = {keep_copy.copy_path} if keep_copy is not None else set()

        def _cleanup() -> None:
            cleanup_abandoned_copies(
                framed_dir,
                protected_paths=protected_paths,
                protected_hashes=self.backend.protected_framed_hashes(),
            )

        worker = CallableWorker(_cleanup)
        self._worker_pool.start(worker)

    def _discard_framed_copy(self) -> None:
        if self._busy or self._framing_busy or self.active_framed_copy is None:
            return
        cand = self.snapshot.get("next_candidate") or {}
        mc = cand.get("media_check") or {}
        blocks_publish = mc.get("status") == "warning"
        info_txt = (
            "Ao voltar ao vídeo original, a publicação ficará bloqueada até gerar um novo enquadramento 9:16."
            if blocks_publish
            else "A cópia 9:16 aplicada será descartada e o painel voltará ao vídeo original."
        )
        msgbox_cls = _app_symbol("QMessageBox", QMessageBox)
        box = msgbox_cls(self._parent_widget())
        box.setWindowTitle("Descartar cópia 9:16?")
        box.setIcon(QMessageBox.Icon.Warning)
        box.setText("Deseja descartar a cópia 9:16 e usar o vídeo original?")
        box.setInformativeText(info_txt)
        btn_keep = box.addButton("Manter cópia 9:16", QMessageBox.ButtonRole.RejectRole)
        btn_discard = box.addButton(
            "Descartar e usar original", QMessageBox.ButtonRole.DestructiveRole
        )
        box.setDefaultButton(btn_keep)
        box.setEscapeButton(btn_keep)
        box.exec()
        if box.clickedButton() is not btn_discard:
            return
        self.active_framed_copy = None
        self.framed_thumb = None
        self._framed_thumb_key = None
        self._framed_thumb_error = None
        if self.snapshot:
            self._update_next_tab(self.snapshot)
        self.ui_controller.notify_feedback(
            "Cópia 9:16 descartada. Voltando ao vídeo original."
        )
        self._schedule_framed_cleanup(self.backend.work_dir / "framed", None)

    def _start_framed_postprocess(
        self, framed_copy: FramedCopyResult, framed_dir: Path
    ) -> None:
        self.framed_thumb = None
        self._framed_thumb_key = None
        self._framed_thumb_error = None
        self._framing_busy = True
        self.next_tab.set_framing_busy(True)
        if self.snapshot:
            self._update_next_tab(self.snapshot)

        def _postprocess() -> dict:
            thumb_file = self.backend.load_framed_thumb(framed_copy)
            thumb_error = (
                self.backend.last_framed_thumb_error if not thumb_file else None
            )
            cleanup_abandoned_copies(
                framed_dir,
                protected_paths={framed_copy.copy_path},
                protected_hashes=self.backend.protected_framed_hashes(),
            )
            return {
                "thumb_file": thumb_file,
                "thumb_error": thumb_error,
                "framed_copy": framed_copy,
            }

        worker = CallableWorker(_postprocess)
        worker.completed.connect(self._on_framing_postprocess_done)
        worker.failed.connect(self._on_framing_postprocess_failed)
        self._worker_pool.start(worker)

    def _retry_preview(self) -> None:
        if self._busy or self._framing_busy:
            return
        if self.active_framed_copy is not None:
            self._start_framed_postprocess(
                self.active_framed_copy, self.backend.work_dir / "framed"
            )
        else:
            self.refresh_snapshot()

    def _regenerate_candidate_preview_file(
        self,
        cand: dict,
        cancel_event: threading.Event | None = None,
    ) -> tuple[str | None, str | None]:
        target_thumb = self.backend.thumb_dir / f"{cand['sha256'][:16]}.jpg"
        try:
            if target_thumb.is_file():
                target_thumb.unlink()
            if cancel_event is not None:
                try:
                    stories.make_thumbnail(
                        Path(cand["path"]),
                        output_path=target_thumb,
                        cancel_event=cancel_event,
                    )
                except TypeError:
                    stories.make_thumbnail(Path(cand["path"]), output_path=target_thumb)
            else:
                stories.make_thumbnail(Path(cand["path"]), output_path=target_thumb)
        except Exception as exc:  # noqa: BLE001  # UI boundary: return preview error to dialog
            err = (
                sanitize_text(str(exc))
                or "Não foi possível gerar a prévia local do vídeo."
            )
            return None, err
        return str(target_thumb), None

    def _apply_reloaded_candidate_preview(
        self,
        thumb_file: str | None,
        err: str | None,
    ) -> tuple[QPixmap | None, str | None]:
        if err or not thumb_file:
            final_err = err or "Não foi possível gerar a prévia local do vídeo."
            self._current_thumb_error = final_err
            if self.snapshot:
                self.snapshot["thumb_error"] = final_err
                self._update_next_tab(self.snapshot)
            return None, final_err
        pm, key, load_err = self.next_tab.load_cached_pixmap_with_error(thumb_file)
        self.current_thumb, self._current_thumb_key = pm, key
        self._current_thumb_error = load_err
        if self.snapshot:
            self.snapshot["thumb_error"] = load_err
            self._update_next_tab(self.snapshot)
        return pm, load_err

    def _reload_candidate_preview(
        self, cand: dict
    ) -> tuple[QPixmap | None, str | None]:
        thumb_file, err = self._regenerate_candidate_preview_file(cand)
        return self._apply_reloaded_candidate_preview(thumb_file, err)

    def _open_framing_dialog(self) -> None:
        if (
            self._busy
            or self._framing_busy
            or not (cand := self.snapshot.get("next_candidate"))
        ):
            return
        framed_dir = self.backend.work_dir / "framed"
        framing_cls = _app_symbol("FramingDialog", FramingDialog)
        kwargs: dict[str, Any] = {
            "out_dir": framed_dir,
            "open_video_fn": self.backend.open_video_fn,
            "parent": self._parent_widget(),
        }
        if framing_cls is FramingDialog:
            kwargs["initial_copy"] = self.active_framed_copy
            kwargs["preview_error"] = self._current_thumb_error or self.snapshot.get(
                "thumb_error"
            )
            kwargs["reload_preview_fn"] = lambda cancel_event=None: (
                self._regenerate_candidate_preview_file(cand, cancel_event=cancel_event)
            )
            kwargs["apply_reloaded_preview_fn"] = self._apply_reloaded_candidate_preview
            kwargs["worker_pool"] = self._worker_pool
        dlg = framing_cls(
            Path(cand["path"]),
            cand["filename"],
            cand["sha256"],
            cand["media_check"],
            self.current_thumb,
            **kwargs,
        )
        if (
            dlg.exec() == framing_cls.DialogCode.Accepted
            and dlg.result_copy is not None
        ):
            self.active_framed_copy = dlg.result_copy
            self._start_framed_postprocess(dlg.result_copy, framed_dir)
        else:
            self._schedule_framed_cleanup(framed_dir, self.active_framed_copy)

    def _on_framing_postprocess_done(self, res: dict) -> None:
        self._framing_busy = False
        self.next_tab.set_framing_busy(False)
        if self.active_framed_copy == res.get("framed_copy"):
            pm, key, load_err = self.next_tab.load_cached_pixmap_with_error(
                res.get("thumb_file")
            )
            self.framed_thumb, self._framed_thumb_key = pm, key
            self._framed_thumb_error = (
                load_err or res.get("thumb_error") if pm is None else None
            )
        if self.snapshot:
            self._update_next_tab(self.snapshot)

    def _on_framing_postprocess_failed(self, msg: str) -> None:
        self._framing_busy = False
        self.next_tab.set_framing_busy(False)
        safe_msg = sanitize_text(msg) or "Não foi possível atualizar a prévia local."
        self._framed_thumb_error = safe_msg
        if self.snapshot:
            self._update_next_tab(self.snapshot)
        self._show_action_error(
            msg,
            default_message="Não foi possível atualizar a prévia local.",
            prefix="Não foi possível atualizar a prévia local: ",
            action_text="Tentar novamente",
            on_action=self._retry_preview,
            secondary_text="Abrir Diagnóstico",
            on_secondary=lambda: self.show_tab("diagnostics"),
            technical_details=msg,
        )

    def _open_publish_confirmation(self) -> None:
        if self._busy or not (cand := self.snapshot.get("next_candidate")):
            return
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
            msgbox = _app_symbol("QMessageBox", QMessageBox)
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
        if (self.snapshot.get("pause") or {}).get("active"):
            self._run_action(
                self.backend.resume,
                self._on_resume_done,
                "Retomando agendamento…",
                op_id="resume",
            )
            return
        settings = self.backend.health_service.settings()
        post_time = settings.get("POST_TIME") or stories.POST_TIME
        tz_name = settings.get("TIMEZONE") or stories.TIMEZONE
        dlg = PauseDialog(
            self.backend.clock.local_now(),
            post_time,
            parent=self._parent_widget(),
            timezone_name=tz_name,
        )
        if dlg.exec() == PauseDialog.DialogCode.Accepted:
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

    def _confirm_close_with_unsaved_config(self) -> bool:
        """Retorna True se o fechamento pode prosseguir; False para cancelar."""
        if not self.config_tab.has_unsaved_changes():
            return True
        from PySide6.QtWidgets import QApplication

        parent_widget = self._parent_widget()
        if parent_widget is not None and not parent_widget.isVisible():
            self.show_tab("config")

        msgbox_cls = _app_symbol("QMessageBox", QMessageBox)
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
