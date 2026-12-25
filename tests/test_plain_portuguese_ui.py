import os
import subprocess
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
from PySide6.QtGui import QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QLabel,
    QLineEdit,
    QPushButton,
    QWidget,
)

import stories
from stories_app import health
from stories_app.core.publish import MANUAL_POSTED_STORY_PK
from stories_app.engine import Clock, inspect_media_file
from stories_app.framing import FramedCopyResult
from stories_app.sanitizer import classify_error
from stories_app.ui.app import AppBackend, MainWindow
from stories_app.ui.config_tab import ConfigTab
from stories_app.ui.diagnostics_tab import DiagnosticsTab
from stories_app.ui.dialogs import ConfirmPublishDialog
from stories_app.ui.framing_dialog import FramingDialog
from stories_app.ui.theme import APP_QSS
from stories_app.ui.widgets import TechnicalDetailsDisclosure

TZ = ZoneInfo("America/Sao_Paulo")

FORBIDDEN_DEFAULT_TERMS = (
    "SHA-256",
    "V2",
    "FFmpeg",
    "rclone",
    ".env",
    "No PATH.",
    "Fuso do contrato",
    "pip install",
    "scripts/backup_sqlite.ps1",
    "InstagramStoriesPessoal",
    "confirmado-manualmente",
    "fluxo oficial",
    "Cancelar render",
    "AAAA-MM-DD",
)


def _visible_texts(root: QWidget) -> list[str]:
    texts: list[str] = []
    for widget in root.findChildren(QWidget):
        if not widget.isVisibleTo(root):
            continue
        if isinstance(widget, (QLabel, QPushButton, QCheckBox)):
            txt = widget.text().strip()
            if txt:
                texts.append(txt)
        elif isinstance(widget, QLineEdit):
            ph = widget.placeholderText().strip()
            if ph:
                texts.append(ph)
        elif isinstance(widget, QComboBox):
            txt = widget.currentText().strip()
            if txt:
                texts.append(txt)
    return texts


def _probe_horizontal() -> dict:
    return {
        "format": {"duration": "12.0", "size": "1048576"},
        "streams": [
            {"codec_type": "video", "codec_name": "h264", "width": 1280, "height": 720},
            {"codec_type": "audio", "codec_name": "aac"},
        ],
    }


class PlainPortugueseUiTests(unittest.TestCase):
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
            QTest.qWait(25)
            elapsed += 25
        self.fail("Timeout aguardando atualização assíncrona da UI")

    def test_sanitizer_directs_2fa_and_expired_session_to_in_app_login(self) -> None:
        code_2fa, msg_2fa = classify_error("twofactor_required")
        self.assertEqual(code_2fa, "two_factor_required")
        self.assertIn("Entrar no Instagram", msg_2fa)
        self.assertNotIn("fluxo oficial", msg_2fa.lower())

        code_exp, msg_exp = classify_error("login_required")
        self.assertEqual(code_exp, "session_expired")
        self.assertIn("Entrar no Instagram", msg_exp)
        self.assertNotIn("fluxo oficial", msg_exp.lower())

    def test_engine_aspect_warning_omits_v2(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            vid = Path(d) / "horiz.mp4"
            vid.write_bytes(b"fake")
            with patch.object(stories, "media_probe", return_value=_probe_horizontal()):
                info = inspect_media_file(vid)
            self.assertEqual(info["status"], "warning")
            self.assertNotIn("V2", info["summary"])
            self.assertIn("9:16", info["summary"])

    def test_confirm_publish_dialog_hides_hashes_until_expanded(self) -> None:
        cand = {
            "filename": "bom_dia.mp4",
            "account": "minha_conta",
            "position": 1,
            "total_in_cycle": 5,
            "cycle_id": 2,
            "sha256": "abcdef1234567890" * 4,
        }
        framed = FramedCopyResult(
            copy_path=Path("/tmp/framed.mp4"),
            copy_sha256="123456abcdef7890" * 4,
            original_sha256=cand["sha256"],
            mode="fit",
            offset=0.0,
            width=1080,
            height=1920,
            duration=10.0,
            has_audio=True,
        )
        dlg = ConfirmPublishDialog(cand, QPixmap(90, 160), framed_copy=framed)
        self.addCleanup(dlg.close)
        dlg.show()
        self.app.processEvents()

        # Collapsed by default: no SHA-256 visible
        visible_before = "\n".join(_visible_texts(dlg))
        self.assertNotIn("SHA-256", visible_before)
        self.assertNotIn("abcdef123456", visible_before)
        self.assertNotIn("123456abcdef", visible_before)
        self.assertIn("Enquadramento 9:16: Encaixar", visible_before)

        # Expand Detalhes técnicos -> reveals both original and framed copy hashes
        dlg.tech_details.btn_toggle.click()
        self.app.processEvents()
        self.assertTrue(dlg.tech_details.is_expanded())
        visible_after = "\n".join(_visible_texts(dlg))
        self.assertIn("SHA-256 original: abcdef123456…", visible_after)
        self.assertIn("Cópia local 9:16 (Encaixar): 123456abcdef…", visible_after)

    def test_framing_dialog_uses_plain_portuguese_copy(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            vid = Path(d) / "horiz.mp4"
            vid.write_bytes(b"fake")
            dlg = FramingDialog(
                vid,
                "horiz.mp4",
                "a" * 64,
                {"width": 1280, "height": 720, "orientation": "horizontal"},
                QPixmap(160, 90),
                out_dir=Path(d) / "framed",
            )
            self.addCleanup(
                lambda: (setattr(dlg, "_unapplied_render", False), dlg.close())
            )
            dlg.show()
            self.app.processEvents()
            self.assertEqual(dlg.btn_cancel_render.text(), "Cancelar")

            framed = FramedCopyResult(
                copy_path=Path(d) / "framed.mp4",
                copy_sha256="9" * 64,
                original_sha256="a" * 64,
                mode="fit",
                offset=0.0,
                width=1080,
                height=1920,
                duration=8.5,
                has_audio=True,
            )
            dlg._on_render_done(framed)
            self.app.processEvents()
            visible = "\n".join(_visible_texts(dlg))
            for forbidden in ("SHA-256", "FFmpeg", "Cancelar render", "V2"):
                self.assertNotIn(forbidden, visible)

    def test_config_tab_brazilian_timezone_selector_and_custom_iana(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            vault: dict[tuple[str, str], str] = {}
            svc = health.HealthService(
                env_path=tmp / ".env",
                video_dir=tmp / "cache",
                state_dir=tmp / "state",
                session_path=tmp / "state" / "session.json",
                db_path=tmp / "state" / "db.sqlite3",
                which=lambda t: f"/bin/{t}",
                password_get=lambda s, u: vault.get((s, u)),
                password_set=lambda s, u, p: vault.__setitem__((s, u), p),
                schedule_inspector=lambda: {
                    "supported": True,
                    "exists": True,
                    "enabled": True,
                    "last_result": 0,
                },
            )
            cfg = ConfigTab(svc)
            self.addCleanup(cfg.close)
            self.addCleanup(cfg.wait)
            cfg.show()
            cfg.wait()
            self.app.processEvents()

            # Select Manaus by Brazilian city name and save
            cfg.ed_user.setText("conta_br")
            cfg.chk_drive.setChecked(False)
            idx_manaus = cfg.cmb_tz.findText("Manaus")
            self.assertGreaterEqual(idx_manaus, 0)
            cfg.cmb_tz.setCurrentIndex(idx_manaus)
            cfg._save()
            cfg.wait()
            self.app.processEvents()
            self.assertEqual(svc.settings()["TIMEZONE"], "America/Manaus")

            # Preserve custom IANA value if already configured
            svc.save(
                {
                    "IG_USERNAME": "conta_br",
                    "POST_TIME": "09:00",
                    "TIMEZONE": "Europe/Lisbon",
                    "DRIVE_ENABLED": "false",
                    "DRIVE_REMOTE": "",
                }
            )
            cfg.load()
            cfg.wait()
            self.app.processEvents()
            self.assertEqual(cfg.cmb_tz.currentData(), "Europe/Lisbon")
            self.assertIn("Europe/Lisbon", cfg.cmb_tz.currentText())

            # Default ConfigTab copy has no rclone, .env, or InstagramStoriesPessoal
            cfg.load()
            cfg.wait()
            self.app.processEvents()
            visible = "\n".join(_visible_texts(cfg))
            for forbidden in ("rclone", ".env", "InstagramStoriesPessoal"):
                self.assertNotIn(forbidden, visible)
            self.assertNotIn("rclone", cfg.ed_remote.accessibleName().lower())

    def test_diagnostics_plain_copy_and_collapsible_technical_details(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            (tmp / "cache").mkdir()
            (tmp / "cache" / "sample.mp4").write_bytes(b"x")
            svc = health.HealthService(
                env_path=tmp / ".env",
                video_dir=tmp / "cache",
                state_dir=tmp / "state",
                session_path=tmp / "state" / "session.json",
                db_path=tmp / "state" / "db.sqlite3",
                which=lambda t: f"/usr/bin/{t}",
                runner=lambda cmd, **k: subprocess.CompletedProcess(
                    cmd,
                    0,
                    "ffmpeg version 6.1.1-test\n"
                    if cmd[1] == "-version"
                    else "h264,1080,1920\n",
                    "",
                ),
                password_get=lambda s, u: "ok",
                password_set=lambda s, u, p: None,
                schedule_inspector=lambda: {
                    "supported": True,
                    "exists": True,
                    "enabled": True,
                    "last_result": 2147942402,
                },
            )
            svc.save(
                {
                    "IG_USERNAME": "conta_demo",
                    "POST_TIME": "09:00",
                    "TIMEZONE": "America/Manaus",
                    "DRIVE_ENABLED": "false",
                    "DRIVE_REMOTE": "",
                }
            )

            diag = DiagnosticsTab(svc)
            self.addCleanup(diag.close)
            diag.show()
            diag.run_all()
            diag.wait()
            self.app.processEvents()

            visible_default = "\n".join(_visible_texts(diag))
            for forbidden in (
                "ffmpeg version 6.1.1",
                "h264,1080,1920",
                "2147942402",
                "No PATH.",
                "Fuso do contrato",
                ".env",
                "InstagramStoriesPessoal",
                "pip install",
                "scripts/backup_sqlite.ps1",
                "rclone",
            ):
                self.assertNotIn(forbidden, visible_default)

            # Expanding disclosures reveals preserved technical details
            disclosures = diag.findChildren(TechnicalDetailsDisclosure)
            self.assertTrue(disclosures)
            for disc in disclosures:
                self.assertFalse(disc.is_expanded())
                disc.btn_toggle.click()
            self.app.processEvents()

            visible_expanded = "\n".join(_visible_texts(diag))
            self.assertIn("ffmpeg version 6.1.1-test", visible_expanded)
            self.assertIn("h264,1080,1920", visible_expanded)
            self.assertIn("2147942402", visible_expanded)

    def test_mainwindow_all_tabs_plain_copy_and_history_manual_confirmation(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            vdir = base / "cache"
            vdir.mkdir()
            db_path = base / "stories.sqlite3"
            session_path = base / "session.json"
            session_path.write_text('{"ok": true}', encoding="utf-8")
            (vdir / "video_bom_dia.mp4").write_bytes(b"fake-video-1")
            (vdir / "video_tarde.mp4").write_bytes(b"fake-video-2")

            conn = stories.database(db_path)
            stories.sync_files(conn, vdir)
            with conn:
                cid = stories.ensure_cycle(conn)
                vid = conn.execute(
                    "SELECT id FROM videos ORDER BY id LIMIT 1"
                ).fetchone()["id"]
                conn.execute(
                    """INSERT INTO attempts(local_day, cycle_id, video_id, status, started_at, observed_at, story_pk, origin)
                       VALUES(?,?,?,?,?,?,?,?)""",
                    (
                        "2026-12-01",
                        cid,
                        vid,
                        "posted",
                        "2026-12-01T12:00:00+00:00",
                        "2026-12-01T12:02:00+00:00",
                        MANUAL_POSTED_STORY_PK,
                        "manual",
                    ),
                )
            conn.close()

            backend = AppBackend(
                db_path=db_path,
                video_dir=vdir,
                work_dir=base / "work",
                thumb_dir=base / "thumbs",
                lock_path=base / "process.lock",
                session_path=session_path,
                clock=Clock(lambda: datetime(2026, 12, 2, 10, 0, tzinfo=TZ)),
                drive_sync_fn=lambda: None,
                schedule_inspector=lambda: {
                    "supported": True,
                    "task_name": "InstagramStoriesPessoal",
                    "exists": True,
                    "enabled": True,
                    "state": "Ready",
                    "last_run_at": "01/12/2026 09:00",
                    "next_run_at": "03/12/2026 09:00",
                    "last_result": 0,
                    "timezone_mismatch": False,
                    "stale": False,
                    "error": None,
                },
                startup_toggle_fn=lambda enabled: enabled,
                is_demo=True,
            )

            with (
                patch.object(stories, "media_probe", return_value=_probe_horizontal()),
                patch.object(
                    stories, "make_thumbnail", side_effect=lambda p, output_path=None: p
                ),
            ):
                win = MainWindow(backend, tray_available=False)
                try:
                    win.show()
                    self._pump_until(lambda: bool(win.snapshot))
                    win.config_tab.wait()
                    self.app.processEvents()

                    # Check all 5 tabs default visible text against forbidden terms
                    for tab_name in (
                        "next",
                        "queue",
                        "history",
                        "config",
                        "diagnostics",
                    ):
                        win.show_tab(tab_name)
                        self.app.processEvents()
                        visible = "\n".join(_visible_texts(win))
                        for term in FORBIDDEN_DEFAULT_TERMS:
                            self.assertNotIn(
                                term,
                                visible,
                                f"Forbidden term {term!r} visible on tab {tab_name}",
                            )

                    # History tab translates MANUAL_POSTED_STORY_PK and hides #<id>
                    win.show_tab("history")
                    self.app.processEvents()
                    hist_visible = "\n".join(_visible_texts(win.history_tab))
                    self.assertIn("Confirmado manualmente", hist_visible)
                    self.assertNotIn("#1 ·", hist_visible)
                    self.assertNotIn("confirmado-manualmente", hist_visible)

                    # Expanding History card technical details reveals Registro <id>
                    hist_disclosures = win.history_tab.findChildren(
                        TechnicalDetailsDisclosure
                    )
                    self.assertEqual(len(hist_disclosures), 1)
                    self.assertFalse(hist_disclosures[0].is_expanded())
                    hist_disclosures[0].btn_toggle.click()
                    self.app.processEvents()
                    self.assertIn(
                        "Registro 1", "\n".join(_visible_texts(win.history_tab))
                    )

                    # Date picker filters automatically by dd/MM/yyyy -> YYYY-MM-DD and clears in one click
                    win.history_tab.chk_date_filter.setChecked(True)
                    win.history_tab.date_filter_edit.setDate(QDate(2026, 12, 1))
                    self._pump_until(
                        lambda: (
                            win.snapshot["history"]["date_filter"] == "2026-12-01"
                            and win._history_worker is None
                        )
                    )
                    self.assertEqual(win.snapshot["history"]["total"], 1)
                    self.assertTrue(win.history_tab.btn_clear_filters.isEnabled())

                    win.history_tab.btn_clear_filters.click()
                    self._pump_until(
                        lambda: (
                            win.snapshot["history"]["date_filter"] is None
                            and win._history_worker is None
                        )
                    )
                    self.assertFalse(win.history_tab.chk_date_filter.isChecked())
                    self.assertFalse(win.history_tab.btn_clear_filters.isEnabled())
                finally:
                    win.shutdown_workers()
                    win.close()
                    self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
