"""Aba Próximo: faixa recolhível de configuração e prévia vertical local com ações de publicação."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from stories_app.framing import FramedCopyResult
from stories_app.ui.next_tab_helpers import (
    NextEmptyStateCard,
    build_preview_details,
    build_preview_error_box,
    empty_description_text,
    format_duration_label,
    format_sync_status,
    resolve_empty_state_meta,
    resolve_media_status,
    resolve_publish_state,
)
from stories_app.ui.onboarding import OnboardingChecklistWidget
from stories_app.ui.shell_widgets import badge_colors_for_tray_state
from stories_app.ui.theme import PALETTE
from stories_app.ui.widgets import (
    AsyncProgressBar,
    CurrentPageStackedWidget,
    make_badge,
    update_badge,
)

if TYPE_CHECKING:
    from stories_app.ui.backend import AppBackend

ThumbKey = tuple[str, int, int]


class NextTab(QWidget):
    """Aba Próximo contendo a faixa recolhível de setup inicial e a prévia do próximo vídeo."""

    configure_account_requested = Signal()
    login_requested = Signal()
    sync_requested = Signal()
    register_task_requested = Signal()
    open_video_folder_requested = Signal()
    watch_video_requested = Signal()
    frame_video_requested = Signal()
    discard_framed_copy_requested = Signal()
    retry_preview_requested = Signal()
    retry_snapshot_requested = Signal()
    open_diagnostics_requested = Signal()
    publish_requested = Signal()
    setup_toggled = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._pixmap_cache: dict[ThumbKey, QPixmap] = {}
        self._scaled_thumb_cache: dict[tuple[ThumbKey, int, int], QPixmap] = {}
        self._last_rendered_thumb_key: tuple[str, ThumbKey | None] | None = None

        self.lbl_preview_error_title: QLabel
        self.lbl_preview_error_detail: QLabel
        self.btn_retry_preview: QPushButton
        self.btn_preview_diag: QPushButton
        self.lbl_next_badge: QLabel
        self.lbl_next_title: QLabel
        self.lbl_next_account: QLabel
        self.lbl_next_pos: QLabel
        self.lbl_next_sync: QLabel
        self.media_box: QFrame
        self.lbl_media_status: QLabel
        self.lbl_media_detail: QLabel
        self.framed_active_row: QWidget
        self.lbl_framed_active: QLabel
        self.btn_discard_framed: QPushButton
        self.framing_progress_bar: AsyncProgressBar
        self.framing_progress_box: AsyncProgressBar
        self.btn_watch: QPushButton
        self.btn_open_folder: QPushButton
        self.btn_frame: QPushButton
        self.btn_publish: QPushButton
        self.lbl_confirm_hint: QLabel

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        self._next_page = QWidget()
        next_root = QVBoxLayout(self._next_page)
        next_root.setContentsMargins(14, 14, 14, 14)
        next_root.setSpacing(12)

        self.onboarding = OnboardingChecklistWidget()
        next_root.addWidget(self.onboarding)

        self.content_stack = CurrentPageStackedWidget()
        self.preview_page = self._build_preview_page()
        self.empty_page = self._build_empty_page()
        self.loading_page = self._build_loading_page()
        self.error_page = self._build_error_page()
        self.content_stack.addWidget(self.preview_page)
        self.content_stack.addWidget(self.empty_page)
        self.content_stack.addWidget(self.loading_page)
        self.content_stack.addWidget(self.error_page)

        self.set_loading_state()
        next_root.addWidget(self.content_stack, 1)
        scroll.setWidget(self._next_page)
        root.addWidget(scroll)
        self._connect_signals()

    def _build_preview_page(self) -> QWidget:
        page = QWidget()
        layout = QHBoxLayout(page)
        layout.setSpacing(18)
        layout.setContentsMargins(0, 0, 0, 0)

        self.left_card = QFrame()
        self.left_card.setObjectName("CardAlt")
        left_lay = QVBoxLayout(self.left_card)
        left_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_thumb = QLabel("Prévia local")
        self.lbl_thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_thumb.setMinimumSize(216, 384)
        self.lbl_thumb.setStyleSheet(
            f"background-color: {PALETTE['bg']}; border-radius: 10px; border: 1px solid {PALETTE['border']};"
        )
        self.preview_error_box = build_preview_error_box(self)
        self.lbl_duration = QLabel("")
        self.lbl_duration.setObjectName("Muted")
        self.lbl_duration.setAlignment(Qt.AlignmentFlag.AlignCenter)
        left_lay.addWidget(self.lbl_thumb)
        left_lay.addWidget(self.preview_error_box)
        left_lay.addWidget(self.lbl_duration)
        layout.addWidget(self.left_card, 0)

        layout.addLayout(build_preview_details(self), 1)
        return page

    @staticmethod
    def _wrap_card_page(card: QWidget) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        card.setMinimumHeight(200)
        lay.addWidget(card, 1)
        return page

    def _build_empty_page(self) -> QWidget:
        self.next_empty_card = NextEmptyStateCard(
            "Nenhum vídeo elegível na fila",
            empty_description_text(False),
            actions=[
                ("Atualizar fila", self.sync_requested.emit, True),
                ("Abrir pasta de vídeos", self.open_video_folder_requested.emit, False),
            ],
        )
        return self._wrap_card_page(self.next_empty_card)

    def _build_loading_page(self) -> QWidget:
        self.next_loading_card = QFrame()
        self.next_loading_card.setObjectName("Card")
        lcard_lay = QVBoxLayout(self.next_loading_card)
        lcard_lay.setContentsMargins(24, 24, 24, 24)
        lcard_lay.setSpacing(10)
        lcard_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        center = Qt.AlignmentFlag.AlignHCenter
        self.lbl_loading_badge = make_badge(
            "CARREGANDO", PALETTE["text_secondary"], PALETTE["surface_alt"]
        )
        lcard_lay.addWidget(self.lbl_loading_badge, 0, center)
        self.lbl_loading_title = QLabel("Carregando painel…")
        self.lbl_loading_title.setAlignment(center)
        self.lbl_loading_title.setStyleSheet(
            f"font-size: 15pt; font-weight: 700; color: {PALETTE['text']};"
        )
        self.lbl_loading_desc = QLabel("Lendo fila, prévia local e status da conta.")
        self.lbl_loading_desc.setObjectName("Muted")
        self.lbl_loading_desc.setWordWrap(True)
        self.lbl_loading_desc.setAlignment(center)
        self.loading_progress_bar = AsyncProgressBar()
        for w in (
            self.lbl_loading_title,
            self.lbl_loading_desc,
            self.loading_progress_bar,
        ):
            lcard_lay.addWidget(w)
        return self._wrap_card_page(self.next_loading_card)

    def _build_error_page(self) -> QWidget:
        self.next_error_card = NextEmptyStateCard(
            "Não foi possível carregar o painel",
            "Ocorreu um erro ao ler o painel. Tente novamente ou abra o diagnóstico.",
            actions=[
                ("Tentar novamente", self.retry_snapshot_requested.emit, True),
                ("Abrir diagnóstico", self.open_diagnostics_requested.emit, False),
            ],
        )
        self.next_error_card.set_badge(
            "ATENÇÃO", PALETTE["attention"], PALETTE["attention_bg"]
        )
        return self._wrap_card_page(self.next_error_card)

    def _connect_signals(self) -> None:
        self.onboarding.configure_account_requested.connect(
            self.configure_account_requested.emit
        )
        self.onboarding.login_requested.connect(self.login_requested.emit)
        self.onboarding.sync_requested.connect(self.sync_requested.emit)
        self.onboarding.register_task_requested.connect(
            self.register_task_requested.emit
        )
        self.onboarding.toggled.connect(self._on_setup_toggled)
        self.btn_watch.clicked.connect(self.watch_video_requested.emit)
        self.btn_open_folder.clicked.connect(self.open_video_folder_requested.emit)
        self.btn_frame.clicked.connect(self.frame_video_requested.emit)
        self.btn_discard_framed.clicked.connect(self.discard_framed_copy_requested.emit)
        self.btn_retry_preview.clicked.connect(self.retry_preview_requested.emit)
        self.btn_preview_diag.clicked.connect(self.open_diagnostics_requested.emit)
        self.btn_publish.clicked.connect(self.publish_requested.emit)

    def _set_stack_page(self, page: QWidget) -> None:
        min_w, min_h = (216, 384) if page is self.preview_page else (0, 0)
        self.lbl_thumb.setMinimumSize(min_w, min_h)
        self.preview_error_box.setMinimumSize(min_w, min_h)
        self.content_stack.setMinimumHeight(0)
        for i in range(self.content_stack.count()):
            w = self.content_stack.widget(i)
            if w is None:
                continue
            if w is page:
                w.setSizePolicy(
                    QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred
                )
                w.setMaximumHeight(16777215)
            else:
                w.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
                w.setMaximumHeight(0)
        self.content_stack.setCurrentWidget(page)
        self.content_stack.updateGeometry()
        self._next_page.adjustSize()

    def _on_setup_toggled(self) -> None:
        self.sync_primary_buttons()
        self.setup_toggled.emit()

    def sync_primary_buttons(self) -> None:
        strip_owns_primary = self.onboarding.owns_primary()
        videos_in_strip = self.onboarding.step_visible("videos")
        OnboardingChecklistWidget.set_button_primary(
            self.btn_publish, not strip_owns_primary
        )
        if self.next_empty_card.buttons:
            btn_sync = self.next_empty_card.buttons[0]
            btn_sync.setVisible(not videos_in_strip)
            OnboardingChecklistWidget.set_button_primary(
                btn_sync,
                (not videos_in_strip) and (not strip_owns_primary),
            )
            if len(self.next_empty_card.buttons) > 1:
                btn_folder = self.next_empty_card.buttons[1]
                btn_folder.setVisible(True)
                OnboardingChecklistWidget.set_button_primary(btn_folder, False)
        self.next_empty_card.lbl_description.setText(
            empty_description_text(videos_in_strip)
        )

    def load_cached_pixmap_with_error(
        self,
        thumb_file: object,
    ) -> tuple[QPixmap | None, ThumbKey | None, str | None]:
        if not thumb_file:
            return None, None, None
        path = Path(str(thumb_file))
        try:
            st = path.stat()
            resolved = str(path.resolve())
        except OSError:
            return None, None, "Não foi possível ler o arquivo de prévia local."
        key: ThumbKey = (resolved, st.st_mtime_ns, st.st_size)
        cached = self._pixmap_cache.get(key)
        if cached is not None:
            return cached, key, None
        pm = QPixmap(str(path))
        if pm.isNull():
            return None, None, "A imagem da prévia local está corrompida ou ilegível."
        if len(self._pixmap_cache) >= 32:
            self._pixmap_cache.pop(next(iter(self._pixmap_cache)))
        self._pixmap_cache[key] = pm
        return pm, key, None

    def _get_scaled_pixmap(
        self,
        pixmap: QPixmap,
        key: ThumbKey | None,
        width: int,
        height: int,
    ) -> QPixmap:
        if key is None:
            return pixmap.scaled(
                width,
                height,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        scaled_key = (key, width, height)
        cached = self._scaled_thumb_cache.get(scaled_key)
        if cached is not None:
            return cached
        scaled = pixmap.scaled(
            width,
            height,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        if len(self._scaled_thumb_cache) >= 32:
            self._scaled_thumb_cache.pop(next(iter(self._scaled_thumb_cache)))
        self._scaled_thumb_cache[scaled_key] = scaled
        return scaled

    def set_loading_state(self) -> None:
        self.onboarding.setVisible(False)
        self.loading_progress_bar.start("Carregando painel…", cancellable=False)
        self._set_stack_page(self.loading_page)

    def set_error_state(self, message: str) -> None:
        self.onboarding.setVisible(False)
        self.loading_progress_bar.stop()
        detail = message.strip() or "Erro desconhecido ao ler os dados do painel."
        self.next_error_card.set_content(
            "Não foi possível carregar o painel",
            f"Erro ao ler painel: {detail}",
        )
        self.next_error_card.set_meta(
            "Verifique o diagnóstico ou tente atualizar o painel novamente."
        )
        self.next_error_card.set_badge(
            "ATENÇÃO", PALETTE["attention"], PALETTE["attention_bg"]
        )
        self._set_stack_page(self.error_page)

    def set_busy(self, busy: bool) -> None:
        self.onboarding.set_busy(busy)
        if self.next_empty_card.buttons:
            self.next_empty_card.buttons[0].setEnabled(not busy)
        if self.next_error_card.buttons:
            self.next_error_card.buttons[0].setEnabled(not busy)
        if busy:
            for btn in (
                self.btn_watch,
                self.btn_publish,
                self.btn_frame,
                self.btn_discard_framed,
                self.btn_retry_preview,
            ):
                btn.setEnabled(False)

    def set_framing_busy(self, busy: bool) -> None:
        if busy:
            self.framing_progress_bar.start(
                "Atualizando prévia do vídeo enquadrado…", cancellable=False
            )
        else:
            self.framing_progress_bar.stop()

    def _render_empty_view(self, snap: dict, sync_txt: str) -> None:
        self._last_rendered_thumb_key = None
        self.lbl_thumb.setPixmap(QPixmap())
        self.lbl_thumb.setText("Sem vídeo")
        self.lbl_duration.setText("")
        meta = resolve_empty_state_meta(
            snap,
            videos_in_strip=self.onboarding.step_visible("videos"),
            sync_txt=sync_txt,
        )
        fg, bg = badge_colors_for_tray_state(meta["empty_state"])
        update_badge(self.lbl_next_badge, "FILA", fg, bg)
        self.next_empty_card.set_badge("FILA", fg, bg)
        self.lbl_next_title.setText("")
        self.lbl_next_account.setText(meta["account_txt"])
        self.lbl_next_pos.setText("")
        self.lbl_media_status.setText("Sem arquivo para validar")
        self.lbl_media_status.setStyleSheet(
            f"font-weight: 700; color: {PALETTE['text_secondary']};"
        )
        self.lbl_media_detail.setText("")
        self.next_empty_card.set_content(meta["empty_msg"], meta["description"])
        self.next_empty_card.set_meta(meta["meta"])
        for btn in (self.btn_watch, self.btn_frame, self.btn_publish):
            btn.setEnabled(False)
        for w in (
            self.btn_discard_framed,
            self.framed_active_row,
            self.preview_error_box,
            self.lbl_framed_active,
        ):
            w.setVisible(False)
        self.lbl_thumb.setVisible(True)
        self.lbl_confirm_hint.setText(
            "Publicação indisponível: não há vídeo elegível na fila."
        )
        self._set_stack_page(self.empty_page)

    def _render_thumbnail(
        self,
        snap: dict,
        *,
        current_thumb: QPixmap | None,
        framed_thumb: QPixmap | None,
        active_framed_copy: FramedCopyResult | None,
        busy: bool,
        framing_busy: bool,
        current_thumb_key: ThumbKey | None,
        framed_thumb_key: ThumbKey | None,
        current_thumb_error: str | None,
        framed_thumb_error: str | None,
    ) -> bool:
        framed_ready = (
            active_framed_copy is not None
            and framed_thumb is not None
            and not framed_thumb.isNull()
        )
        if active_framed_copy is not None:
            active_thumb = framed_thumb if framed_ready else None
            active_thumb_key = framed_thumb_key if framed_ready else None
            thumb_kind = "framed"
        else:
            active_thumb = current_thumb
            active_thumb_key = current_thumb_key
            thumb_kind = "orig"

        render_key = (
            (thumb_kind, active_thumb_key)
            if active_thumb and not active_thumb.isNull()
            else None
        )
        if active_thumb and not active_thumb.isNull():
            self.preview_error_box.setVisible(False)
            self.lbl_thumb.setVisible(True)
            if (
                render_key is None
                or render_key != self._last_rendered_thumb_key
                or self.lbl_thumb.pixmap().isNull()
            ):
                self.lbl_thumb.setPixmap(
                    self._get_scaled_pixmap(active_thumb, active_thumb_key, 216, 384)
                )
                self._last_rendered_thumb_key = render_key
        elif active_framed_copy is not None and framing_busy:
            self._last_rendered_thumb_key = None
            self.preview_error_box.setVisible(False)
            self.lbl_thumb.setVisible(True)
            self.lbl_thumb.setPixmap(QPixmap())
            self.lbl_thumb.setText("Gerando prévia\n9:16…")
        else:
            self._last_rendered_thumb_key = None
            self.lbl_thumb.setPixmap(QPixmap())
            self.lbl_thumb.setVisible(False)
            self.preview_error_box.setVisible(True)
            if active_framed_copy is not None:
                self.lbl_preview_error_title.setText("Prévia 9:16 indisponível")
                self.lbl_preview_error_detail.setText(
                    framed_thumb_error
                    or "Não foi possível carregar a prévia da cópia local 9:16."
                )
                self.btn_retry_preview.setText("Regerar prévia 9:16")
            else:
                self.lbl_preview_error_title.setText("Prévia local indisponível")
                self.lbl_preview_error_detail.setText(
                    current_thumb_error
                    or snap.get("thumb_error")
                    or "Não foi possível gerar a prévia local do vídeo."
                )
                self.btn_retry_preview.setText("Tentar novamente")
            self.btn_retry_preview.setEnabled(not busy and not framing_busy)
            self.btn_preview_diag.setEnabled(not busy)
        return active_framed_copy is not None and not framed_ready and not framing_busy

    def _render_media_status(
        self,
        mc: dict,
        *,
        active_framed_copy: FramedCopyResult | None,
        framed_preview_missing: bool,
        busy: bool,
        framing_busy: bool,
    ) -> bool:
        status_text, color_token, detail_text, media_ready = resolve_media_status(
            mc,
            active_framed_copy=active_framed_copy,
            framed_preview_missing=framed_preview_missing,
        )
        self.lbl_media_status.setText(status_text)
        self.lbl_media_status.setStyleSheet(
            f"font-weight: 700; color: {PALETTE[color_token]};"
        )
        self.lbl_media_detail.setText(detail_text)
        has_framed = active_framed_copy is not None
        if has_framed:
            self.lbl_framed_active.setText(
                "Cópia local pronta para envio confirmado (original intacto)."
            )
            self.btn_discard_framed.setEnabled(not busy and not framing_busy)
        self.lbl_framed_active.setVisible(has_framed)
        self.btn_discard_framed.setVisible(has_framed)
        self.framed_active_row.setVisible(has_framed)
        return media_ready

    def update_view(
        self,
        snap: dict,
        *,
        backend: AppBackend,
        current_thumb: QPixmap | None,
        framed_thumb: QPixmap | None,
        active_framed_copy: FramedCopyResult | None,
        busy: bool,
        framing_busy: bool,
        current_thumb_key: ThumbKey | None = None,
        framed_thumb_key: ThumbKey | None = None,
        current_thumb_error: str | None = None,
        framed_thumb_error: str | None = None,
    ) -> str | None:
        self.loading_progress_bar.stop()
        self.onboarding.setVisible(True)
        sync_txt = format_sync_status(snap.get("last_sync"))
        self.lbl_next_sync.setText(sync_txt)

        subtitle = self.onboarding.update_from_snapshot(
            snap, is_demo=backend.is_demo, busy=busy
        )
        self.sync_primary_buttons()

        cand = snap.get("next_candidate")
        if cand is None:
            self._render_empty_view(snap, sync_txt)
            return subtitle

        self._set_stack_page(self.preview_page)
        framed_preview_missing = self._render_thumbnail(
            snap,
            current_thumb=current_thumb,
            framed_thumb=framed_thumb,
            active_framed_copy=active_framed_copy,
            busy=busy,
            framing_busy=framing_busy,
            current_thumb_key=current_thumb_key,
            framed_thumb_key=framed_thumb_key,
            current_thumb_error=current_thumb_error,
            framed_thumb_error=framed_thumb_error,
        )

        mc = cand["media_check"]
        self.lbl_duration.setText(format_duration_label(mc.get("duration")))
        fg, bg = badge_colors_for_tray_state(snap.get("tray_state", "ready"))
        update_badge(
            self.lbl_next_badge, snap.get("tray_label", "PRÓXIMO").upper(), fg, bg
        )
        self.lbl_next_title.setText(cand["filename"])
        self.lbl_next_account.setText(f"Conta de destino  @{cand['account']}")
        self.lbl_next_pos.setText(
            f"Vídeo {cand['position']} de {cand['total_in_cycle']}  ·  Rodada {cand['cycle_id']}"
        )

        media_ready = self._render_media_status(
            mc,
            active_framed_copy=active_framed_copy,
            framed_preview_missing=framed_preview_missing,
            busy=busy,
            framing_busy=framing_busy,
        )
        can_watch, can_frame, can_publish, confirm_hint = resolve_publish_state(
            snap,
            cand,
            is_demo=backend.is_demo,
            media_ready=media_ready,
            busy=busy,
            framing_busy=framing_busy,
        )
        self.btn_watch.setEnabled(can_watch)
        self.btn_frame.setEnabled(can_frame)
        self.btn_publish.setEnabled(can_publish)
        self.lbl_confirm_hint.setText(confirm_hint)
        return subtitle
