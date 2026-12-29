"""Testes headless de política de botão padrão, foco inicial e teclado nos 5 diálogos Qt."""

from __future__ import annotations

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
from PySide6.QtGui import QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox, QPushButton

from stories_app.framing import FramedCopyResult
from stories_app.ui.dialogs import (
    ConfirmPublishDialog,
    PauseDialog,
    ResolveAttemptDialog,
    TwoFactorDialog,
)
from stories_app.ui.framing_dialog import FramingDialog
from stories_app.ui.theme import APP_QSS
from stories_app.ui.widgets import TechnicalDetailsDisclosure

TZ = ZoneInfo("America/Sao_Paulo")


def _sample_candidate() -> dict:
    return {
        "filename": "clip_teste.mp4",
        "account": "conta_teste",
        "position": 1,
        "total_in_cycle": 3,
        "cycle_id": 2,
        "sha256": "a" * 64,
    }


def _sample_attempt() -> dict:
    return {
        "id": 7,
        "filename": "clip_incerto.mp4",
        "local_day": "2026-12-02",
        "started_hhmm": "09:05",
        "origin_label": "Manual",
    }


class DialogKeyboardPolicyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyleSheet(APP_QSS)

    def _assert_single_default(
        self, dialog: QDialog, expected_default: QPushButton | None
    ) -> None:
        buttons = dialog.findChildren(QPushButton)
        self.assertGreater(len(buttons), 0)
        for btn in buttons:
            self.assertFalse(
                btn.autoDefault(),
                f"Botão {btn.text()!r} deveria ter autoDefault=False",
            )
            if btn is expected_default:
                self.assertTrue(
                    btn.isDefault(),
                    f"Botão {btn.text()!r} deveria ser o botão padrão",
                )
            else:
                self.assertFalse(
                    btn.isDefault(),
                    f"Botão {btn.text()!r} não deveria ser botão padrão",
                )

    def _show_and_focus(self, dialog: QDialog) -> None:
        dialog.show()
        dialog.activateWindow()
        self.app.processEvents()

    def test_technical_details_disclosure_disables_auto_default_at_creation(
        self,
    ) -> None:
        disclosure = TechnicalDetailsDisclosure(["linha 1", "linha 2"])
        self.addCleanup(disclosure.close)
        self.assertFalse(disclosure.btn_toggle.autoDefault())
        self.assertFalse(disclosure.btn_toggle.isDefault())

    def test_resolve_attempt_dialog_focuses_safe_close_and_enter_or_space_rejects(
        self,
    ) -> None:
        for key in (
            Qt.Key.Key_Return,
            Qt.Key.Key_Enter,
            Qt.Key.Key_Space,
            Qt.Key.Key_Escape,
        ):
            with self.subTest(key=key):
                dlg = ResolveAttemptDialog(_sample_attempt())
                self.addCleanup(dlg.close)
                self._assert_single_default(dlg, dlg.btn_close)
                self._show_and_focus(dlg)
                self.assertIs(dlg.focusWidget(), dlg.btn_close)

                QTest.keyClick(dlg.focusWidget() or dlg, key)
                self.app.processEvents()
                self.assertEqual(dlg.result(), int(QDialog.DialogCode.Rejected))
                self.assertIsNone(dlg.chosen_resolution)

    def test_pause_dialog_focuses_date_edit_and_enter_accepts_selected_date(
        self,
    ) -> None:
        now = datetime(2026, 12, 2, 10, 0, tzinfo=TZ)
        for key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            with self.subTest(key=key):
                dlg = PauseDialog(now, "09:00", timezone_name="America/Sao_Paulo")
                self.addCleanup(dlg.close)
                self._assert_single_default(dlg, dlg.btn_ok)
                self._show_and_focus(dlg)
                self.assertIs(dlg.focusWidget(), dlg.date_edit)

                expected_day = dlg.selected_iso_day()
                QTest.keyClick(dlg.date_edit, key)
                self.app.processEvents()
                self.assertEqual(dlg.result(), int(QDialog.DialogCode.Accepted))
                self.assertEqual(dlg.selected_iso_day(), expected_day)

        dlg_esc = PauseDialog(now, "09:00", timezone_name="America/Sao_Paulo")
        self.addCleanup(dlg_esc.close)
        self._show_and_focus(dlg_esc)
        QTest.keyClick(dlg_esc.date_edit, Qt.Key.Key_Escape)
        self.app.processEvents()
        self.assertEqual(dlg_esc.result(), int(QDialog.DialogCode.Rejected))

    def test_two_factor_dialog_empty_enter_stays_open_and_nonempty_accepts_once(
        self,
    ) -> None:
        for key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            with self.subTest(key=key):
                dlg = TwoFactorDialog()
                self.addCleanup(dlg.close)
                self._assert_single_default(dlg, dlg.btn_confirm)
                self._show_and_focus(dlg)
                self.assertIs(dlg.focusWidget(), dlg.ed_code)

                # Empty input: Enter must NOT cancel or close the dialog
                QTest.keyClick(dlg.ed_code, key)
                self.app.processEvents()
                self.assertTrue(dlg.isVisible())
                self.assertEqual(dlg.result(), 0)

                # Non-empty input: Enter accepts and triggers accept exactly once
                dlg.ed_code.setText("123456")
                self.app.processEvents()
                accept_calls: list[bool] = []
                orig_accept = dlg.accept

                def spy_accept() -> None:
                    accept_calls.append(True)
                    orig_accept()

                with patch.object(dlg, "accept", side_effect=spy_accept):
                    QTest.keyClick(dlg.ed_code, key)
                    self.app.processEvents()
                self.assertEqual(accept_calls, [True])
                self.assertEqual(dlg.result(), int(QDialog.DialogCode.Accepted))
                self.assertEqual(dlg.code(), "123456")

        dlg_esc = TwoFactorDialog()
        self.addCleanup(dlg_esc.close)
        self._show_and_focus(dlg_esc)
        QTest.keyClick(dlg_esc.ed_code, Qt.Key.Key_Escape)
        self.app.processEvents()
        self.assertEqual(dlg_esc.result(), int(QDialog.DialogCode.Rejected))

    def test_confirm_publish_dialog_never_toggles_details_and_respects_pause_gate(
        self,
    ) -> None:
        # 1. Paused state: initial focus on pause_checkbox, Enter does nothing until checked
        pause_state = {"active": True, "pause_until_display": "10/12/2026"}
        dlg_paused = ConfirmPublishDialog(
            _sample_candidate(), None, pause_state=pause_state
        )
        self.addCleanup(dlg_paused.close)
        self._assert_single_default(dlg_paused, dlg_paused.btn_confirm)
        self._show_and_focus(dlg_paused)
        self.assertIsNotNone(dlg_paused.pause_checkbox)
        self.assertIs(dlg_paused.focusWidget(), dlg_paused.pause_checkbox)

        QTest.keyClick(dlg_paused.focusWidget() or dlg_paused, Qt.Key.Key_Return)
        self.app.processEvents()
        self.assertTrue(dlg_paused.isVisible())
        self.assertFalse(dlg_paused.tech_details.is_expanded())
        self.assertEqual(dlg_paused.result(), 0)

        assert dlg_paused.pause_checkbox is not None
        dlg_paused.pause_checkbox.setChecked(True)
        self.app.processEvents()
        self.assertTrue(dlg_paused.btn_confirm.isEnabled())
        QTest.keyClick(dlg_paused.pause_checkbox, Qt.Key.Key_Return)
        self.app.processEvents()
        self.assertFalse(dlg_paused.tech_details.is_expanded())
        self.assertEqual(dlg_paused.result(), int(QDialog.DialogCode.Accepted))

        # 2. Normal state: Enter accepts without toggling tech_details
        dlg_ok = ConfirmPublishDialog(_sample_candidate(), None)
        self.addCleanup(dlg_ok.close)
        self._assert_single_default(dlg_ok, dlg_ok.btn_confirm)
        self._show_and_focus(dlg_ok)
        QTest.keyClick(dlg_ok.focusWidget() or dlg_ok, Qt.Key.Key_Enter)
        self.app.processEvents()
        self.assertFalse(dlg_ok.tech_details.is_expanded())
        self.assertEqual(dlg_ok.result(), int(QDialog.DialogCode.Accepted))

        # 3. Escape rejects
        dlg_esc = ConfirmPublishDialog(_sample_candidate(), None)
        self.addCleanup(dlg_esc.close)
        self._show_and_focus(dlg_esc)
        QTest.keyClick(dlg_esc.focusWidget() or dlg_esc, Qt.Key.Key_Escape)
        self.app.processEvents()
        self.assertEqual(dlg_esc.result(), int(QDialog.DialogCode.Rejected))

    def test_framing_dialog_switches_default_action_and_safe_discard_prompt(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / "horiz.mp4"
            src.write_bytes(b"fake-video")
            copy_path = Path(d) / "framed.mp4"
            copy_path.write_bytes(b"fake-framed")
            pm = QPixmap(64, 36)
            pm.fill(Qt.GlobalColor.darkGray)
            dlg = FramingDialog(
                src,
                "horiz.mp4",
                "a" * 64,
                {"width": 1280, "height": 720, "orientation": "horizontal"},
                pm,
                out_dir=Path(d),
            )
            self.addCleanup(dlg.close)
            self._assert_single_default(dlg, dlg.btn_render)
            self.assertEqual(dlg.btn_render.objectName(), "PrimaryButton")
            self.assertEqual(dlg.btn_apply.objectName(), "")
            self._show_and_focus(dlg)

            # Before rendering, Enter activates btn_render
            render_triggered: list[bool] = []
            dlg.btn_render.clicked.disconnect()
            dlg.btn_render.clicked.connect(lambda: render_triggered.append(True))
            QTest.keyClick(dlg.rb_fit, Qt.Key.Key_Return)
            self.app.processEvents()
            self.assertEqual(render_triggered, [True])

            # After _on_render_done, PrimaryButton AND default move to btn_apply
            res = FramedCopyResult(
                original_sha256="a" * 64,
                copy_path=copy_path,
                copy_sha256="b" * 64,
                mode="fit",
                offset=0.0,
                width=1080,
                height=1920,
                duration=2.0,
                has_audio=True,
            )
            dlg._on_render_done(res)
            self.app.processEvents()
            self._assert_single_default(dlg, dlg.btn_apply)
            self.assertEqual(dlg.btn_apply.objectName(), "PrimaryButton")
            self.assertEqual(dlg.btn_render.objectName(), "")

            # _confirm_discard_unapplied uses safe keep button as default and escape
            captured: dict[str, object] = {}

            class _SpyBox(QMessageBox):
                def exec(self) -> int:
                    captured["default"] = self.defaultButton()
                    captured["escape"] = self.escapeButton()
                    captured["buttons"] = [
                        (b.text(), self.buttonRole(b)) for b in self.buttons()
                    ]
                    return 0

            with patch("stories_app.ui.framing_dialog.QMessageBox", _SpyBox):
                should_discard = dlg._confirm_discard_unapplied()
            self.assertFalse(should_discard)
            default_btn = captured["default"]
            escape_btn = captured["escape"]
            self.assertIsNotNone(default_btn)
            self.assertIs(default_btn, escape_btn)
            assert isinstance(default_btn, QPushButton)
            self.assertIn("Manter", default_btn.text())

            # Pressing Enter after _on_render_done activates btn_apply (accepts dialog)
            render_triggered.clear()
            QTest.keyClick(dlg.rb_fit, Qt.Key.Key_Return)
            self.app.processEvents()
            self.assertEqual(render_triggered, [])
            self.assertEqual(dlg.result(), int(QDialog.DialogCode.Accepted))


if __name__ == "__main__":
    unittest.main()
