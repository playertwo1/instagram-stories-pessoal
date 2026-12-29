"""Aba Histórico: filtros por situação/data, paginação e resolução de tentativas."""

from __future__ import annotations

import copy
from collections.abc import Callable
from datetime import date

from PySide6.QtCore import QDate, QLocale, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateEdit,
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from stories_app.core.publish import MANUAL_POSTED_STORY_PK
from stories_app.ui.theme import PALETTE
from stories_app.ui.widgets import (
    ActionBanner,
    EmptyStateCard,
    TechnicalDetailsDisclosure,
    make_badge,
)

_DATE_FILTER_DEBOUNCE_MS = 250


class HistoryTab(QWidget):
    """Exibe o histórico paginado e filtrável de tentativas de publicação."""

    filters_changed = Signal()
    resolve_requested = Signal(dict)
    goto_next_requested = Signal()
    retry_snapshot_requested = Signal()

    def __init__(
        self, parent: QWidget | None = None, *, initial_date: date | None = None
    ) -> None:
        super().__init__(parent)
        self.page = 1
        self._total_pages = 1
        self._loading = False
        self._busy = False
        self._has_loaded_once = False
        self._initial_error = False
        self._last_history_sig: object = None
        self._history_resolve_buttons: list[QPushButton] = []

        self._date_debounce_timer = QTimer(self)
        self._date_debounce_timer.setSingleShot(True)
        self._date_debounce_timer.setInterval(_DATE_FILTER_DEBOUNCE_MS)
        self._date_debounce_timer.timeout.connect(self._on_date_debounce_timeout)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)

        filter_bar = QFrame()
        filter_bar.setObjectName("Card")
        self.filter_bar = filter_bar
        filters = QVBoxLayout(filter_bar)
        filters.setContentsMargins(12, 8, 12, 8)
        filters.setSpacing(8)
        self.lbl_status_filter = QLabel("Situação:")
        self.cmb_status = QComboBox()
        self.cmb_status.setAccessibleName("Filtrar histórico por situação")
        self.lbl_status_filter.setBuddy(self.cmb_status)
        self.cmb_status.addItem("Todas as situações", "all")
        self.cmb_status.addItem("Publicado", "posted")
        self.cmb_status.addItem("Falhou antes do envio", "failed")
        self.cmb_status.addItem("Resultado incerto", "unknown")
        self.cmb_status.addItem("Em andamento", "claimed")
        self.chk_date_filter = QCheckBox("Filtrar por data")
        self.chk_date_filter.setAccessibleName("Ativar filtro por data no histórico")
        self.lbl_date_filter = QLabel("Data:")
        self.date_filter_edit = QDateEdit()
        self.date_filter_edit.setCalendarPopup(True)
        self.date_filter_edit.setDisplayFormat("dd/MM/yyyy")
        self.date_filter_edit.setLocale(
            QLocale(QLocale.Language.Portuguese, QLocale.Country.Brazil)
        )
        today = initial_date or date.today()
        self.date_filter_edit.setDate(QDate(today.year, today.month, today.day))
        self.date_filter_edit.setEnabled(False)
        self.date_filter_edit.setAccessibleName(
            "Filtrar histórico por data, formato dd/MM/aaaa"
        )
        self.lbl_date_filter.setBuddy(self.date_filter_edit)
        self.date_filter_edit.setMaximumWidth(150)
        self.btn_clear_filters = QPushButton("Limpar filtros")
        self.btn_clear_filters.setAccessibleName("Limpar filtros do histórico")
        self.btn_clear_filters.setEnabled(False)
        row_status = QHBoxLayout()
        row_status.setContentsMargins(0, 0, 0, 0)
        row_status.setSpacing(10)
        row_status.addWidget(self.lbl_status_filter)
        row_status.addWidget(self.cmb_status)
        row_status.addStretch(1)
        row_status.addWidget(self.btn_clear_filters)
        row_date = QHBoxLayout()
        row_date.setContentsMargins(0, 0, 0, 0)
        row_date.setSpacing(10)
        row_date.addWidget(self.chk_date_filter)
        row_date.addWidget(self.lbl_date_filter)
        row_date.addWidget(self.date_filter_edit)
        row_date.addStretch(1)
        filters.addLayout(row_status)
        filters.addLayout(row_date)
        layout.addWidget(filter_bar)

        self.error_banner = ActionBanner(dismissible=True)
        layout.addWidget(self.error_banner)

        self.loading_strip = QWidget()
        loading_layout = QVBoxLayout(self.loading_strip)
        loading_layout.setContentsMargins(2, 0, 2, 0)
        loading_layout.setSpacing(4)
        self.lbl_loading = QLabel("Carregando histórico…")
        self.lbl_loading.setObjectName("Subtle")
        self.loading_progress = QProgressBar()
        self.loading_progress.setRange(0, 100)
        self.loading_progress.setValue(0)
        self.loading_progress.setTextVisible(False)
        self.loading_progress.setFixedHeight(4)
        self.loading_progress.setAccessibleName("Carregando histórico")
        loading_layout.addWidget(self.lbl_loading)
        loading_layout.addWidget(self.loading_progress)
        self.loading_strip.setVisible(False)
        layout.addWidget(self.loading_strip)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        list_widget = QWidget()
        self.history_list_layout = QVBoxLayout(list_widget)
        self.history_list_layout.setSpacing(8)
        self.history_list_layout.addStretch(1)
        scroll.setWidget(list_widget)
        layout.addWidget(scroll, 1)

        pager = QHBoxLayout()
        self.btn_prev_page = QPushButton("← Anterior")
        self.btn_prev_page.setAccessibleName("Página anterior do histórico")
        self.btn_prev_page.setEnabled(False)
        self.lbl_page = QLabel("Página 1")
        self.lbl_page.setObjectName("Muted")
        self.lbl_page.setAccessibleName("Indicador de página do histórico")
        self.btn_next_page = QPushButton("Próxima →")
        self.btn_next_page.setAccessibleName("Próxima página do histórico")
        self.btn_next_page.setEnabled(False)
        pager.addStretch(1)
        pager.addWidget(self.btn_prev_page)
        pager.addWidget(self.lbl_page)
        pager.addWidget(self.btn_next_page)
        layout.addLayout(pager)

        self.btn_clear_filters.clicked.connect(self.clear_filters)
        self.chk_date_filter.toggled.connect(self._on_date_filter_toggled)
        self.date_filter_edit.dateChanged.connect(self._on_date_changed)
        self.cmb_status.currentIndexChanged.connect(self._reset_page_and_emit)
        self.btn_prev_page.clicked.connect(self._prev_page)
        self.btn_next_page.clicked.connect(self._next_page)
        self._sync_controls_enabled()

    def status_filter(self) -> str:
        return str(self.cmb_status.currentData() or "all")

    def date_filter(self) -> str:
        if not self.chk_date_filter.isChecked():
            return ""
        qd = self.date_filter_edit.date()
        return date(qd.year(), qd.month(), qd.day()).isoformat()

    def has_active_filters(self) -> bool:
        return self.status_filter() != "all" or self.chk_date_filter.isChecked()

    def is_loading(self) -> bool:
        return self._loading

    def stop_timers(self) -> None:
        self._date_debounce_timer.stop()

    def _sync_controls_enabled(self) -> None:
        controls_enabled = not (self._loading or self._initial_error)
        self.cmb_status.setEnabled(controls_enabled)
        self.chk_date_filter.setEnabled(controls_enabled)
        self.date_filter_edit.setEnabled(
            controls_enabled and self.chk_date_filter.isChecked()
        )
        self.btn_clear_filters.setEnabled(
            controls_enabled and self.has_active_filters()
        )
        self.btn_prev_page.setEnabled(controls_enabled and self.page > 1)
        self.btn_next_page.setEnabled(
            controls_enabled and self.page < self._total_pages
        )
        resolve_enabled = not (self._busy or self._loading)
        for btn in self._history_resolve_buttons:
            btn.setEnabled(resolve_enabled)

    def show_error(
        self, message: str, *, on_retry: Callable[[], object] | None = None
    ) -> None:
        self.error_banner.show_message(
            message,
            tone="attention",
            action_text="Tentar novamente" if on_retry is not None else None,
            on_action=on_retry,
        )

    def clear_error(self) -> None:
        self.error_banner.hide_banner()

    def _clear_history_cards(self) -> None:
        self._history_resolve_buttons.clear()
        while self.history_list_layout.count() > 1:
            item = self.history_list_layout.takeAt(0)
            w = item.widget() if item is not None else None
            if w is not None:
                w.deleteLater()

    def set_initial_loading_state(self) -> None:
        if self._has_loaded_once:
            return
        self._initial_error = False
        self.clear_error()
        self._last_history_sig = None
        self._clear_history_cards()
        card = EmptyStateCard(
            "Carregando histórico…",
            "Lendo o registro de tentativas de publicação.",
        )
        self.history_list_layout.insertWidget(0, card)
        self.set_loading(True)

    def set_initial_error_state(self, message: str) -> None:
        if self._has_loaded_once:
            return
        self._initial_error = True
        self.clear_error()
        self.set_loading(False)
        self._last_history_sig = None
        self._clear_history_cards()
        detail = message.strip() or "Erro desconhecido ao ler os dados do painel."
        card = EmptyStateCard(
            "Não foi possível carregar o histórico",
            f"Erro ao ler painel: {detail}",
            actions=[("Tentar novamente", self.retry_snapshot_requested.emit, True)],
        )
        self.history_list_layout.insertWidget(0, card)

    def set_loading(self, loading: bool) -> None:
        self._loading = bool(loading)
        if self._loading:
            self.loading_progress.setRange(0, 0)
            self.loading_strip.setVisible(True)
        else:
            self.loading_strip.setVisible(False)
            self.loading_progress.setRange(0, 100)
            self.loading_progress.setValue(0)
        self._sync_controls_enabled()

    def _on_date_filter_toggled(self, checked: bool) -> None:
        self._date_debounce_timer.stop()
        self._sync_controls_enabled()
        self._reset_page_and_emit()

    def _on_date_changed(self, _qdate: QDate) -> None:
        if self.chk_date_filter.isChecked():
            self._date_debounce_timer.start()
        else:
            self._date_debounce_timer.stop()

    def _on_date_debounce_timeout(self) -> None:
        if self.chk_date_filter.isChecked():
            self._reset_page_and_emit()

    def clear_filters(self) -> None:
        self._date_debounce_timer.stop()
        self.cmb_status.blockSignals(True)
        self.cmb_status.setCurrentIndex(0)
        self.cmb_status.blockSignals(False)
        self.chk_date_filter.blockSignals(True)
        self.chk_date_filter.setChecked(False)
        self.chk_date_filter.blockSignals(False)
        self.page = 1
        self._sync_controls_enabled()
        self.filters_changed.emit()

    def _reset_page_and_emit(self) -> None:
        self._date_debounce_timer.stop()
        self.page = 1
        self._sync_controls_enabled()
        self.filters_changed.emit()

    def set_busy(self, busy: bool) -> None:
        self._busy = bool(busy)
        resolve_enabled = not (self._busy or self._loading)
        for btn in self._history_resolve_buttons:
            btn.setEnabled(resolve_enabled)

    def _prev_page(self) -> None:
        if self.page > 1:
            self.page -= 1
            self.filters_changed.emit()

    def _next_page(self) -> None:
        self.page += 1
        self.filters_changed.emit()

    def update_view(self, snap: dict, *, busy: bool = False) -> None:
        self._busy = bool(busy)
        self._has_loaded_once = True
        self._initial_error = False
        if self._loading:
            self.set_loading(False)
        hist = snap.get("history") or {}
        items = hist.get("items") or []
        has_filter = self.status_filter() != "all" or bool(self.date_filter())
        total = int(hist.get("total") or 0)
        psize = max(1, int(hist.get("page_size") or 10))
        self._total_pages = max(1, (total + psize - 1) // psize)
        raw_page = hist.get("page")
        if raw_page is not None:
            self.page = max(1, min(self._total_pages, int(raw_page)))
        else:
            self.page = max(1, min(self._total_pages, self.page))
        history_sig = (items, total, psize, self.page, has_filter)
        if history_sig == self._last_history_sig:
            self._sync_controls_enabled()
            return
        self._last_history_sig = copy.deepcopy(history_sig)
        self._history_resolve_buttons.clear()

        # Remove todos widgets exceto o stretch final
        while self.history_list_layout.count() > 1:
            item = self.history_list_layout.takeAt(0)
            w = item.widget() if item is not None else None
            if w is not None:
                w.deleteLater()

        if not items:
            if has_filter:
                empty_card = EmptyStateCard(
                    "Nenhuma tentativa encontrada para este filtro.",
                    "Ajuste a situação ou a data selecionada, ou limpe os filtros para ver todo o histórico.",
                    actions=[("Limpar filtros", self.clear_filters, False)],
                )
            else:
                empty_card = EmptyStateCard(
                    "Nenhuma tentativa registrada ainda.",
                    "Quando um Story for publicado ou tentado, o histórico aparecerá aqui.",
                )
            self.history_list_layout.insertWidget(0, empty_card)
        for row_idx, item in enumerate(items):
            card = QFrame()
            card.setObjectName("CardAlt")
            lay = QVBoxLayout(card)
            top = QHBoxLayout()
            st = item["status"]
            if st == "posted":
                fg, bg = PALETTE["success"], PALETTE["success_bg"]
            elif st in ("unknown", "claimed"):
                fg, bg = PALETTE["attention"], PALETTE["attention_bg"]
            elif st == "failed":
                fg, bg = PALETTE["danger"], PALETTE["danger_bg"]
            else:
                fg, bg = PALETTE["text_secondary"], PALETTE["surface"]
            top.addWidget(make_badge(item["status_label"], fg, bg))
            top.addStretch(1)
            ts_lbl = QLabel(
                f"{item['origin_label']} · {item.get('observed_at_local') or item.get('started_at_local') or item['local_day']}"
            )
            ts_lbl.setObjectName("Muted")
            ts_lbl.setWordWrap(True)
            top.addWidget(ts_lbl)
            lay.addLayout(top)

            fname_lbl = QLabel(item["filename"])
            fname_lbl.setStyleSheet("font-weight: 600;")
            fname_lbl.setWordWrap(True)
            fname_lbl.setSizePolicy(
                QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
            )
            lay.addWidget(fname_lbl)

            if item.get("error_message"):
                err_lbl = QLabel(item["error_message"])
                err_lbl.setObjectName("Muted")
                err_lbl.setWordWrap(True)
                lay.addWidget(err_lbl)
            elif st == "posted":
                is_manual_confirmed = item.get("story_pk") == MANUAL_POSTED_STORY_PK
                posted_lbl = QLabel(
                    "Confirmado manualmente"
                    if is_manual_confirmed
                    else "Publicado no Instagram"
                )
                posted_lbl.setObjectName("Muted")
                posted_lbl.setWordWrap(True)
                lay.addWidget(posted_lbl)

            if st in ("unknown", "claimed"):
                btn_res = QPushButton("Registrar verificação →")
                btn_res.setObjectName("PrimaryButton")
                btn_res.setAccessibleName(
                    f"Registrar verificação de {item['filename']} (registro {item['id']})"
                )
                btn_res.setEnabled(not (self._busy or self._loading))
                btn_res.clicked.connect(
                    lambda _=False, att=item: self.resolve_requested.emit(att)
                )
                self._history_resolve_buttons.append(btn_res)
                lay.addWidget(btn_res, 0, Qt.AlignmentFlag.AlignLeft)
            elif item.get("can_retry_manual"):
                btn_retry = QPushButton("Ir para Próximo (nova confirmação)")
                btn_retry.setAccessibleName(
                    f"Ir para Próximo para {item['filename']} (registro {item['id']})"
                )
                btn_retry.clicked.connect(self.goto_next_requested.emit)
                lay.addWidget(btn_retry, 0, Qt.AlignmentFlag.AlignLeft)

            tech_parts = [f"Registro {item['id']}"]
            if item.get("framing_mode"):
                fmode = "Encaixar" if item["framing_mode"] == "fit" else "Preencher"
                tech_parts.append(f"Cópia local 9:16 aplicada ({fmode})")
            if item.get("story_pk"):
                if item["story_pk"] == MANUAL_POSTED_STORY_PK:
                    tech_parts.append("Confirmação manual registrada")
                else:
                    tech_parts.append(f"Story ID: {item['story_pk']}")
            lay.addWidget(
                TechnicalDetailsDisclosure(
                    " · ".join(tech_parts),
                    align_right=True,
                    accessible_name=f"Detalhes técnicos de {item['filename']}",
                )
            )

            self.history_list_layout.insertWidget(row_idx, card)

        self.lbl_page.setText(
            f"Página {self.page} de {self._total_pages} ({total} itens)"
        )
        self._sync_controls_enabled()
