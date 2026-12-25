import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
)

import stories
from stories_app import health
from stories_app.engine import Clock
from stories_app.ui.app import AppBackend, MainWindow
from stories_app.ui.diagnostics_tab import DiagnosticsTab
from stories_app.ui.dialogs import ConfirmPublishDialog
from stories_app.ui.framing_dialog import FramingDialog
from stories_app.ui.theme import APP_QSS

TZ = ZoneInfo("America/Sao_Paulo")


def _probe_vertical_ok() -> dict:
    return {
        "format": {"duration": "10.0", "size": "1048576"},
        "streams": [
            {
                "codec_type": "video",
                "codec_name": "h264",
                "width": 1080,
                "height": 1920,
            },
            {"codec_type": "audio", "codec_name": "aac"},
        ],
    }


class UiAccessibilityLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyleSheet(APP_QSS)

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.vdir = self.base / "cache"
        self.wdir = self.base / "work"
        self.tdir = self.base / "thumbs"
        self.vdir.mkdir()
        self.db_path = self.base / "stories.sqlite3"
        self.session_path = self.base / "session.json"
        self.session_path.write_text('{"ok": true}', encoding="utf-8")
        self.fixed_now = datetime(2026, 12, 2, 10, 0, tzinfo=TZ)

        self.long_filename = "viagem de ferias na praia com amigos fim de tarde especial 2026 versao final.mp4"
        (self.vdir / self.long_filename).write_bytes(b"fake-mp4-long-name")

        conn = stories.database(self.db_path)
        stories.sync_files(conn, self.vdir)
        with conn:
            cid = stories.ensure_cycle(conn)
            vid = conn.execute("SELECT id FROM videos ORDER BY id LIMIT 1").fetchone()[
                "id"
            ]
            conn.execute(
                """INSERT INTO attempts(local_day, cycle_id, video_id, status, started_at, error, origin)
                   VALUES(?,?,?,?,?,?,?)""",
                (
                    "2026-12-01",
                    cid,
                    vid,
                    "failed",
                    "2026-12-01T12:00:00+00:00",
                    "Erro de rede antes do envio",
                    "scheduled",
                ),
            )
        conn.close()

        self.sync_calls = 0
        self.backend = AppBackend(
            db_path=self.db_path,
            video_dir=self.vdir,
            work_dir=self.wdir,
            thumb_dir=self.tdir,
            lock_path=self.base / "process.lock",
            session_path=self.session_path,
            clock=Clock(lambda: self.fixed_now),
            drive_sync_fn=self._on_sync,
            uploader=lambda s, t, m: type("S", (), {"pk": "pk-acc-1"})(),
            schedule_inspector=lambda: {
                "supported": True,
                "task_name": "InstagramStoriesPessoal",
                "exists": True,
                "enabled": True,
                "state": "Ready",
                "last_run_at": "2026-12-01 09:00",
                "next_run_at": "2026-12-03 09:00",
                "last_result": 0,
                "timezone_mismatch": True,
                "stale": False,
                "error": None,
            },
            startup_toggle_fn=lambda enabled: enabled,
            is_demo=True,
        )

    def _on_sync(self) -> None:
        self.sync_calls += 1

    def _pump_until(self, cond, timeout_ms: int = 5000) -> None:
        elapsed = 0
        while elapsed < timeout_ms:
            self.app.processEvents()
            if cond():
                return
            QTest.qWait(25)
            elapsed += 25
        self.fail("Timeout aguardando atualização assíncrona da UI")

    def _make_window(self) -> MainWindow:
        win = MainWindow(self.backend, tray_available=False)
        self.addCleanup(win.shutdown_workers)
        self.addCleanup(win.close)
        win.show()
        self._pump_until(lambda: bool(win.snapshot))
        return win

    def test_theme_focus_rules_and_zero_geometry_shift(self) -> None:
        # Stylesheet reserves transparent 2px borders and defines checkbox/radio :focus rules
        self.assertRegex(
            APP_QSS,
            r"QPushButton\s*\{[^}]*border:\s*2px solid transparent;[^}]*padding:\s*6px 14px;",
        )
        self.assertRegex(
            APP_QSS,
            r"QTabBar::tab\s*\{[^}]*border:\s*2px solid transparent;[^}]*padding:\s*5px 14px;",
        )
        self.assertRegex(
            APP_QSS,
            r"QCheckBox,\s*QRadioButton\s*\{[^}]*border:\s*2px solid transparent;",
        )
        self.assertRegex(
            APP_QSS,
            r"QCheckBox:focus,\s*QRadioButton:focus\s*\{[^}]*border:\s*2px solid ",
        )
        self.assertRegex(APP_QSS, r"QSlider\s*\{[^}]*border:\s*2px solid transparent;")
        self.assertRegex(APP_QSS, r"QSlider:focus\s*\{[^}]*border:\s*2px solid ")
        self.assertRegex(
            APP_QSS, r"QSlider::handle:horizontal:focus\s*\{[^}]*border:\s*2px solid "
        )
        self.assertRegex(
            APP_QSS,
            r"QPushButton#PrimaryButton:focus,\s*QPushButton#PrimaryButton:focus:hover\s*\{[^}]*border:\s*2px solid ",
        )

        with (
            patch.object(stories, "media_probe", return_value=_probe_vertical_ok()),
            patch.object(
                stories, "make_thumbnail", side_effect=lambda p, output_path=None: p
            ),
        ):
            win = self._make_window()
            win.resize(760, 560)
            self.app.processEvents()

            for widget in (
                win.header.btn_pause,
                win.header.btn_sync,
                win.next_tab.btn_publish,
                win.footer.chk_startup,
            ):
                before = widget.size()
                widget.setFocus(Qt.FocusReason.TabFocusReason)
                self.app.processEvents()
                after = widget.size()
                self.assertEqual(
                    before, after, f"Geometry shifted on focus for {widget}"
                )

            tab_bar = win.tabs.tabBar()
            tab_before = tab_bar.tabRect(0)
            tab_bar.setFocus(Qt.FocusReason.TabFocusReason)
            self.app.processEvents()
            tab_after = tab_bar.tabRect(0)
            self.assertEqual(tab_before, tab_after)

        # QRadioButton inside FramingDialog also has zero geometry shift on focus
        fdlg = FramingDialog(
            self.vdir / self.long_filename,
            self.long_filename,
            "a" * 64,
            {"width": 1280, "height": 720, "orientation": "horizontal"},
            QPixmap(160, 90),
            out_dir=self.wdir / "framed",
        )
        self.addCleanup(fdlg.close)
        fdlg.show()
        self.app.processEvents()
        for rb in (fdlg.rb_fit, fdlg.rb_fill):
            before = rb.size()
            rb.setFocus(Qt.FocusReason.TabFocusReason)
            self.app.processEvents()
            self.assertEqual(before, rb.size())

        # Enabled QSlider inside FramingDialog also has zero geometry shift on focus
        fdlg.rb_fill.setChecked(True)
        self.app.processEvents()
        slider_before = fdlg.offset_slider.size()
        fdlg.offset_slider.setFocus(Qt.FocusReason.TabFocusReason)
        self.app.processEvents()
        self.assertEqual(slider_before, fdlg.offset_slider.size())

    def test_mainwindow_wrapping_and_footer_at_min_size(self) -> None:
        with (
            patch.object(stories, "media_probe", return_value=_probe_vertical_ok()),
            patch.object(
                stories, "make_thumbnail", side_effect=lambda p, output_path=None: p
            ),
        ):
            win = self._make_window()
            win.resize(760, 560)
            self.app.processEvents()

            self.assertTrue(win.header.lbl_title.wordWrap())
            self.assertTrue(win.header.lbl_subtitle.wordWrap())
            self.assertEqual(
                win.header.lbl_subtitle.sizePolicy().horizontalPolicy(),
                QSizePolicy.Policy.Ignored,
            )
            self.assertEqual(win.footer.minimumHeight(), 0)
            self.assertTrue(win.footer.lbl_schedule.wordWrap())
            self.assertEqual(
                win.footer.lbl_schedule.sizePolicy().horizontalPolicy(),
                QSizePolicy.Policy.Ignored,
            )

            # Queue card filename label wraps with flexible horizontal policy
            win.show_tab("queue")
            self.app.processEvents()
            queue_labels = [
                lbl
                for lbl in win.queue_tab.findChildren(QLabel)
                if self.long_filename in lbl.text()
            ]
            self.assertTrue(queue_labels)
            for lbl in queue_labels:
                self.assertTrue(lbl.wordWrap())
                self.assertEqual(
                    lbl.sizePolicy().horizontalPolicy(), QSizePolicy.Policy.Ignored
                )

            # History card filename wraps on its own row and retry button uses updated copy
            win.show_tab("history")
            self.app.processEvents()
            hist_labels = [
                lbl
                for lbl in win.history_tab.findChildren(QLabel)
                if self.long_filename in lbl.text()
            ]
            self.assertTrue(hist_labels)
            for lbl in hist_labels:
                self.assertTrue(lbl.wordWrap())
                self.assertEqual(
                    lbl.sizePolicy().horizontalPolicy(), QSizePolicy.Policy.Ignored
                )

            retry_buttons = [
                b
                for b in win.history_tab.findChildren(QPushButton)
                if b.text() == "Ir para Próximo (nova confirmação)"
            ]
            self.assertEqual(len(retry_buttons), 1)
            old_buttons = [
                b
                for b in win.history_tab.findChildren(QPushButton)
                if "Prévia" in b.text()
            ]
            self.assertEqual(old_buttons, [])

            retry_buttons[0].click()
            self.app.processEvents()
            self.assertIs(win.tabs.currentWidget(), win.next_tab)

    def test_framing_dialog_scroll_area_and_vertical_radios(self) -> None:
        fdlg = FramingDialog(
            self.vdir / self.long_filename,
            self.long_filename,
            "a" * 64,
            {"width": 1280, "height": 720, "orientation": "horizontal"},
            QPixmap(160, 90),
            out_dir=self.wdir / "framed",
        )
        self.addCleanup(fdlg.close)
        fdlg.resize(720, 520)
        fdlg.show()
        self.app.processEvents()

        self.assertIsInstance(fdlg.right_scroll, QScrollArea)
        self.assertTrue(fdlg.right_scroll.widgetResizable())
        self.assertTrue(fdlg.right_scroll.isAncestorOf(fdlg.rb_fit))
        self.assertTrue(fdlg.right_scroll.isAncestorOf(fdlg.rb_fill))
        self.assertTrue(fdlg.right_scroll.isAncestorOf(fdlg.btn_render))
        self.assertTrue(fdlg.right_scroll.isAncestorOf(fdlg.btn_apply))
        self.assertGreater(fdlg.rb_fill.y(), fdlg.rb_fit.y())
        self.assertTrue(fdlg.offset_label.wordWrap())

    def test_confirm_publish_dialog_wraps_long_filename_within_min_width(self) -> None:
        cand = {
            "filename": self.long_filename,
            "account": "usuario_com_nome_longo_de_teste",
            "position": 1,
            "total_in_cycle": 10,
            "cycle_id": 3,
            "sha256": "b" * 64,
        }
        cdlg = ConfirmPublishDialog(cand, QPixmap(90, 160))
        self.addCleanup(cdlg.close)
        cdlg.show()
        self.app.processEvents()

        meta_labels = [
            lbl
            for lbl in cdlg.findChildren(QLabel)
            if lbl.text().startswith(("Vídeo:", "Conta de destino:", "Posição:"))
        ]
        self.assertEqual(len(meta_labels), 3)
        for lbl in meta_labels:
            self.assertTrue(lbl.wordWrap(), f"Label should wrap: {lbl.text()}")
            self.assertEqual(
                lbl.sizePolicy().horizontalPolicy(), QSizePolicy.Policy.Ignored
            )
        self.assertFalse(cdlg.tech_details.is_expanded())
        self.assertFalse(cdlg.tech_details.content_box.isVisible())
        self.assertIn("SHA-256 original:", cdlg.tech_details.details_text())
        self.assertLessEqual(cdlg.width(), 520)

    def test_shortcuts_and_named_tab_routing(self) -> None:
        # Ensure no hardcoded tabs.setCurrentIndex remains in app.py
        app_src = (
            Path(__file__).resolve().parents[1] / "stories_app" / "ui" / "app.py"
        ).read_text(encoding="utf-8")
        self.assertNotRegex(app_src, r"\btabs\.setCurrentIndex\(")

        with (
            patch.object(stories, "media_probe", return_value=_probe_vertical_ok()),
            patch.object(
                stories, "make_thumbnail", side_effect=lambda p, output_path=None: p
            ),
        ):
            win = self._make_window()

            # Named tab routing covers all 5 tabs + diag alias
            expected = {
                "next": win.next_tab,
                "queue": win.queue_tab,
                "history": win.history_tab,
                "config": win.config_tab,
                "diagnostics": win.diag_tab,
                "diag": win.diag_tab,
            }
            for name, widget in expected.items():
                win.show_tab(name)
                self.assertIs(
                    win.tabs.currentWidget(), widget, f"Failed routing for tab {name}"
                )

            # Shortcuts exist with expected key sequences
            for key in (
                "F5",
                "Ctrl+R",
                "Ctrl+1",
                "Ctrl+2",
                "Ctrl+3",
                "Ctrl+4",
                "Ctrl+5",
                "Ctrl+S",
            ):
                self.assertIn(key, win._shortcuts)
                self.assertEqual(win._shortcuts[key].key(), QKeySequence(key))

            # Tab switching shortcuts
            for key, widget in (
                ("Ctrl+1", win.next_tab),
                ("Ctrl+2", win.queue_tab),
                ("Ctrl+3", win.history_tab),
                ("Ctrl+4", win.config_tab),
                ("Ctrl+5", win.diag_tab),
            ):
                win._shortcuts[key].activated.emit()
                self.assertIs(win.tabs.currentWidget(), widget)

            # Sync shortcuts respect enabled state
            with patch.object(win, "trigger_sync") as mock_sync:
                win.header.btn_sync.setEnabled(True)
                win._shortcuts["F5"].activated.emit()
                win._shortcuts["Ctrl+R"].activated.emit()
                self.assertEqual(mock_sync.call_count, 2)

                win.header.btn_sync.setEnabled(False)
                win._shortcuts["F5"].activated.emit()
                win._shortcuts["Ctrl+R"].activated.emit()
                self.assertEqual(mock_sync.call_count, 2)

            # Ctrl+S saves only on ConfigTab when btn_save is enabled
            with patch.object(win.config_tab, "_save") as mock_save:
                win.show_tab("next")
                win._shortcuts["Ctrl+S"].activated.emit()
                self.assertEqual(mock_save.call_count, 0)

                win.show_tab("config")
                win.config_tab.btn_save.setEnabled(False)
                win._shortcuts["Ctrl+S"].activated.emit()
                self.assertEqual(mock_save.call_count, 0)

                win.config_tab.btn_save.setEnabled(True)
                win._shortcuts["Ctrl+S"].activated.emit()
                self.assertEqual(mock_save.call_count, 1)

    def test_history_buddies_and_accessible_names(self) -> None:
        with (
            patch.object(stories, "media_probe", return_value=_probe_vertical_ok()),
            patch.object(
                stories, "make_thumbnail", side_effect=lambda p, output_path=None: p
            ),
        ):
            win = self._make_window()
            self.assertIs(
                win.history_tab.lbl_status_filter.buddy(), win.history_tab.cmb_status
            )
            self.assertIs(
                win.history_tab.lbl_date_filter.buddy(),
                win.history_tab.date_filter_edit,
            )

            controls = [
                win.history_tab.cmb_status,
                win.history_tab.chk_date_filter,
                win.history_tab.date_filter_edit,
                win.history_tab.btn_clear_filters,
                win.history_tab.loading_progress,
                win.history_tab.btn_prev_page,
                win.history_tab.lbl_page,
                win.history_tab.btn_next_page,
            ]
            names = [c.accessibleName() for c in controls]
            self.assertTrue(all(names), f"Missing accessibleName in {names}")
            self.assertEqual(
                len(names), len(set(names)), f"Duplicate accessibleName in {names}"
            )

    def test_diagnostics_fix_buttons_have_row_specific_accessible_names(self) -> None:
        svc = self.backend.health_service
        diag = DiagnosticsTab(svc)
        self.addCleanup(diag.close)
        checks = [
            health.CheckResult(
                "bin_ffmpeg",
                "FFmpeg",
                health.FAIL,
                "Ausente",
                "Instale",
                action="install:ffmpeg",
            ),
            health.CheckResult(
                "bin_rclone",
                "rclone",
                health.FAIL,
                "Ausente",
                "Instale",
                action="install:rclone",
            ),
            health.CheckResult(
                "drive",
                "Google Drive",
                health.FAIL,
                "Sem auth",
                "Conecte",
                action="drive_auth",
                tab="config",
            ),
            health.CheckResult(
                "ig_user",
                "Usuário do Instagram",
                health.FAIL,
                "Vazio",
                "Configure",
                tab="config",
            ),
            health.CheckResult(
                "ig_login",
                "Sessão Instagram",
                health.WARN,
                "Expirada",
                "Entre",
                action="login",
            ),
            health.CheckResult(
                "cache",
                "Cache de vídeos",
                health.WARN,
                "Vazio",
                "Atualize",
                action="sync",
            ),
        ]
        buttons: list[QPushButton] = []
        for check in checks:
            buttons.extend(diag._fix_buttons(check))

        names = [b.accessibleName() for b in buttons]
        self.assertTrue(all(names), f"Empty accessibleName found: {names}")
        self.assertEqual(
            len(names), len(set(names)), f"Duplicate accessibleName found: {names}"
        )
        self.assertTrue(any("ffmpeg" in n.lower() for n in names))
        self.assertTrue(any("rclone" in n.lower() for n in names))
        self.assertTrue(any("Usuário do Instagram" in n for n in names))
        self.assertTrue(any("Google Drive" in n for n in names))

    def test_action_banner_dismiss_focus_ring_zero_shift(self) -> None:
        from stories_app.ui.theme import PALETTE
        from stories_app.ui.widgets import ActionBanner

        banner = ActionBanner()
        self.addCleanup(banner.close)
        banner.show_message("Ação concluída.")
        banner.show()
        self.app.processEvents()

        qss = banner.btn_dismiss.styleSheet()
        self.assertIn(":focus", qss)
        self.assertIn(PALETTE["primary"], qss)
        self.assertIn("2px solid transparent", qss)

        before = banner.btn_dismiss.geometry()
        banner.btn_dismiss.setFocus()
        self.app.processEvents()
        after = banner.btn_dismiss.geometry()
        self.assertEqual((before.width(), before.height()), (28, 28))
        self.assertEqual(before, after)

    def test_history_card_buttons_have_unique_attempt_specific_accessible_names(
        self,
    ) -> None:
        from stories_app.ui.history_tab import HistoryTab

        tab = HistoryTab()
        self.addCleanup(tab.close)
        snap = {
            "history": {
                "total": 3,
                "page": 1,
                "page_size": 10,
                "items": [
                    {
                        "id": 11,
                        "filename": "repetido.mp4",
                        "status": "unknown",
                        "status_label": "Incerto",
                        "origin_label": "Agendada",
                        "local_day": "2026-12-01",
                        "observed_hhmm": "09:00",
                    },
                    {
                        "id": 12,
                        "filename": "repetido.mp4",
                        "status": "claimed",
                        "status_label": "Incerto",
                        "origin_label": "Manual",
                        "local_day": "2026-12-02",
                        "observed_hhmm": "10:00",
                    },
                    {
                        "id": 13,
                        "filename": "repetido.mp4",
                        "status": "failed",
                        "status_label": "Falhou",
                        "origin_label": "Agendada",
                        "local_day": "2026-12-03",
                        "observed_hhmm": "09:00",
                        "can_retry_manual": True,
                        "error_code": "media_invalid",
                        "error_message": "Falha temporária",
                    },
                ],
            }
        }
        tab.update_view(snap)
        tab.show()
        self.app.processEvents()

        action_btns = [
            b
            for b in tab.findChildren(QPushButton)
            if b.text()
            in ("Registrar verificação →", "Ir para Próximo (nova confirmação)")
        ]
        self.assertEqual(len(action_btns), 3)
        names = [b.accessibleName() for b in action_btns]
        self.assertTrue(all("repetido.mp4" in n for n in names), names)
        self.assertEqual(
            len(names), len(set(names)), f"Duplicate accessibleName: {names}"
        )
        self.assertTrue(any("registro 11" in n for n in names))
        self.assertTrue(any("registro 12" in n for n in names))
        self.assertTrue(any("registro 13" in n for n in names))

    def test_pause_dialog_locale_buddy_accessible_name_and_long_timezone_wrapping(
        self,
    ) -> None:
        from datetime import datetime
        from zoneinfo import ZoneInfo

        from PySide6.QtCore import QLocale

        from stories_app.ui.dialogs import PauseDialog

        now = datetime(2026, 12, 1, 9, 0, tzinfo=ZoneInfo("America/Sao_Paulo"))
        for tz in ("America/Noronha", "America/Argentina/Buenos_Aires"):
            with self.subTest(tz=tz):
                dlg = PauseDialog(now, "09:00", timezone_name=tz)
                self.addCleanup(dlg.close)
                dlg.show()
                self.app.processEvents()

                self.assertEqual(
                    dlg.date_edit.locale().language(), QLocale.Language.Portuguese
                )
                self.assertEqual(
                    dlg.date_edit.locale().territory(), QLocale.Country.Brazil
                )
                self.assertTrue(dlg.date_edit.accessibleName())
                self.assertIs(dlg.prompt_lbl.buddy(), dlg.date_edit)
                self.assertTrue(dlg.prompt_lbl.wordWrap())
                self.assertTrue(dlg.preview_lbl.wordWrap())
                self.assertEqual(
                    dlg.prompt_lbl.sizePolicy().horizontalPolicy(),
                    QSizePolicy.Policy.Ignored,
                )
                self.assertEqual(
                    dlg.preview_lbl.sizePolicy().horizontalPolicy(),
                    QSizePolicy.Policy.Ignored,
                )
                self.assertLessEqual(dlg.sizeHint().width(), 400)

    def test_history_filter_bar_two_row_fit_and_resolve_dialog_vertical_stack(
        self,
    ) -> None:
        from PySide6.QtWidgets import QFrame

        from stories_app.ui.dialogs import ResolveAttemptDialog

        with (
            patch.object(stories, "media_probe", return_value=_probe_vertical_ok()),
            patch.object(
                stories, "make_thumbnail", side_effect=lambda p, output_path=None: p
            ),
        ):
            win = self._make_window()
            win.resize(760, 600)
            win.show_tab("history")
            self.app.processEvents()

            ht = win.history_tab
            self.assertLessEqual(ht.filter_bar.sizeHint().width(), 740)
            # Filter controls split across two vertical rows
            self.assertGreater(ht.date_filter_edit.y(), ht.cmb_status.y())
            self.assertLessEqual(
                ht.btn_clear_filters.geometry().right(), ht.filter_bar.width()
            )

        rdlg = ResolveAttemptDialog(
            {
                "id": 42,
                "filename": self.long_filename,
                "local_day": "2026-12-01",
                "origin_label": "Agendada",
            }
        )
        self.addCleanup(rdlg.close)
        rdlg.show()
        self.app.processEvents()

        hairlines = [
            f for f in rdlg.findChildren(QFrame) if f.objectName() == "Hairline"
        ]
        self.assertEqual(len(hairlines), 1)
        self.assertLess(rdlg.btn_yes.y(), rdlg.btn_no.y())
        self.assertLess(rdlg.btn_no.y(), hairlines[0].y())
        self.assertLess(hairlines[0].y(), rdlg.btn_close.y())
        self.assertLessEqual(rdlg.width(), 460)
        self.assertEqual(
            rdlg.info_lbl.sizePolicy().horizontalPolicy(), QSizePolicy.Policy.Ignored
        )

    def test_diagnostics_two_tier_row_login_banner_and_two_row_footer_at_min_size(
        self,
    ) -> None:
        with (
            patch.object(stories, "media_probe", return_value=_probe_vertical_ok()),
            patch.object(
                stories, "make_thumbnail", side_effect=lambda p, output_path=None: p
            ),
        ):
            win = self._make_window()
            win.resize(760, 560)
            self.app.processEvents()

            # FooterBar uses two vertical rows when timezone_mismatch=True and btn_register_task is visible
            win.footer.update_from_snapshot(
                {
                    "schedule": {
                        "supported": True,
                        "exists": True,
                        "enabled": False,
                        "last_run_at": "2026-12-01 09:00",
                        "next_run_at": "2026-12-03 09:00",
                        "timezone_mismatch": True,
                        "start_with_windows": False,
                    }
                }
            )
            self.app.processEvents()
            self.assertTrue(win.footer.btn_register_task.isVisible())
            self.assertGreater(
                win.footer.btn_register_task.y(), win.footer.lbl_schedule.y()
            )
            self.assertLessEqual(
                win.footer.btn_register_task.geometry().right(), win.footer.width()
            )
            self.assertLessEqual(
                win.footer.chk_startup.geometry().right(), win.footer.width()
            )

            # ConfirmPublishDialog PrimaryButton focus has zero geometry shift
            cand = {
                "filename": self.long_filename,
                "account": "conta_demo",
                "position": 1,
                "total_in_cycle": 1,
                "cycle_id": 1,
                "sha256": "b" * 64,
            }
            cdlg = ConfirmPublishDialog(cand, QPixmap(90, 160))
            self.addCleanup(cdlg.close)
            cdlg.show()
            self.app.processEvents()
            before = cdlg.btn_confirm.size()
            cdlg.btn_confirm.setFocus(Qt.FocusReason.TabFocusReason)
            self.app.processEvents()
            self.assertEqual(before, cdlg.btn_confirm.size())

            # DiagnosticsTab 3-button row stacks buttons cleanly under wrapped text
            win.show_tab("diagnostics")
            diag: DiagnosticsTab = win.diag_tab
            diag.wait()
            row_item = health.CheckResult(
                "ig_login",
                "Login no Instagram com título longo para testar quebra de linha",
                health.FAIL,
                "Não foi possível autenticar com a sessão atual no dispositivo.",
                "Revise a senha em Configuração ou tente entrar novamente pelo botão abaixo.",
                tab="config",
                action="login",
                technical_detail="HTTP 401 unauthorized (trace id 12345)",
            )
            diag._show_results([row_item])
            self.app.processEvents()
            row_widget = diag._row_widgets["ig_login"]
            row_buttons = row_widget.findChildren(QPushButton)
            self.assertEqual(len(row_buttons), 3)
            row_labels = [
                lbl
                for lbl in row_widget.findChildren(QLabel)
                if "Login no Instagram" in lbl.text()
            ]
            self.assertTrue(row_labels)
            title_lbl = row_labels[0]
            self.assertEqual(
                title_lbl.sizePolicy().horizontalPolicy(), QSizePolicy.Policy.Ignored
            )
            from PySide6.QtCore import QPoint

            title_y = title_lbl.mapTo(row_widget, QPoint(0, 0)).y()
            for btn in row_buttons:
                btn_top = btn.mapTo(row_widget, QPoint(0, 0)).y()
                btn_right = btn.mapTo(row_widget, QPoint(btn.width(), 0)).x()
                self.assertGreater(btn_top, title_y)
                self.assertLessEqual(btn_right, row_widget.width())

            # _merge_login failure surfaces dismissible banner with Entrar button
            diag._merge_login(row_item)
            self.app.processEvents()
            self.assertTrue(diag.login_error_banner.isVisible())
            self.assertEqual(diag.login_error_banner.btn_action.text(), "Entrar")
            self.assertTrue(diag.login_error_banner.btn_action.accessibleName())

            # _merge_login OK hides the banner
            diag._merge_login(
                health.CheckResult(
                    "ig_login", "Login no Instagram", health.OK, "Sessão válida."
                )
            )
            self.app.processEvents()
            self.assertFalse(diag.login_error_banner.isVisible())


if __name__ == "__main__":
    unittest.main()
