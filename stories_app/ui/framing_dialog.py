"""Prévia 9:16, worker de renderização e diálogo de enquadramento de vídeo."""

from __future__ import annotations

import functools
import inspect
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QButtonGroup,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from stories_app.framing import FramedCopyResult, render_framed_copy
from stories_app.sanitizer import sanitize_text
from stories_app.ui.framing_preview import FramingPreviewWidget as FramingPreviewWidget
from stories_app.ui.theme import PALETTE
from stories_app.ui.widgets import configure_dialog_buttons
from stories_app.ui.workers import CallableWorker, WorkerPool

_DEFAULT_RELOAD_POOL: WorkerPool | None = None


def _get_default_reload_pool() -> WorkerPool:
    global _DEFAULT_RELOAD_POOL
    if _DEFAULT_RELOAD_POOL is None:
        _DEFAULT_RELOAD_POOL = WorkerPool()
    return _DEFAULT_RELOAD_POOL


class _RenderWorker(QThread):
    progress_changed = Signal(int)
    render_done = Signal(object)
    render_failed = Signal(str)

    def __init__(
        self,
        source_path: Path,
        mode: str,
        offset: float,
        original_sha256: str,
        out_dir: Path | None,
        cancel_event: threading.Event,
    ) -> None:
        super().__init__()
        self.source_path, self.mode, self.offset = source_path, mode, offset
        self.original_sha256, self.out_dir, self.cancel_event = (
            original_sha256,
            out_dir,
            cancel_event,
        )

    def run(self) -> None:
        try:
            res = render_framed_copy(
                self.source_path,
                self.mode,
                self.offset,
                out_dir=self.out_dir,
                original_sha256=self.original_sha256,
                progress_cb=self.progress_changed.emit,
                cancel_event=self.cancel_event,
            )
            self.render_done.emit(res)
        except Exception as exc:  # noqa: BLE001  # UI boundary: surface framing render error without crashing thread
            self.render_failed.emit(str(exc))


class FramingDialog(QDialog):
    """Diálogo V2 para enquadramento 9:16 com geração de cópia local (nunca publica)."""

    def __init__(
        self,
        source_path: Path,
        filename: str,
        original_sha256: str,
        media_check: dict,
        thumb_pixmap: QPixmap | None,
        *,
        out_dir: Path | None = None,
        open_video_fn: Callable[[Path], None] | None = None,
        initial_copy: FramedCopyResult | None = None,
        preview_error: str | None = None,
        reload_preview_fn: Callable[..., tuple[Any, str | None]] | None = None,
        apply_reloaded_preview_fn: Callable[
            [str | None, str | None], tuple[QPixmap | None, str | None]
        ]
        | None = None,
        worker_pool: WorkerPool | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Ajustar para Story (9:16)")
        self.setMinimumSize(720, 520)
        self.source_path, self.original_sha256, self.out_dir = (
            source_path,
            original_sha256,
            out_dir,
        )
        self.open_video_fn = open_video_fn
        self._reload_preview_fn = reload_preview_fn
        self._apply_reloaded_preview_fn = apply_reloaded_preview_fn
        self._src_w = max(1, int(media_check.get("width") or 16))
        self._src_h = max(1, int(media_check.get("height") or 9))
        self._initial_copy = (
            initial_copy
            if initial_copy is not None
            and initial_copy.original_sha256 == original_sha256
            else None
        )
        self.result_copy: FramedCopyResult | None = None
        self._unapplied_render = self._closing_confirmed = False
        self._cancel_event: threading.Event | None = None
        self._worker: _RenderWorker | None = None
        self._reload_worker_pool: WorkerPool = (
            worker_pool if worker_pool is not None else _get_default_reload_pool()
        )
        self._reload_cancel_event: threading.Event | None = None
        self._reload_worker: CallableWorker | None = None
        self._reload_seq: int = 0

        root = QHBoxLayout(self)
        root.setSpacing(18)

        left_col = QVBoxLayout()
        left_col.setSpacing(8)
        self.preview = FramingPreviewWidget(
            thumb_pixmap, self._src_w, self._src_h, preview_error=preview_error
        )
        left_col.addWidget(self.preview, 1)
        self.btn_reload_preview = QPushButton("Recarregar prévia")
        self.btn_reload_preview.setAccessibleName(
            "Recarregar prévia do vídeo no diálogo de enquadramento"
        )
        self.btn_reload_preview.setVisible(
            (not self.preview.has_pixmap()) and self._reload_preview_fn is not None
        )
        self.btn_reload_preview.clicked.connect(self._reload_preview)
        self.reload_progress = QProgressBar()
        self.reload_progress.setRange(0, 0)
        self.reload_progress.setTextVisible(False)
        self.reload_progress.setFixedHeight(6)
        self.reload_progress.setVisible(False)
        for w in (self.btn_reload_preview, self.reload_progress):
            left_col.addWidget(w)
        root.addLayout(left_col, 0)

        self.right_scroll = QScrollArea()
        self.right_scroll.setWidgetResizable(True)
        self.right_scroll.setFrameShape(QFrame.Shape.NoFrame)
        right_container = QWidget()
        right = QVBoxLayout(right_container)
        right.setContentsMargins(0, 0, 4, 0)
        right.setSpacing(10)
        title = QLabel("Ajustar para Story")
        title.setObjectName("SectionTitle")
        right.addWidget(title)

        sub = QLabel(
            f"{filename} · original {media_check.get('orientation', '')} ({media_check.get('width', 0)}×{media_check.get('height', 0)})"
        )
        sub.setObjectName("Muted")
        sub.setWordWrap(True)
        sub.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        right.addWidget(sub)

        mode_col = QVBoxLayout()
        mode_col.setSpacing(6)
        self.rb_fit = QRadioButton("Encaixar (vídeo inteiro)")
        self.rb_fill = QRadioButton("Preencher (cortar bordas)")
        init_mode = self._initial_copy.mode if self._initial_copy else "fit"
        raw_offset = self._initial_copy.offset if self._initial_copy else 0.0
        init_offset = int(round(raw_offset * 100))
        (self.rb_fill if init_mode == "fill" else self.rb_fit).setChecked(True)
        grp = QButtonGroup(self)
        for rb in (self.rb_fit, self.rb_fill):
            grp.addButton(rb)
            mode_col.addWidget(rb)
        right.addLayout(mode_col)

        self.offset_label = QLabel("")
        self.offset_label.setObjectName("Muted")
        self.offset_label.setWordWrap(True)
        right.addWidget(self.offset_label)

        self.offset_slider = QSlider(Qt.Orientation.Horizontal)
        self.offset_slider.setRange(-100, 100)
        self.offset_slider.setValue(max(-100, min(100, init_offset)))
        self.offset_slider.setEnabled(False)
        self.offset_slider.setAccessibleName("Posição do recorte 9 por 16")
        right.addWidget(self.offset_slider)

        note = QLabel(
            "O arquivo original não será alterado. Gerar a cópia local não publica."
        )
        note.setStyleSheet(f"color: {PALETTE['success']};")
        note.setWordWrap(True)
        right.addWidget(note)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setVisible(False)
        right.addWidget(self.progress)

        self.status_label = QLabel("")
        self.status_label.setWordWrap(True)
        self.status_label.setObjectName("Muted")
        right.addWidget(self.status_label)

        right.addStretch(1)

        btn_row1 = QHBoxLayout()
        self.btn_render = QPushButton("Gerar cópia local")
        self.btn_render.setObjectName("PrimaryButton")
        self.btn_cancel_render = QPushButton("Cancelar")
        self.btn_preview_copy = QPushButton("Ver cópia")
        for b in (self.btn_cancel_render, self.btn_preview_copy):
            b.setVisible(False)
        for b in (self.btn_render, self.btn_cancel_render, self.btn_preview_copy):
            btn_row1.addWidget(b)
        btn_row1.addStretch(1)
        right.addLayout(btn_row1)

        btn_row2 = QHBoxLayout()
        self.btn_apply = QPushButton("Usar cópia na prévia")
        self.btn_apply.setEnabled(False)
        self.btn_close = QPushButton("Fechar")
        btn_row2.addStretch(1)
        for b in (self.btn_apply, self.btn_close):
            btn_row2.addWidget(b)
        right.addLayout(btn_row2)
        self.right_scroll.setWidget(right_container)
        root.addWidget(self.right_scroll, 1)

        self.rb_fit.toggled.connect(self._on_controls_changed)
        self.rb_fill.toggled.connect(self._on_controls_changed)
        self.offset_slider.valueChanged.connect(self._on_controls_changed)
        self.btn_render.clicked.connect(self._start_render)
        self.btn_cancel_render.clicked.connect(self._cancel_render)
        self.btn_preview_copy.clicked.connect(self._open_copy)
        self.btn_apply.clicked.connect(self.accept)
        self.btn_close.clicked.connect(self.reject)
        configure_dialog_buttons(self, default_button=self.btn_render)
        self._on_controls_changed()

    def _current_mode(self) -> str:
        return "fill" if self.rb_fill.isChecked() else "fit"

    def _current_offset(self) -> float:
        return self.offset_slider.value() / 100.0

    def _crop_axis_label(self) -> str:
        return "horizontal" if (self._src_w / self._src_h) > (9 / 16) else "vertical"

    def _reload_preview(self) -> None:
        if self._reload_preview_fn is None:
            return
        if self._reload_worker is not None and self._reload_worker.isRunning():
            return
        fn = self._reload_preview_fn
        self._reload_seq += 1
        req_id = self._reload_seq
        cancel_event = threading.Event()
        self._reload_cancel_event = cancel_event
        self.btn_reload_preview.setEnabled(False)
        self.btn_reload_preview.setText("Recarregando prévia…")
        self.reload_progress.setVisible(True)
        self.preview.set_loading(True)
        accepts_cancel = len(inspect.signature(fn).parameters) > 0
        worker = CallableWorker(
            (lambda: fn(cancel_event)) if accepts_cancel else (lambda: fn()),
        )
        worker.completed.connect(
            functools.partial(self._on_reload_preview_done, req_id)
        )
        worker.failed.connect(functools.partial(self._on_reload_preview_failed, req_id))
        self._reload_worker = worker
        self._reload_worker_pool.start(worker)

    def _finish_reload_ui(self) -> None:
        self._reload_worker = None
        self._reload_cancel_event = None
        self.preview.set_loading(False)
        self.reload_progress.setVisible(False)
        self.btn_reload_preview.setText("Recarregar prévia")
        self.btn_reload_preview.setEnabled(True)

    def _sync_preview_after_reload(self) -> None:
        mode = self._current_mode()
        offset = self._current_offset()
        self.preview.set_framing(mode, offset)
        render_running = self._worker is not None and self._worker.isRunning()
        if not render_running:
            self.offset_slider.setEnabled(mode == "fill" and self.preview.has_pixmap())

    def _on_reload_preview_done(self, req_id: int, result: object) -> None:
        if req_id != self._reload_seq:
            return
        self._finish_reload_ui()
        raw_first, raw_err = result if isinstance(result, tuple) else (None, None)
        if self._apply_reloaded_preview_fn is not None:
            thumb_file = str(raw_first) if raw_first is not None else None
            pm, err = self._apply_reloaded_preview_fn(thumb_file, raw_err)
        else:
            pm = raw_first if isinstance(raw_first, QPixmap) else None
            err = raw_err
        self.preview.set_preview(pm, err)
        self.btn_reload_preview.setVisible(not self.preview.has_pixmap())
        self._sync_preview_after_reload()
        if not self.preview.has_pixmap() and err:
            safe_err = sanitize_text(str(err))
            self.status_label.setText(safe_err)
            self.status_label.setStyleSheet(f"color: {PALETTE['danger']};")

    def _on_reload_preview_failed(self, req_id: int, msg: str) -> None:
        if req_id != self._reload_seq:
            return
        self._finish_reload_ui()
        safe_err = (
            sanitize_text(msg) or "Não foi possível recarregar a prévia local do vídeo."
        )
        self.preview.set_preview(None, safe_err)
        self.btn_reload_preview.setVisible(True)
        self.status_label.setText(safe_err)
        self.status_label.setStyleSheet(f"color: {PALETTE['danger']};")

    def _stop_reload_worker(self) -> None:
        self._reload_seq += 1
        if self._reload_cancel_event is not None:
            self._reload_cancel_event.set()
        worker = self._reload_worker
        self._reload_worker = None
        self._reload_cancel_event = None
        if worker is None:
            return
        for sig in (worker.completed, worker.failed):
            try:
                sig.disconnect()
            except (RuntimeError, TypeError):
                pass

    def _reset_status_style(self) -> None:
        self.status_label.setStyleSheet("")

    def _set_primary_action(self, apply_ready: bool) -> None:
        self.btn_render.setObjectName("" if apply_ready else "PrimaryButton")
        self.btn_apply.setObjectName("PrimaryButton" if apply_ready else "")
        configure_dialog_buttons(
            self, default_button=self.btn_apply if apply_ready else self.btn_render
        )
        for btn in (self.btn_render, self.btn_apply):
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    def _set_controls_locked(self, locked: bool) -> None:
        self.rb_fit.setEnabled(not locked)
        self.rb_fill.setEnabled(not locked)
        self.offset_slider.setEnabled(
            (not locked)
            and self._current_mode() == "fill"
            and self.preview.has_pixmap()
        )
        self.btn_preview_copy.setEnabled(not locked)

    def _on_controls_changed(self) -> None:
        mode = self._current_mode()
        offset = self._current_offset()
        self.offset_slider.setEnabled(mode == "fill" and self.preview.has_pixmap())
        if mode == "fit":
            self.offset_label.setText(
                "Encaixar mantém o vídeo inteiro com fundo discreto."
            )
        else:
            axis = self._crop_axis_label()
            pct = int(round(offset * 100))
            pos_txt = "centralizado" if pct == 0 else f"{pct:+d}%"
            self.offset_label.setText(f"Posição do recorte ({axis}): {pos_txt}")
        self.preview.set_framing(mode, offset)
        self._reset_status_style()
        # Qualquer troca de modo/posição invalida uma cópia gerada antes.
        if self.result_copy is not None:
            self.result_copy = None
            self._unapplied_render = False
            self.btn_apply.setEnabled(False)
            self._set_primary_action(False)
            self.btn_preview_copy.setVisible(False)
            self.status_label.setStyleSheet("")
            self.status_label.setText(
                "Ajuste alterado; gere uma nova cópia local para confirmar."
            )
        elif self.status_label.styleSheet():
            self.status_label.setStyleSheet("")

    def _start_render(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        self._cancel_event = threading.Event()
        self.progress.setValue(0)
        self.progress.setVisible(True)
        self._set_controls_locked(True)
        self.btn_render.setEnabled(False)
        self.btn_apply.setEnabled(False)
        self._set_primary_action(False)
        self.btn_cancel_render.setEnabled(True)
        self.btn_cancel_render.setVisible(True)
        self._reset_status_style()
        self.status_label.setText("Preparando cópia local 1080×1920…")
        self._worker = _RenderWorker(
            self.source_path,
            self._current_mode(),
            self._current_offset(),
            self.original_sha256,
            self.out_dir,
            self._cancel_event,
        )
        self._worker.progress_changed.connect(self.progress.setValue)
        self._worker.render_done.connect(self._on_render_done)
        self._worker.render_failed.connect(self._on_render_failed)
        self._worker.start()

    def _cancel_render(self) -> None:
        self.btn_cancel_render.setEnabled(False)
        self.progress.setVisible(False)
        self._reset_status_style()
        if self._cancel_event is not None:
            self._cancel_event.set()
            self.status_label.setText("Cancelando preparação…")

    def _finish_worker(self) -> None:
        worker = self._worker
        if worker is None:
            return
        if worker.isRunning() and worker is not QThread.currentThread():
            worker.wait(3000)
        if not worker.isRunning():
            self._worker = None

    def _on_render_done(self, res: FramedCopyResult) -> None:
        self._finish_worker()
        self.result_copy = res
        self._unapplied_render = True
        self.progress.setValue(100)
        self._set_controls_locked(False)
        self.btn_render.setEnabled(True)
        self.btn_cancel_render.setVisible(False)
        self.btn_cancel_render.setEnabled(True)
        self.btn_apply.setEnabled(True)
        self._set_primary_action(True)
        self.btn_preview_copy.setVisible(self.open_video_fn is not None)
        audio_txt = "com áudio" if res.has_audio else "sem áudio"
        self.status_label.setText(
            f"Cópia local pronta ({res.width}×{res.height}, {res.duration:.1f}s, {audio_txt})."
        )
        self.status_label.setStyleSheet(f"color: {PALETTE['success']};")

    def _on_render_failed(self, message: str) -> None:
        self._finish_worker()
        self.result_copy, self._unapplied_render = None, False
        self.progress.setVisible(False)
        self.progress.setValue(0)
        self._set_controls_locked(False)
        self.btn_render.setEnabled(True)
        self.btn_cancel_render.setVisible(False)
        self.btn_cancel_render.setEnabled(True)
        self.btn_preview_copy.setVisible(False)
        self.btn_apply.setEnabled(False)
        self._set_primary_action(False)
        self.status_label.setText(message)
        self.status_label.setStyleSheet(f"color: {PALETTE['danger']};")

    def _open_copy(self) -> None:
        if not self.result_copy or not self.open_video_fn:
            return
        copy_path = self.result_copy.copy_path
        if not copy_path.is_file():
            msg = "A cópia local 9:16 não foi encontrada no disco. Gere uma nova cópia."
        else:
            try:
                self.open_video_fn(copy_path)
                return
            except Exception as exc:  # noqa: BLE001  # UI boundary: report playback launch failure
                msg = f"Não foi possível abrir a cópia local: {sanitize_text(str(exc))}"
        self.status_label.setText(msg)
        self.status_label.setStyleSheet(f"color: {PALETTE['danger']};")
        QMessageBox.warning(self, "Ver cópia", msg)

    def _confirm_discard_unapplied(self) -> bool:
        if not self._unapplied_render or self._closing_confirmed:
            return True
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle("Descartar cópia local?")
        box.setText(
            "Você gerou uma cópia local 9:16 que ainda não foi aplicada na prévia. Deseja fechar e descartá-la?"
        )
        btn_keep = box.addButton("Manter cópia", QMessageBox.ButtonRole.RejectRole)
        btn_discard = box.addButton(
            "Fechar e descartar", QMessageBox.ButtonRole.DestructiveRole
        )
        box.setDefaultButton(btn_keep)
        box.setEscapeButton(btn_keep)
        box.exec()
        if box.clickedButton() is btn_discard:
            self._closing_confirmed = True
            return True
        return False

    def _stop_worker(self) -> None:
        self._stop_reload_worker()
        if self._cancel_event is not None:
            self._cancel_event.set()
        self._finish_worker()

    def accept(self) -> None:
        self._closing_confirmed = True
        self._stop_reload_worker()
        super().accept()

    def reject(self) -> None:
        if not self._confirm_discard_unapplied():
            return
        self._stop_worker()
        super().reject()

    def closeEvent(self, event) -> None:
        if not self._confirm_discard_unapplied():
            event.ignore()
            return
        self._stop_worker()
        super().closeEvent(event)
