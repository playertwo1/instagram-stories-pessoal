"""Testes dedicados para melhorias consolidadas de UI, recuperação e robustez."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLineEdit,
    QMessageBox,
    QPushButton,
)

import stories
from stories_app import health
from stories_app.engine import Clock
from stories_app.ui.app import MainWindow
from stories_app.ui.backend import AppBackend
from stories_app.ui.config_tab import ConfigTab
from stories_app.ui.history_tab import HistoryTab
from stories_app.ui.next_tab import NextTab
from stories_app.ui.queue_tab import QueueTab
from stories_app.ui.shell_widgets import setup_tray
from stories_app.ui.theme import APP_QSS
from stories_app.ui.workers import CallableWorker

TZ = ZoneInfo("America/Sao_Paulo")


class ConsolidatedUiImprovementsTests(unittest.TestCase):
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
        self.fail("Timeout aguardando condição na UI")

    def _make_service(self, base: Path) -> health.HealthService:
        vdir = base / "cache"
        vdir.mkdir(exist_ok=True)
        sdir = base / "state"
        sdir.mkdir(exist_ok=True)
        return health.HealthService(
            env_path=base / ".env",
            video_dir=vdir,
            state_dir=sdir,
            session_path=sdir / "session.json",
            db_path=sdir / "stories.sqlite3",
            which=lambda t: f"/bin/{t}",
            password_get=lambda _s, _u: None,
            password_set=lambda _s, _u, _p: None,
            schedule_inspector=lambda: {"supported": False},
            app_root=base,
        )

    def test_callable_worker_sanitizes_exception_secrets_and_paths(self) -> None:
        captured: list[str] = []

        def boom() -> None:
            raise RuntimeError(
                r"IG_PASSWORD=secret-tok-123 sessionid=abc999xyz at C:\Users\alice\stories\x.mp4"
            )

        w = CallableWorker(boom)
        w.failed.connect(captured.append)
        w.run()
        self.assertEqual(len(captured), 1)
        self.assertNotIn("secret-tok-123", captured[0])
        self.assertNotIn("abc999xyz", captured[0])

    def test_queue_tab_folder_shortcut_missing_file_banner_and_cause_badges(
        self,
    ) -> None:
        qt = QueueTab()
        self.addCleanup(qt.close)
        qt.show()
        opened: list[bool] = []
        qt.open_video_folder_requested.connect(lambda: opened.append(True))

        snap = {
            "cycle": {"id": 1, "remaining": 2, "completed": 0},
            "queue": {
                "remaining": [
                    {
                        "video_id": 1,
                        "position": 1,
                        "filename": "proximo.mp4",
                        "file_exists": True,
                        "is_next": True,
                        "status_label": "Na fila",
                    },
                    {
                        "video_id": 2,
                        "position": 2,
                        "filename": "sumiu.mp4",
                        "file_exists": False,
                        "is_next": False,
                        "status_label": "Na fila",
                    },
                ],
                "unavailable": [
                    {
                        "video_id": 3,
                        "position": 3,
                        "filename": "pulado.mp4",
                        "file_exists": True,
                        "status": "skipped",
                        "active": True,
                    },
                    {
                        "video_id": 4,
                        "position": 4,
                        "filename": "removido.mp4",
                        "file_exists": False,
                        "status": "pending",
                        "active": True,
                    },
                    {
                        "video_id": 5,
                        "position": 5,
                        "filename": "inativo.mp4",
                        "file_exists": True,
                        "status": "pending",
                        "active": False,
                    },
                ],
            },
        }
        qt.update_view(snap, busy=False)
        self.app.processEvents()

        # Toolbar folder button works
        self.assertTrue(qt.btn_open_folder.isVisible())
        qt.btn_open_folder.click()
        self.assertEqual(len(opened), 1)

        # Missing-file attention banner is visible and its secondary action opens folder
        self.assertTrue(qt.missing_banner.isVisible())
        self.assertIn("1 vídeo", qt.missing_banner.lbl_message.text())
        qt.missing_banner.btn_secondary.click()
        self.assertEqual(len(opened), 2)

        # Missing card shows "Arquivo ausente" badge and inline "Abrir pasta" button
        all_texts = " ".join(lbl.text() for lbl in qt.findChildren(QPushButton))
        self.assertIn("Abrir pasta", all_texts)
        from PySide6.QtWidgets import QLabel

        label_texts = {lbl.text() for lbl in qt.findChildren(QLabel)}
        self.assertIn("Arquivo ausente", label_texts)
        self.assertIn("Pulado nesta rodada", label_texts)
        self.assertIn("Removido da pasta", label_texts)
        self.assertIn("Inativo", label_texts)

    def test_next_tab_preview_folder_button_and_tray_folder_action(self) -> None:
        nt = NextTab()
        self.addCleanup(nt.close)
        opened: list[bool] = []
        nt.open_video_folder_requested.connect(lambda: opened.append(True))
        nt.btn_open_folder.click()
        self.assertEqual(opened, [True])

        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            svc = self._make_service(tmp)
            backend = AppBackend(
                db_path=svc.db_path,
                video_dir=svc.video_dir,
                work_dir=tmp / "work",
                thumb_dir=tmp / "thumbs",
                lock_path=svc.state_dir / "process.lock",
                session_path=svc.session_path,
                clock=Clock(lambda: datetime(2026, 12, 2, 10, 0, tzinfo=TZ)),
                health_service=svc,
                is_demo=False,
            )
            win = MainWindow(backend, tray_available=False)
            self.addCleanup(win.shutdown_workers)
            self.addCleanup(win.close)
            tray = setup_tray(win, self.app)
            actions = [a.text() for a in tray.contextMenu().actions()]
            self.assertIn("Abrir pasta de vídeos", actions)
            tray.hide()
            win.shutdown_workers(wait_for_completion=True)

    def test_config_tab_ux_password_toggle_hints_validation_folder_and_layout(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            svc = self._make_service(tmp)
            cfg = ConfigTab(svc)
            self.addCleanup(cfg.wait)
            self.addCleanup(cfg.close)
            cfg.show()
            self._pump_until(lambda: cfg._initial_load_done)

            # Time placeholder & hint
            self.assertEqual(cfg.ed_time.placeholderText(), "09:00")
            self.assertEqual(cfg.lbl_time_hint.text(), "Formato 24h (HH:MM)")

            # Video folder read-only row & signal
            self.assertEqual(cfg.lbl_video_dir.text(), str(svc.video_dir))
            folder_clicks: list[bool] = []
            cfg.open_video_folder_requested.connect(lambda: folder_clicks.append(True))
            cfg.btn_open_folder.click()
            self.assertEqual(folder_clicks, [True])

            # Action bar layout: btn_revert is to the left of btn_save
            bar_lay = cfg.btn_revert.parentWidget().layout()
            self.assertIsInstance(bar_lay, QHBoxLayout)
            self.assertLess(
                bar_lay.indexOf(cfg.btn_revert), bar_lay.indexOf(cfg.btn_save)
            )

            # Password reveal toggle and reset on clear
            cfg.ed_pwd.setText("minha-senha")
            self.assertEqual(cfg.ed_pwd.echoMode(), QLineEdit.EchoMode.Password)
            self.assertEqual(cfg.btn_toggle_pwd.text(), "Mostrar")
            cfg.btn_toggle_pwd.click()
            self.assertEqual(cfg.ed_pwd.echoMode(), QLineEdit.EchoMode.Normal)
            self.assertEqual(cfg.btn_toggle_pwd.text(), "Ocultar")
            cfg._clear_password_input()
            self.assertEqual(cfg.ed_pwd.echoMode(), QLineEdit.EchoMode.Password)
            self.assertEqual(cfg.btn_toggle_pwd.text(), "Mostrar")

            # Typing password increments _request_seq so stale background load does not clobber it
            req_before = cfg._request_seq
            cfg.ed_pwd.setText("digitando-agora")
            self.assertGreater(cfg._request_seq, req_before)
            cfg._on_load_done(req_before, (dict(cfg._cached_settings), False))
            self.assertEqual(cfg.ed_pwd.text(), "digitando-agora")

            # Per-field inline validation highlights fields and leaves error_banner hidden
            cfg.ed_user.setText("")
            cfg.ed_time.setText("99:99")
            cfg._save()
            self.assertTrue(cfg.lbl_time_error.isVisible())
            self.assertEqual(cfg.ed_time.property("invalid"), "true")
            self.assertFalse(cfg.error_banner.isVisible())
            # Editing clears field error and invalid property
            cfg.ed_time.setText("09:00")
            self.assertFalse(cfg.lbl_time_error.isVisible())
            self.assertEqual(cfg.ed_time.property("invalid"), "false")

    def test_history_page_clamping_and_isolated_inline_error(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            vdir = tmp / "cache"
            vdir.mkdir()
            (vdir / "v1.mp4").write_bytes(b"fake-video-bytes")
            db_path = tmp / "stories.sqlite3"
            conn = stories.database(db_path)
            stories.sync_files(conn, vdir)
            with conn:
                cid = stories.ensure_cycle(conn)
            vid = conn.execute("SELECT id FROM videos").fetchone()["id"]
            with conn:
                for i in range(5):
                    conn.execute(
                        "INSERT INTO attempts(cycle_id, video_id, local_day, status, started_at, finished_at, origin) "
                        "VALUES (?, ?, ?, 'posted', ?, ?, 'manual')",
                        (
                            cid,
                            vid,
                            f"2026-12-0{i + 1}",
                            f"2026-12-0{i + 1}T09:00:00",
                            f"2026-12-0{i + 1}T09:01:00",
                        ),
                    )
            from stories_app.engine import get_history_page

            page_data = get_history_page(conn, page=3, page_size=10)
            conn.close()

            self.assertEqual(page_data["page"], 1)
            self.assertEqual(page_data["total"], 5)
            self.assertEqual(len(page_data["items"]), 5)

            ht = HistoryTab()
            self.addCleanup(ht.close)
            ht.show()
            ht.page = 3
            ht.update_view({"history": page_data}, busy=False)
            self.assertEqual(ht.page, 1)
            self.assertEqual(ht.lbl_page.text(), "Página 1 de 1 (5 itens)")

            # Isolated inline error banner with retry & dismiss
            retried: list[bool] = []
            ht.show_error(
                "Erro ao consultar histórico", on_retry=lambda: retried.append(True)
            )
            self.assertTrue(ht.error_banner.isVisible())
            ht.error_banner.btn_action.click()
            self.assertEqual(retried, [True])
            ht.clear_error()
            self.assertFalse(ht.error_banner.isVisible())

    def test_open_local_video_missing_file_offers_open_folder_button(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            svc = self._make_service(tmp)
            opened: list[Path] = []
            backend = AppBackend(
                db_path=svc.db_path,
                video_dir=svc.video_dir,
                work_dir=tmp / "work",
                thumb_dir=tmp / "thumbs",
                lock_path=svc.state_dir / "process.lock",
                session_path=svc.session_path,
                clock=Clock(lambda: datetime(2026, 12, 2, 10, 0, tzinfo=TZ)),
                open_video_fn=lambda p: opened.append(p),
                health_service=svc,
                is_demo=False,
            )
            win = MainWindow(backend, tray_available=False)
            self.addCleanup(win.shutdown_workers)
            self.addCleanup(win.close)
            win.snapshot = {
                "next_candidate": {
                    "filename": "faltando.mp4",
                    "path": str(svc.video_dir / "faltando.mp4"),
                }
            }

            def _click_open_folder(box_self: QMessageBox) -> int:
                for btn in box_self.buttons():
                    if "Abrir pasta de vídeos" in btn.text():
                        btn.click()
                        break
                return 0

            with patch.object(QMessageBox, "exec", _click_open_folder):
                win._open_local_video()
            self.assertEqual(opened, [svc.video_dir])
            win.shutdown_workers(wait_for_completion=True)


if __name__ == "__main__":
    unittest.main()
