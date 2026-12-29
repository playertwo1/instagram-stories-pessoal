"""Ações de enquadramento 9:16 e recarga de prévia local do MainWindow."""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QMessageBox, QWidget

from stories_app.engine.runtime import _resolve_config, _resolve_make_thumbnail_fn
from stories_app.framing import FramedCopyResult, cleanup_abandoned_copies
from stories_app.sanitizer import sanitize_text
from stories_app.ui.framing_dialog import FramingDialog
from stories_app.ui.workers import CallableWorker

if TYPE_CHECKING:
    from stories_app.ui.backend import AppBackend
    from stories_app.ui.controller import UIStateController
    from stories_app.ui.next_tab import NextTab
    from stories_app.ui.shell_widgets import ShellBanners
    from stories_app.ui.workers import WorkerPool


class WindowFramingActionsMixin:
    """Mixin com ações de enquadramento 9:16, limpeza de cópias e regeneração de prévia."""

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
        banners: ShellBanners

        @property
        def _busy(self) -> bool: ...

        def show_tab(self, name: str) -> None: ...
        def refresh_snapshot(self) -> int: ...
        def _update_next_tab(self, snap: dict) -> None: ...
        def _parent_widget(self) -> QWidget | None: ...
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

    def _schedule_framed_cleanup(
        self, framed_dir: Path, keep_copy: FramedCopyResult | None
    ) -> None:
        from stories_app.ui.actions import _resolve_symbol

        protected_paths = {keep_copy.copy_path} if keep_copy is not None else set()
        cleanup_fn = _resolve_symbol(
            "cleanup_abandoned_copies", cleanup_abandoned_copies
        )

        def _cleanup() -> None:
            cleanup_fn(
                framed_dir,
                protected_paths=protected_paths,
                protected_hashes=self.backend.protected_framed_hashes(),
            )

        worker = CallableWorker(_cleanup)
        self._worker_pool.start(worker)

    def _discard_framed_copy(self) -> None:
        if self._busy or self._framing_busy or self.active_framed_copy is None:
            return
        from stories_app.ui.actions import _resolve_symbol

        cand = self.snapshot.get("next_candidate") or {}
        mc = cand.get("media_check") or {}
        blocks_publish = mc.get("status") == "warning"
        info_txt = (
            "Ao voltar ao vídeo original, a publicação ficará bloqueada até gerar um novo enquadramento 9:16."
            if blocks_publish
            else "A cópia 9:16 aplicada será descartada e o painel voltará ao vídeo original."
        )
        msgbox_cls = _resolve_symbol("QMessageBox", QMessageBox)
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
        from stories_app.ui.actions import _resolve_symbol

        self.framed_thumb = None
        self._framed_thumb_key = None
        self._framed_thumb_error = None
        self._framing_busy = True
        self.next_tab.set_framing_busy(True)
        if self.snapshot:
            self._update_next_tab(self.snapshot)
        cleanup_fn = _resolve_symbol(
            "cleanup_abandoned_copies", cleanup_abandoned_copies
        )

        def _postprocess() -> dict:
            thumb_file = self.backend.load_framed_thumb(framed_copy)
            thumb_error = (
                self.backend.last_framed_thumb_error if not thumb_file else None
            )
            cleanup_fn(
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
            framed_thumb = (
                self.backend.thumb_dir
                / f"framed_{self.active_framed_copy.copy_sha256[:16]}.jpg"
            )
            try:
                framed_thumb.unlink(missing_ok=True)
            except OSError:
                pass
            self._start_framed_postprocess(
                self.active_framed_copy, self.backend.work_dir / "framed"
            )
        else:
            cand = self.snapshot.get("next_candidate")
            if isinstance(cand, dict) and cand.get("sha256"):
                cand_thumb = self.backend.thumb_dir / f"{cand['sha256'][:16]}.jpg"
                try:
                    cand_thumb.unlink(missing_ok=True)
                except OSError:
                    pass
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
            thumb_fn = _resolve_make_thumbnail_fn(_resolve_config())
            if cancel_event is not None:
                try:
                    thumb_fn(
                        Path(cand["path"]),
                        output_path=target_thumb,
                        cancel_event=cancel_event,
                    )
                except TypeError:
                    thumb_fn(Path(cand["path"]), output_path=target_thumb)
            else:
                thumb_fn(Path(cand["path"]), output_path=target_thumb)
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
        if self._busy or self._framing_busy:
            return
        cand = self.snapshot.get("next_candidate")
        if not cand:
            self.banners.show_feedback(
                "Nenhum vídeo carregado para enquadrar.", tone="attention"
            )
            return
        from stories_app.ui.actions import _resolve_symbol

        framed_dir = self.backend.work_dir / "framed"
        framing_cls = _resolve_symbol("FramingDialog", FramingDialog)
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
