"""Aba Fila: ordem da rodada atual, indisponíveis e próximos vídeos."""

from __future__ import annotations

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
from stories_app.ui.widgets import EmptyStateCard

_RemainingRecord = tuple[QFrame, QLabel, QLabel, QLabel, tuple[int, str, bool, bool]]


class QueueTab(QWidget):
    """Exibe a fila da rodada atual sem reordenação."""

    sync_requested = Signal()
    open_video_folder_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._last_queue_header_sig: object = None
        self._last_queue_list_sig: object = None
        self._queue_sync_buttons: list[QPushButton] = []
        self._remaining_widgets: dict[object, _RemainingRecord] = {}
        self._unavail_widgets: dict[object, tuple[QLabel, tuple[int, str]]] = {}
        self._pending_widgets: dict[object, tuple[QLabel, str]] = {}
        self._unavail_hdr: QLabel | None = None
        self._pending_hdr: QLabel | None = None
        self._empty_card: EmptyStateCard | None = None
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        self._scroll_container = QWidget()
        self.queue_layout = QVBoxLayout(self._scroll_container)
        self.queue_layout.setContentsMargins(14, 14, 14, 14)
        self.queue_layout.setSpacing(10)

        self.lbl_queue_header = QLabel("Ordem da rodada, sem reordenar.")
        self.lbl_queue_header.setObjectName("Muted")
        self.lbl_queue_header.setWordWrap(True)
        self.queue_layout.addWidget(self.lbl_queue_header)

        self.queue_list_container = QVBoxLayout()
        self.queue_layout.addLayout(self.queue_list_container)
        self.queue_layout.addStretch(1)

        scroll.setWidget(self._scroll_container)
        root.addWidget(scroll)

    @staticmethod
    def _clear_layout(lay: QVBoxLayout) -> None:
        while lay.count():
            item = lay.takeAt(0)
            w = item.widget() if item is not None else None
            if w is not None:
                w.deleteLater()

    def set_busy(self, busy: bool) -> None:
        for btn in self._queue_sync_buttons:
            btn.setEnabled(not busy)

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
            status_lbl.setText(
                "Próximo"
                if is_first
                else ("No cache" if file_exists else "Arquivo ausente")
            )
        return new_state

    @classmethod
    def _create_remaining_card(
        cls,
        *,
        position: int,
        filename: str,
        file_exists: bool,
        is_first: bool,
    ) -> _RemainingRecord:
        card = QFrame()
        card.setObjectName("CardAlt")
        lay = QHBoxLayout(card)
        pos_lbl = QLabel()
        name_lbl = QLabel()
        name_lbl.setWordWrap(True)
        name_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        status_lbl = QLabel()
        status_lbl.setObjectName("Muted")
        lay.addWidget(pos_lbl)
        lay.addWidget(name_lbl, 1)
        lay.addWidget(status_lbl)
        state = cls._style_remaining_card(
            pos_lbl,
            name_lbl,
            status_lbl,
            position=position,
            filename=filename,
            file_exists=file_exists,
            is_first=is_first,
            prev_state=None,
        )
        return (card, pos_lbl, name_lbl, status_lbl, state)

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
            (item.get("video_id"), item["position"], item["filename"])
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
                    )
                else:
                    card, pos_lbl, name_lbl, status_lbl, prev_state = rec
                    state = self._style_remaining_card(
                        pos_lbl,
                        name_lbl,
                        status_lbl,
                        position=pos,
                        filename=fname,
                        file_exists=exists,
                        is_first=is_first,
                        prev_state=prev_state,
                    )
                    rec = (card, pos_lbl, name_lbl, status_lbl, state)
                new_remaining[key] = rec
                desired_widgets.append(rec[0])

            new_unavail: dict[object, tuple[QLabel, tuple[int, str]]] = {}
            if unavail:
                if self._unavail_hdr is None:
                    self._unavail_hdr = QLabel("Indisponíveis nesta rodada:")
                    self._unavail_hdr.setObjectName("SectionTitle")
                desired_widgets.append(self._unavail_hdr)
                seen_unav: dict[object, int] = {}
                for item in unavail:
                    key = self._make_item_key(item, seen_unav)
                    state_u = (int(item["position"]), str(item["filename"]))
                    existing_u = self._unavail_widgets.get(key)
                    if existing_u is None:
                        lbl = self._create_muted_row(
                            f"  {state_u[0]:02d} · {state_u[1]} (indisponível)"
                        )
                    else:
                        lbl, prev_u = existing_u
                        if prev_u != state_u:
                            lbl.setText(
                                f"  {state_u[0]:02d} · {state_u[1]} (indisponível)"
                            )
                    new_unavail[key] = (lbl, state_u)
                    desired_widgets.append(lbl)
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
