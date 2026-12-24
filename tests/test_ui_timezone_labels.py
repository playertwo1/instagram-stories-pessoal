"""Testes de resolução de rótulos de fuso horário em PauseDialog, FooterBar e Diagnóstico."""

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

from PySide6.QtCore import QDate
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from stories_app.engine import Clock, compute_next_scheduled_run
from stories_app.ui.app import MainWindow
from stories_app.ui.demo import create_demo_backend
from stories_app.ui.dialogs import PauseDialog
from stories_app.ui.shell_widgets import FooterBar
from stories_app.ui.theme import APP_QSS


class TimezoneLabelsUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyleSheet(APP_QSS)

    def _pump_until(self, cond, timeout_ms: int = 5000) -> None:
        elapsed = 0
        while elapsed < timeout_ms:
            self.app.processEvents()
            if cond():
                return
            QTest.qWait(20)
            elapsed += 20
        self.fail("Timeout aguardando atualização assíncrona da UI")

    def test_pause_dialog_displays_manaus_and_passes_timezone(self) -> None:
        now_manaus = datetime(2026, 12, 22, 8, 30, tzinfo=ZoneInfo("America/Manaus"))
        with patch(
            "stories_app.ui.dialogs.compute_next_scheduled_run",
            wraps=compute_next_scheduled_run,
        ) as spy:
            dlg = PauseDialog(now_manaus, "09:00", timezone_name="America/Manaus")
            dlg.date_edit.setDate(QDate(2026, 12, 25))
            self.assertIn("início do dia em Manaus", dlg.prompt_lbl.text())
            self.assertNotIn("Brasília", dlg.prompt_lbl.text())
            self.assertIn("25/12/2026 às 09:00 (Manaus)", dlg.preview_lbl.text())
            self.assertNotIn("Brasília", dlg.preview_lbl.text())
            self.assertEqual(spy.call_args.kwargs["timezone_name"], "America/Manaus")

    def test_pause_dialog_displays_custom_iana_timezone(self) -> None:
        now_lisbon = datetime(2026, 12, 22, 10, 0, tzinfo=ZoneInfo("Europe/Lisbon"))
        dlg = PauseDialog(now_lisbon, "09:00", timezone_name="Europe/Lisbon")
        self.assertIn("início do dia em Europe/Lisbon", dlg.prompt_lbl.text())
        self.assertIn("(Europe/Lisbon)", dlg.preview_lbl.text())
        self.assertNotIn("Brasília", dlg.prompt_lbl.text())
        self.assertNotIn("Brasília", dlg.preview_lbl.text())

    def test_pause_dialog_defaults_to_brasilia_when_omitted(self) -> None:
        now_sp = datetime(2026, 12, 22, 8, 30, tzinfo=ZoneInfo("America/Sao_Paulo"))
        dlg = PauseDialog(now_sp, "09:00")
        self.assertIn("início do dia em Brasília / São Paulo", dlg.prompt_lbl.text())
        self.assertIn("(Brasília / São Paulo)", dlg.preview_lbl.text())

    def test_footer_bar_formats_timezone_mismatch_for_brazil_and_custom_zones(
        self,
    ) -> None:
        footer = FooterBar()

        # Usa expected_timezone do snapshot de schedule
        footer.update_from_snapshot(
            {
                "timezone": "America/Sao_Paulo",
                "schedule": {
                    "exists": True,
                    "enabled": True,
                    "next_run_at": "22/12 09:00",
                    "last_run_at": "21/12 09:00",
                    "timezone_mismatch": True,
                    "expected_timezone": "America/Manaus",
                },
            }
        )
        self.assertIn(
            "ATENÇÃO: fuso horário do Windows diverge de Manaus!",
            footer.lbl_schedule.text(),
        )
        self.assertNotIn("Brasília", footer.lbl_schedule.text())

        # Fallback para snap['timezone'] quando expected_timezone está ausente
        footer.update_from_snapshot(
            {
                "timezone": "America/Recife",
                "schedule": {
                    "exists": True,
                    "enabled": True,
                    "next_run_at": "22/12 09:00",
                    "last_run_at": "21/12 09:00",
                    "timezone_mismatch": True,
                },
            }
        )
        self.assertIn(
            "ATENÇÃO: fuso horário do Windows diverge de Recife!",
            footer.lbl_schedule.text(),
        )

        # Fuso IANA personalizado mostra o próprio identificador IANA
        footer.update_from_snapshot(
            {
                "timezone": "Europe/Lisbon",
                "schedule": {
                    "exists": True,
                    "enabled": True,
                    "next_run_at": "22/12 09:00",
                    "last_run_at": "21/12 09:00",
                    "timezone_mismatch": True,
                    "expected_timezone": "Europe/Lisbon",
                },
            }
        )
        self.assertIn(
            "ATENÇÃO: fuso horário do Windows diverge de Europe/Lisbon!",
            footer.lbl_schedule.text(),
        )

    def test_trigger_pause_passes_configured_timezone_and_diag_tab_has_no_warning_dot(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            backend = create_demo_backend(tmp)
            fixed_now = datetime(2026, 12, 22, 8, 30, tzinfo=ZoneInfo("America/Manaus"))
            backend.clock = Clock(lambda: fixed_now)
            backend.health_service.save(
                {
                    "IG_USERNAME": "usuario_manaus",
                    "DRIVE_ENABLED": "false",
                    "DRIVE_REMOTE": "",
                    "TIMEZONE": "America/Manaus",
                    "POST_TIME": "09:00",
                },
            )
            backend.health_service.save_password("segredo")
            backend.health_service.state_dir.mkdir(parents=True, exist_ok=True)
            backend.health_service.session_path.write_text("{}", encoding="utf-8")
            backend.health_service.which = lambda t: f"/bin/{t}"
            win = MainWindow(backend, tray_available=False)
            try:
                self._pump_until(lambda: bool(win.snapshot) and not win._busy)
                levels: list[str] = []
                win.diag_tab.finished.connect(levels.append)
                win.diag_tab.run_offline()
                win.diag_tab.wait()
                self.app.processEvents()
                diag_idx = win.tabs.indexOf(win.diag_tab)
                self.assertEqual(levels[-1], "ok")
                self.assertEqual(win.tabs.tabText(diag_idx), "Diagnóstico")

                captured: dict[str, object] = {}

                class _FakePauseDialog(PauseDialog):
                    def __init__(
                        self, now_local, post_time, parent=None, timezone_name=None
                    ):
                        super().__init__(
                            now_local,
                            post_time,
                            parent=parent,
                            timezone_name=timezone_name,
                        )
                        captured["timezone_name"] = timezone_name
                        captured["prompt"] = self.prompt_lbl.text()
                        captured["preview"] = self.preview_lbl.text()

                    def exec(self) -> int:
                        return int(PauseDialog.DialogCode.Rejected)

                with patch("stories_app.ui.actions.PauseDialog", _FakePauseDialog):
                    win.trigger_pause_or_resume()

                self.assertEqual(captured["timezone_name"], "America/Manaus")
                self.assertIn("Manaus", str(captured["prompt"]))
                self.assertIn("(Manaus)", str(captured["preview"]))
            finally:
                win.shutdown_workers()
                win.close()
                self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
