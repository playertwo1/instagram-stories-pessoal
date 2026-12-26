"""Aba Fila: ordem da rodada atual, indisponíveis e próximos vídeos."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Signal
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

from stories_app.ui.theme import PALETTE
from stories_app.ui.widgets import (
    ActionBanner,
    AsyncProgressBar,
    EmptyStateCard,
    make_badge,
    update_badge,
)

_RemainingRecord = tuple[
    QFrame,
    QLabel,
    QLabel,
    QLabel,
    QPushButton,
    tuple[int, str, bool, bool],
]
_UnavailState = tuple[int, str, str, bool, bool]
_UnavailRecord = tuple[QFrame, QLabel, QLabel, _UnavailState]


def _unavailable_cause(
    status: str, active: bool, file_exists: bool
) -> tuple[str, str, str]:
    if status == "skipped":
        return (
            "Pulado nesta rodada",
            PALETTE["text_secondary"],
            PALETTE["surface_alt"],
        )
    if not file_exists:
        return ("Removido da pasta", PALETTE["attention"], PALETTE["attention_bg"])
    if not active:
        return ("Inativo", PALETTE["text_secondary"], PALETTE["surface_alt"])
    return ("Indisponível", PALETTE["text_secondary"], PALETTE["surface_alt"])


class QueueTab(QWidget):
    """Exibe a fila da rodada atual sem reordenação."""

    sync_requested = Signal()
    open_video_folder_requested = Signal()
    retry_snapshot_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._last_queue_header_sig: object = None
        self._last_queue_list_sig: object = None
        self._queue_sync_buttons: list[QPushButton] = []
        self._remaining_widgets: dict[object, _RemainingRecord] = {}
        self._unavail_widgets: dict[object, _UnavailRecord] = {}
        self._pending_widgets: dict[object, tuple[QLabel, str]] = {}
        self._unavail_hdr: QLabel | None = None
        self._pending_hdr: QLabel | None = None
        self._empty_card: EmptyStateCard | None = None
        self._loading_progress_bar: AsyncProgressBar | None = None
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        self._scroll_container = QWidget()
        self.queue_layout = QVBoxLayout(self._scroll_container)
        self.queue_layout.setContentsMargins(14, 14, 14, 14)
        self.queue_layout.setSpacing(10)

        toolbar = QHBoxLayout()
        toolbar.setContentsMargins(0, 0, 0, 0)
        toolbar.setSpacing(10)
        self.lbl_queue_header = QLabel("Ordem da rodada, sem reordenar.")
        self.lbl_queue_header.setObjectName("Muted")
        self.lbl_queue_header.setWordWrap(True)
        self.lbl_queue_header.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.btn_open_folder = QPushButton("Abrir pasta de vídeos")
        self.btn_open_folder.setAccessibleName("Abrir pasta local de vídeos")
        self.btn_open_folder.clicked.connect(self.open_video_folder_requested.emit)
        toolbar.addWidget(self.lbl_queue_header, 1)
        toolbar.addWidget(self.btn_open_folder)
        self.queue_layout.addLayout(toolbar)

        self.missing_banner = ActionBanner()
        self.queue_layout.addWidget(self.missing_banner)

        self.queue_list_container = QVBoxLayout()
        self.queue_layout.addLayout(self.queue_list_container)
        self.queue_layout.addStretch(1)

        scroll.setWidget(self._scroll_container)
        root.addWidget(scroll)
        self.set_loading_state()

    def _clear_queue_widgets(self) -> None:
        if self._loading_progress_bar is not None:
            self._loading_progress_bar.stop()
            self._loading_progress_bar = None
        self._remaining_widgets.clear()
        self._unavail_widgets.clear()
        self._pending_widgets.clear()
        self._unavail_hdr = None
        self._pending_hdr = None
        self._empty_card = None
        self._queue_sync_buttons.clear()
        self._last_queue_header_sig = None
        self._last_queue_list_sig = None
        self.missing_banner.hide_banner()
        while self.queue_list_container.count():
            item = self.queue_list_container.takeAt(0)
            w = item.widget() if item is not None else None
            if w is not None:
                w.setParent(None)
                w.deleteLater()

    def set_loading_state(self) -> None:
        self._clear_queue_widgets()
        self.lbl_queue_header.setText("Carregando fila…")
        card = QFrame()
        card.setObjectName("Card")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(20, 20, 20, 20)
        lay.setSpacing(8)
        title = QLabel("Carregando fila…")
        title.setObjectName("SectionTitle")
        desc = QLabel("Lendo os vídeos e a ordem da rodada atual.")
        desc.setObjectName("Muted")
        desc.setWordWrap(True)
        bar = AsyncProgressBar()
        bar.start("Carregando fila…", cancellable=False)
        self._loading_progress_bar = bar
        lay.addWidget(title)
        lay.addWidget(desc)
        lay.addWidget(bar)
        self.queue_list_container.addWidget(card)

    def set_error_state(self, message: str) -> None:
        self._clear_queue_widgets()
        self.lbl_queue_header.setText("Não foi possível carregar a fila.")
        detail = message.strip() or "Erro desconhecido ao ler os dados do painel."
        card = EmptyStateCard(
            "Não foi possível carregar a fila",
            f"Erro ao ler painel: {detail}",
            actions=[("Tentar novamente", self.retry_snapshot_requested.emit, True)],
        )
        self.queue_list_container.addWidget(card)
        if card.buttons:
            self._queue_sync_buttons.append(card.buttons[0])

    def set_busy(self, busy: bool) -> None:
        for btn in self._queue_sync_buttons:
            btn.setEnabled(not busy)
        self.missing_banner.btn_action.setEnabled(not busy)

    @staticmethod
    def _make_item_key(
        item: dict,
        seen: dict[object, int],
        *,
        fallback_pos: int | None = None,
    ) -> object:
        vid = item.get("video_id")
        base: object = (
            ("id", vid)
            if vid is not None
            else (
                "fb",
                fallback_pos if fallback_pos is not None else item.get("position"),
                item["filename"],
            )
        )
        occ = seen.get(base, 0)
        seen[base] = occ + 1
        return base if occ == 0 else (base, occ)

    @staticmethod
    def _style_remaining_card(
        pos_lbl: QLabel,
        name_lbl: QLabel,
        status_lbl: QLabel,
        btn_folder: QPushButton,
        *,
        position: int,
        filename: str,
        file_exists: bool,
        is_first: bool,
        prev_state: tuple[int, str, bool, bool] | None,
    ) -> tuple[int, str, bool, bool]:
        new_state = (position, filename, file_exists, is_first)
        if prev_state == new_state:
            return new_state
        if prev_state is None or prev_state[0] != position:
            pos_lbl.setText(f"{position:02d}")
        if prev_state is None or prev_state[3] != is_first:
            pos_lbl.setStyleSheet(
                f"font-weight: 700; color: {PALETTE['primary'] if is_first else PALETTE['text_secondary']};"
            )
        if prev_state is None or prev_state[1] != filename:
            name_lbl.setText(filename)
        if (
            prev_state is None
            or prev_state[2] != file_exists
            or prev_state[3] != is_first
        ):
            if not file_exists:
                status_lbl.setObjectName("")
                update_badge(
                    status_lbl,
                    "Arquivo ausente",
                    PALETTE["attention"],
                    PALETTE["attention_bg"],
                )
                btn_folder.setVisible(True)
            else:
                status_lbl.setObjectName("Muted")
                status_lbl.setStyleSheet("")
                status_lbl.setText("Próximo" if is_first else "No cache")
                btn_folder.setVisible(False)
        return new_state

    @classmethod
    def _create_remaining_card(
        cls,
        *,
        position: int,
        filename: str,
        file_exists: bool,
        is_first: bool,
        on_open_folder: Callable[[], object],
    ) -> _RemainingRecord:
        card = QFrame()
        card.setObjectName("CardAlt")
        lay = QHBoxLayout(card)
        pos_lbl = QLabel()
        name_lbl = QLabel()
        name_lbl.setWordWrap(True)
        name_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        status_lbl = make_badge(
            "Arquivo ausente", PALETTE["attention"], PALETTE["attention_bg"]
        )
        btn_folder = QPushButton("Abrir pasta")
        btn_folder.setAccessibleName(f"Abrir pasta de vídeos para {filename}")
        btn_folder.clicked.connect(lambda _=False: on_open_folder())
        lay.addWidget(pos_lbl)
        lay.addWidget(name_lbl, 1)
        lay.addWidget(status_lbl)
        lay.addWidget(btn_folder)
        state = cls._style_remaining_card(
            pos_lbl,
            name_lbl,
            status_lbl,
            btn_folder,
            position=position,
            filename=filename,
            file_exists=file_exists,
            is_first=is_first,
            prev_state=None,
        )
        return (card, pos_lbl, name_lbl, status_lbl, btn_folder, state)

    @staticmethod
    def _create_unavail_row(state: _UnavailState) -> _UnavailRecord:
        pos, fname, status, active, file_exists = state
        row = QFrame()
        row.setObjectName("Row")
        lay = QHBoxLayout(row)
        lay.setContentsMargins(6, 2, 6, 2)
        lay.setSpacing(8)
        text_lbl = QLabel(f"{pos:02d} · {fname}")
        text_lbl.setObjectName("Muted")
        text_lbl.setWordWrap(True)
        text_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        cause_text, fg, bg = _unavailable_cause(status, active, file_exists)
        badge_lbl = make_badge(cause_text, fg, bg)
        lay.addWidget(text_lbl, 1)
        lay.addWidget(badge_lbl)
        return (row, text_lbl, badge_lbl, state)

    @staticmethod
    def _update_unavail_row(
        rec: _UnavailRecord, state: _UnavailState
    ) -> _UnavailRecord:
        row, text_lbl, badge_lbl, prev = rec
        if prev == state:
            return rec
        pos, fname, status, active, file_exists = state
        text_lbl.setText(f"{pos:02d} · {fname}")
        cause_text, fg, bg = _unavailable_cause(status, active, file_exists)
        update_badge(badge_lbl, cause_text, fg, bg)
        return (row, text_lbl, badge_lbl, state)

    @staticmethod
    def _create_muted_row(text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setObjectName("Muted")
        lbl.setWordWrap(True)
        lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        return lbl

    def update_view(
        self,
        snap: dict,
        *,
        busy: bool = False,
    ) -> None:
        if self._loading_progress_bar is not None:
            self._loading_progress_bar.stop()
            self._loading_progress_bar = None
        q = snap.get("queue") or {}
        cyc = snap.get("cycle")
        sync_info = snap.get("last_sync") or {}
        cyc_sig = (
            (cyc.get("id"), cyc.get("remaining"), cyc.get("completed"))
            if isinstance(cyc, dict)
            else None
        )
        empty_msg = q.get("empty_message")
        header_sig = (
            cyc_sig,
            sync_info.get("last_success_local"),
            bool(sync_info.get("stale")),
            empty_msg,
        )
        if header_sig != self._last_queue_header_sig:
            self._last_queue_header_sig = header_sig
            sync_txt = f"Última atualização: {sync_info.get('last_success_local') or 'não registrada'}"
            if sync_info.get("stale"):
                sync_txt += " (dados em cache — última tentativa falhou)"
            if cyc:
                self.lbl_queue_header.setText(
                    f"Rodada {cyc['id']} · {cyc['remaining']} restante(s) · {cyc['completed']} publicado(s). {sync_txt}"
                )
            else:
                self.lbl_queue_header.setText(
                    f"{empty_msg or 'Sem rodada ativa'}. {sync_txt}"
                )

        remaining = q.get("remaining") or []
        unavail = q.get("unavailable") or []
        pending = q.get("pending_next_cycle") or []
        remaining_sig = tuple(
            (
                item.get("video_id"),
                item["position"],
                item["filename"],
                bool(item["file_exists"]),
            )
            for item in remaining
        )
        unavail_sig = tuple(
            (
                item.get("video_id"),
                item["position"],
                item["filename"],
                str(item.get("status") or ""),
                bool(item.get("active", True)),
                bool(item.get("file_exists", True)),
            )
            for item in unavail
        )
        pending_sig = tuple(
            (item.get("video_id"), item["filename"]) for item in pending
        )
        queue_list_sig = (remaining_sig, unavail_sig, pending_sig, empty_msg)
        if queue_list_sig == self._last_queue_list_sig:
            self.set_busy(busy)
            return
        self._last_queue_list_sig = queue_list_sig

        missing_count = sum(1 for item in remaining if not bool(item["file_exists"]))
        if missing_count:
            plural = (
                "1 vídeo da fila não foi encontrado na pasta local."
                if missing_count == 1
                else f"{missing_count} vídeos da fila não foram encontrados na pasta local."
            )
            self.missing_banner.show_message(
                f"{plural} Restaure os arquivos ou atualize a fila.",
                tone="attention",
                action_text="Atualizar fila",
                on_action=self.sync_requested.emit,
                secondary_text="Abrir pasta de vídeos",
                on_secondary=self.open_video_folder_requested.emit,
            )
            self.missing_banner.btn_action.setEnabled(not busy)
        else:
            self.missing_banner.hide_banner()

        self._scroll_container.setUpdatesEnabled(False)
        try:
            desired_widgets: list[QWidget] = []
            new_remaining: dict[object, _RemainingRecord] = {}
            seen_rem: dict[object, int] = {}
            for idx, item in enumerate(remaining):
                key = self._make_item_key(item, seen_rem)
                is_first = idx == 0
                pos = int(item["position"])
                fname = str(item["filename"])
                exists = bool(item["file_exists"])
                rec = self._remaining_widgets.get(key)
                if rec is None:
                    rec = self._create_remaining_card(
                        position=pos,
                        filename=fname,
                        file_exists=exists,
                        is_first=is_first,
                        on_open_folder=self.open_video_folder_requested.emit,
                    )
                else:
                    card, pos_lbl, name_lbl, status_lbl, btn_folder, prev_state = rec
                    state = self._style_remaining_card(
                        pos_lbl,
                        name_lbl,
                        status_lbl,
                        btn_folder,
                        position=pos,
                        filename=fname,
                        file_exists=exists,
                        is_first=is_first,
                        prev_state=prev_state,
                    )
                    rec = (card, pos_lbl, name_lbl, status_lbl, btn_folder, state)
                new_remaining[key] = rec
                desired_widgets.append(rec[0])

            new_unavail: dict[object, _UnavailRecord] = {}
            if unavail:
                if self._unavail_hdr is None:
                    self._unavail_hdr = QLabel("Indisponíveis nesta rodada:")
                    self._unavail_hdr.setObjectName("SectionTitle")
                desired_widgets.append(self._unavail_hdr)
                seen_unav: dict[object, int] = {}
                for item in unavail:
                    key = self._make_item_key(item, seen_unav)
                    state_u: _UnavailState = (
                        int(item["position"]),
                        str(item["filename"]),
                        str(item.get("status") or ""),
                        bool(item.get("active", True)),
                        bool(item.get("file_exists", True)),
                    )
                    existing_u = self._unavail_widgets.get(key)
                    rec_u = (
                        self._create_unavail_row(state_u)
                        if existing_u is None
                        else self._update_unavail_row(existing_u, state_u)
                    )
                    new_unavail[key] = rec_u
                    desired_widgets.append(rec_u[0])
            else:
                self._unavail_hdr = None

            new_pending: dict[object, tuple[QLabel, str]] = {}
            if pending:
                if self._pending_hdr is None:
                    self._pending_hdr = QLabel("Entram na próxima rodada:")
                    self._pending_hdr.setObjectName("SectionTitle")
                desired_widgets.append(self._pending_hdr)
                seen_pend: dict[object, int] = {}
                for idx, item in enumerate(pending):
                    key = self._make_item_key(item, seen_pend, fallback_pos=idx)
                    fname = str(item["filename"])
                    existing_p = self._pending_widgets.get(key)
                    if existing_p is None:
                        lbl = self._create_muted_row(f"  • {fname}")
                    else:
                        lbl, prev_p = existing_p
                        if prev_p != fname:
                            lbl.setText(f"  • {fname}")
                    new_pending[key] = (lbl, fname)
                    desired_widgets.append(lbl)
            else:
                self._pending_hdr = None

            self._queue_sync_buttons.clear()
            if not remaining and not unavail and not pending:
                if self._empty_card is None:
                    self._empty_card = EmptyStateCard(
                        empty_msg or "Fila vazia",
                        "Adicione vídeos .mp4 na pasta local ou clique em Atualizar fila para montar a fila.",
                        actions=[
                            ("Atualizar fila", self.sync_requested.emit, True),
                            (
                                "Abrir pasta de vídeos",
                                self.open_video_folder_requested.emit,
                                False,
                            ),
                        ],
                    )
                else:
                    self._empty_card.set_content(
                        empty_msg or "Fila vazia",
                        "Adicione vídeos .mp4 na pasta local ou clique em Atualizar fila para montar a fila.",
                    )
                desired_widgets.append(self._empty_card)
                if self._empty_card.buttons:
                    self._empty_card.buttons[0].setEnabled(not busy)
                    self._queue_sync_buttons.append(self._empty_card.buttons[0])
            else:
                self._empty_card = None

            self._remaining_widgets = new_remaining
            self._unavail_widgets = new_unavail
            self._pending_widgets = new_pending

            desired_ids = {id(w) for w in desired_widgets}
            for i in range(self.queue_list_container.count() - 1, -1, -1):
                lay_item = self.queue_list_container.itemAt(i)
                w = lay_item.widget() if lay_item is not None else None
                if w is not None and id(w) not in desired_ids:
                    self.queue_list_container.removeWidget(w)
                    w.setParent(None)
                    w.deleteLater()

            for target_idx, widget in enumerate(desired_widgets):
                cur_item = self.queue_list_container.itemAt(target_idx)
                if cur_item is not None and cur_item.widget() is widget:
                    continue
                self.queue_list_container.insertWidget(target_idx, widget)
        finally:
            self._scroll_container.setUpdatesEnabled(True)
