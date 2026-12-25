import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox, QSystemTrayIcon

import stories
from stories_app import health
from stories_app.engine import Clock
from stories_app.framing import FramedCopyResult
from stories_app.ui.app import AppBackend, MainWindow, run_gui
from stories_app.ui.config_tab import ConfigTab
from stories_app.ui.diagnostics_tab import DiagnosticsTab
from stories_app.ui.dialogs import PauseDialog, ResolveAttemptDialog
from stories_app.ui.framing_dialog import FramingDialog
from stories_app.ui.shell_widgets import setup_tray
from stories_app.ui.theme import APP_QSS, PALETTE
from stories_app.ui.workers import CallableWorker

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


def _make_health_service(tmp: Path) -> health.HealthService:
    vault: dict[tuple[str, str], str] = {}
    return health.HealthService(
        env_path=tmp / ".env",
        video_dir=tmp / "cache",
        state_dir=tmp / "state",
        session_path=tmp / "state" / "session.json",
        db_path=tmp / "state" / "db.sqlite3",
        stories_module=None,
        which=lambda t: None if t == "rclone" else f"/bin/{t}",
        runner=lambda *a, **k: subprocess.CompletedProcess(a, 0, "ok\n", ""),
        password_get=lambda s, u: vault.get((s, u)),
        password_set=lambda s, u, p: vault.__setitem__((s, u), p),
        schedule_inspector=lambda: {
            "supported": True,
            "exists": True,
            "enabled": True,
            "last_result": 0,
        },
        login_fn=None,
    )


class AsyncUiWorkersTests(unittest.TestCase):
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
        (self.vdir / "video_a.mp4").write_bytes(b"video-bytes-a")
        conn = stories.database(self.db_path)
        stories.sync_files(conn, self.vdir)
        with conn:
            stories.ensure_cycle(conn)
        conn.close()
        self.now = datetime(2026, 12, 2, 10, 0, tzinfo=TZ)
        self.clock = Clock(lambda: self.now)

    def _pump_until(self, cond, timeout_ms: int = 5000) -> None:
        elapsed = 0
        while elapsed < timeout_ms:
            self.app.processEvents()
            if cond():
                return
            QTest.qWait(20)
            elapsed += 20
        self.fail("Timeout aguardando atualização assíncrona da UI")

    def _make_backend(self, *, drive_sync_fn=None) -> AppBackend:
        return AppBackend(
            db_path=self.db_path,
            video_dir=self.vdir,
            work_dir=self.wdir,
            thumb_dir=self.tdir,
            lock_path=self.base / "process.lock",
            session_path=self.session_path,
            clock=self.clock,
            drive_sync_fn=drive_sync_fn or (lambda: None),
            uploader=lambda s, t, m: type("S", (), {"pk": "pk-1"})(),
            schedule_inspector=lambda: {
                "supported": True,
                "task_name": "InstagramStoriesPessoal",
                "exists": True,
                "enabled": True,
                "state": "Ready",
                "last_run_at": None,
                "next_run_at": "2026-12-03T09:00:00-03:00",
                "last_result": 0,
                "timezone_mismatch": False,
                "stale": False,
                "error": None,
            },
            startup_toggle_fn=lambda enabled: enabled,
            health_service=_make_health_service(self.base),
            is_demo=True,
        )

    def test_config_tab_save_runs_task_time_fn_in_worker_with_progress_bar(
        self,
    ) -> None:
        svc = _make_health_service(self.base)
        svc.save(
            {
                "IG_USERNAME": "conta_demo",
                "POST_TIME": "09:00",
                "TIMEZONE": "America/Sao_Paulo",
                "DRIVE_ENABLED": "false",
                "DRIVE_REMOTE": "",
            }
        )
        main_tid = threading.get_ident()
        worker_tids: list[int] = []
        entered = threading.Event()
        release = threading.Event()

        def slow_task_time(hhmm: str) -> tuple[bool, str]:
            worker_tids.append(threading.get_ident())
            entered.set()
            release.wait(timeout=5)
            return True, f"Tarefa agendada passou a rodar às {hhmm}."

        cfg = ConfigTab(svc, task_time_fn=slow_task_time)
        self.addCleanup(cfg.wait)
        cfg.show()
        self._pump_until(lambda: cfg.ed_user.text() == "conta_demo")
        cfg.ed_time.setText("11:30")

        with patch.object(QMessageBox, "information") as info_mock:
            cfg._save()
            self.assertTrue(entered.wait(timeout=3))
            self.app.processEvents()
            self.assertTrue(cfg.save_progress_box.isVisible())
            self.assertEqual(cfg.save_progress.minimum(), 0)
            self.assertEqual(cfg.save_progress.maximum(), 0)
            self.assertFalse(cfg.btn_save.isEnabled())
            self.assertFalse(cfg.btn_revert.isEnabled())
            self.assertFalse(cfg.ed_user.isEnabled())
            self.assertIn("11:30", cfg.lbl_save_status.text())
            release.set()
            self._pump_until(
                lambda: (
                    not cfg.save_progress_box.isVisible()
                    and cfg.lbl_feedback.isVisible()
                )
            )

        info_mock.assert_not_called()
        self.assertEqual(len(worker_tids), 1)
        self.assertNotEqual(worker_tids[0], main_tid)
        self.assertFalse(cfg.save_progress_box.isVisible())
        self.assertFalse(cfg.btn_save.isEnabled())
        self.assertFalse(cfg.btn_revert.isEnabled())
        self.assertIn("11:30", cfg.lbl_feedback.text())
        cfg.ed_time.setText("12:00")
        self.assertTrue(cfg.btn_save.isEnabled())
        self.assertTrue(cfg.btn_revert.isEnabled())
        cfg.close()

    def test_diagnostics_run_offline_runs_in_worker_and_keeps_body_enabled(
        self,
    ) -> None:
        svc = _make_health_service(self.base)
        svc.save(
            {
                "IG_USERNAME": "conta_demo",
                "POST_TIME": "09:00",
                "TIMEZONE": "America/Sao_Paulo",
                "DRIVE_ENABLED": "true",
                "DRIVE_REMOTE": "gdrive:Pasta/Entrada",
            }
        )
        diag = DiagnosticsTab(svc)
        self.addCleanup(diag.wait)
        diag.show()

        # First populate cards so we can verify action buttons are disabled while body stays enabled
        diag.run_offline()
        diag.wait()
        self.app.processEvents()
        self.assertTrue(diag.results)
        self.assertTrue(diag._action_buttons)

        main_tid = threading.get_ident()
        worker_tids: list[int] = []
        entered = threading.Event()
        release = threading.Event()
        orig_offline = svc.offline

        def slow_offline(**kw):
            worker_tids.append(threading.get_ident())
            entered.set()
            release.wait(timeout=5)
            return orig_offline(**kw)

        with patch.object(svc, "offline", side_effect=slow_offline):
            diag.run_offline()
            self.assertTrue(entered.wait(timeout=3))
            self.app.processEvents()
            self.assertTrue(diag.progress.isVisible())
            self.assertEqual(diag.progress.minimum(), 0)
            self.assertEqual(diag.progress.maximum(), 0)
            self.assertFalse(diag.btn_run.isEnabled())
            self.assertFalse(diag.btn_login.isEnabled())
            self.assertTrue(diag.body.isEnabled())
            self.assertTrue(all(not b.isEnabled() for b in diag._action_buttons))
            release.set()
            self._pump_until(lambda: not diag.progress.isVisible())

        self.assertEqual(len(worker_tids), 1)
        self.assertNotEqual(worker_tids[0], main_tid)
        self.assertTrue(diag.btn_run.isEnabled())
        self.assertTrue(diag.btn_login.isEnabled())
        self.assertTrue(diag.body.isEnabled())
        self.assertTrue(all(b.isEnabled() for b in diag._action_buttons))
        diag.close()

    def test_diagnostics_start_requires_explicit_cancel_event_when_cancellable(
        self,
    ) -> None:
        svc = _make_health_service(self.base)
        diag = DiagnosticsTab(svc)
        self.addCleanup(diag.wait)
        diag.show()

        called = False

        def worker() -> str:
            nonlocal called
            called = True
            return "ok"

        with self.assertRaises(ValueError):
            diag._start(worker, lambda _: None, cancellable=True)

        self.assertFalse(called)
        self.assertIsNone(diag._worker)
        self.assertIsNone(diag._cancel_event)
        self.assertFalse(diag.progress_bar.isVisible())
        diag.close()

    def test_diagnostics_non_cancellable_flows_hide_cancel_button_and_complete(
        self,
    ) -> None:
        svc = _make_health_service(self.base)
        svc.save(
            {
                "IG_USERNAME": "conta_demo",
                "POST_TIME": "09:00",
                "TIMEZONE": "America/Sao_Paulo",
                "DRIVE_ENABLED": "false",
                "DRIVE_REMOTE": "",
            }
        )
        diag = DiagnosticsTab(svc)
        self.addCleanup(diag.wait)
        diag.show()

        # 1. run_all
        entered = threading.Event()
        release = threading.Event()
        offline_result = [
            health.CheckResult(
                "env", "Arquivo de configuração (.env)", health.OK, "Encontrado."
            )
        ]

        def slow_offline_all(**kw):
            entered.set()
            release.wait(timeout=5)
            return list(offline_result)

        with (
            patch.object(svc, "offline", side_effect=slow_offline_all),
            patch.object(svc, "active", return_value=[]),
        ):
            diag.run_all()
            self.assertTrue(entered.wait(timeout=3))
            self.app.processEvents()
            self.assertTrue(diag.progress_bar.isVisible())
            self.assertFalse(diag.progress_bar.btn_cancel.isVisible())
            self.assertIsNone(diag._cancel_event)
            release.set()
            self._pump_until(lambda: not diag.progress_bar.isVisible())
            self.assertTrue(diag.results)

        # 2. run_offline
        entered.clear()
        release.clear()

        def slow_offline_only(**kw):
            entered.set()
            release.wait(timeout=5)
            return list(offline_result)

        with patch.object(svc, "offline", side_effect=slow_offline_only):
            diag.run_offline()
            self.assertTrue(entered.wait(timeout=3))
            self.app.processEvents()
            self.assertTrue(diag.progress_bar.isVisible())
            self.assertFalse(diag.progress_bar.btn_cancel.isVisible())
            self.assertIsNone(diag._cancel_event)
            release.set()
            self._pump_until(lambda: not diag.progress_bar.isVisible())
            self.assertTrue(diag.results)

        # 3 & 4. register_task + chained _after_register_task
        reg_entered = threading.Event()
        reg_release = threading.Event()
        after_entered = threading.Event()
        after_release = threading.Event()
        registered_signals: list[bool] = []
        diag.task_registered.connect(lambda: registered_signals.append(True))

        def slow_register_task() -> tuple[bool, str]:
            reg_entered.set()
            reg_release.wait(timeout=5)
            return True, "Tarefa registrada."

        def slow_after_offline(**kw):
            after_entered.set()
            after_release.wait(timeout=5)
            return list(offline_result)

        with (
            patch.object(svc, "register_task", side_effect=slow_register_task),
            patch.object(svc, "offline", side_effect=slow_after_offline),
        ):
            diag.register_task()
            self.assertTrue(reg_entered.wait(timeout=3))
            self.app.processEvents()
            self.assertTrue(diag.progress_bar.isVisible())
            self.assertFalse(diag.progress_bar.btn_cancel.isVisible())
            self.assertIsNone(diag._cancel_event)
            reg_release.set()

            self._pump_until(after_entered.is_set)
            self.app.processEvents()
            self.assertEqual(len(registered_signals), 1)
            self.assertTrue(diag.progress_bar.isVisible())
            self.assertFalse(diag.progress_bar.btn_cancel.isVisible())
            self.assertIsNone(diag._cancel_event)
            after_release.set()
            self._pump_until(lambda: not diag.progress_bar.isVisible())

        # 5. run_login
        login_entered = threading.Event()
        login_release = threading.Event()
        login_signals: list[bool] = []
        diag.login_succeeded.connect(lambda: login_signals.append(True))

        def slow_login() -> health.CheckResult:
            login_entered.set()
            login_release.wait(timeout=5)
            return health.CheckResult(
                "ig_login", "Login no Instagram", health.OK, "Sessão válida."
            )

        with patch.object(svc, "login", side_effect=slow_login):
            diag.run_login()
            self.assertTrue(login_entered.wait(timeout=3))
            self.app.processEvents()
            self.assertTrue(diag.progress_bar.isVisible())
            self.assertFalse(diag.progress_bar.btn_cancel.isVisible())
            self.assertIsNone(diag._cancel_event)
            login_release.set()
            self._pump_until(lambda: not diag.progress_bar.isVisible())

        self.assertEqual(len(login_signals), 1)
        self.assertTrue(
            any(r.id == "ig_login" and r.status == health.OK for r in diag.results)
        )
        diag.close()

    def test_diagnostics_install_and_connect_drive_cancel_cooperatively(self) -> None:
        svc = _make_health_service(self.base)
        diag = DiagnosticsTab(svc)
        self.addCleanup(diag.wait)
        diag.show()

        # 1. install
        install_entered = threading.Event()
        install_events: list[threading.Event | None] = []

        def slow_install(
            tool: str, *, cancel_event: threading.Event | None = None
        ) -> tuple[bool, str]:
            install_events.append(cancel_event)
            install_entered.set()
            if cancel_event is not None:
                cancel_event.wait(timeout=5)
            return False, "Cancelado."

        with (
            patch.object(
                QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes
            ),
            patch.object(svc, "install_tool", side_effect=slow_install),
            patch.object(diag, "_after_fix") as mock_after_fix,
        ):
            diag.install("rclone")
            self.assertTrue(install_entered.wait(timeout=3))
            self.app.processEvents()
            self.assertTrue(diag.progress_bar.isVisible())
            self.assertTrue(diag.progress_bar.btn_cancel.isVisible())
            self.assertTrue(diag.progress_bar.btn_cancel.isEnabled())
            self.assertIsNotNone(install_events[0])
            self.assertIs(diag._cancel_event, install_events[0])

            diag.progress_bar.btn_cancel.click()
            self.assertTrue(install_events[0].is_set())
            self._pump_until(lambda: not diag.progress_bar.isVisible())

            self.assertEqual(diag.summary.text(), "Operação cancelada.")
            mock_after_fix.assert_not_called()

        # 2. connect_drive
        drive_entered = threading.Event()
        drive_events: list[threading.Event | None] = []

        def slow_connect_drive(
            *, cancel_event: threading.Event | None = None
        ) -> tuple[bool, str]:
            drive_events.append(cancel_event)
            drive_entered.set()
            if cancel_event is not None:
                cancel_event.wait(timeout=5)
            return False, "Cancelado."

        with (
            patch.object(
                QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes
            ),
            patch.object(svc, "connect_drive", side_effect=slow_connect_drive),
            patch.object(diag, "_after_fix") as mock_after_fix,
        ):
            diag.connect_drive()
            self.assertTrue(drive_entered.wait(timeout=3))
            self.app.processEvents()
            self.assertTrue(diag.progress_bar.isVisible())
            self.assertTrue(diag.progress_bar.btn_cancel.isVisible())
            self.assertTrue(diag.progress_bar.btn_cancel.isEnabled())
            self.assertIsNotNone(drive_events[0])
            self.assertIs(diag._cancel_event, drive_events[0])

            diag.progress_bar.btn_cancel.click()
            self.assertTrue(drive_events[0].is_set())
            self._pump_until(lambda: not diag.progress_bar.isVisible())

            self.assertEqual(diag.summary.text(), "Operação cancelada.")
            mock_after_fix.assert_not_called()

        diag.close()

    def test_mainwindow_busy_progress_bar_during_sync_pause_resume_and_resolve(
        self,
    ) -> None:
        main_tid = threading.get_ident()
        sync_tids: list[int] = []
        sync_entered = threading.Event()
        sync_release = threading.Event()

        def slow_sync() -> None:
            sync_tids.append(threading.get_ident())
            sync_entered.set()
            sync_release.wait(timeout=5)

        backend = self._make_backend(drive_sync_fn=slow_sync)

        with (
            patch.object(stories, "media_probe", return_value=_probe_vertical_ok()),
            patch.object(
                stories, "make_thumbnail", side_effect=lambda p, output_path=None: p
            ),
            patch.object(QMessageBox, "information"),
        ):
            win = MainWindow(backend, tray_available=False)
            self.addCleanup(win.shutdown_workers)
            win.show()
            self._pump_until(lambda: bool(win.snapshot))

            # 1. Sync shows busy progress card and disables conflicting actions including Ver vídeo
            win.trigger_sync()
            self.assertTrue(sync_entered.wait(timeout=3))
            self.app.processEvents()
            self.assertTrue(win.banners.busy_bar_card.isVisible())
            self.assertEqual(win.banners.busy_progress.minimum(), 0)
            self.assertEqual(win.banners.busy_progress.maximum(), 0)
            self.assertEqual(win.header.lbl_status_pill.text(), "Sincronizando")
            self.assertFalse(win.header.btn_sync.isEnabled())
            self.assertFalse(win.header.btn_pause.isEnabled())
            self.assertFalse(win.next_tab.btn_publish.isEnabled())
            self.assertFalse(win.next_tab.btn_frame.isEnabled())
            self.assertFalse(win.next_tab.btn_watch.isEnabled())
            self.assertFalse(win.footer.chk_startup.isEnabled())
            sync_release.set()
            self._pump_until(lambda: not win._busy)
            self.assertFalse(win.banners.busy_bar_card.isVisible())
            self.assertNotEqual(sync_tids[0], main_tid)

            # 2. Pause runs off main thread with busy bar
            pause_tids: list[int] = []
            pause_entered = threading.Event()
            pause_release = threading.Event()
            orig_pause = backend.pause_until

            def slow_pause(day_iso: str) -> dict:
                pause_tids.append(threading.get_ident())
                pause_entered.set()
                pause_release.wait(timeout=5)
                return orig_pause(day_iso)

            with (
                patch.object(backend, "pause_until", side_effect=slow_pause),
                patch.object(
                    PauseDialog, "exec", return_value=QDialog.DialogCode.Accepted
                ),
                patch.object(
                    PauseDialog, "selected_iso_day", return_value="2026-12-06"
                ),
            ):
                win.trigger_pause_or_resume()
                self.assertTrue(pause_entered.wait(timeout=3))
                self.app.processEvents()
                self.assertTrue(win.banners.busy_bar_card.isVisible())
                pause_release.set()
                self._pump_until(
                    lambda: (
                        not win._busy
                        and bool((win.snapshot.get("pause") or {}).get("active"))
                    )
                )
            self.assertNotEqual(pause_tids[0], main_tid)

            # 3. Resume runs off main thread with busy bar
            resume_tids: list[int] = []
            resume_entered = threading.Event()
            resume_release = threading.Event()
            orig_resume = backend.resume

            def slow_resume() -> dict:
                resume_tids.append(threading.get_ident())
                resume_entered.set()
                resume_release.wait(timeout=5)
                return orig_resume()

            with patch.object(backend, "resume", side_effect=slow_resume):
                win.trigger_pause_or_resume()
                self.assertTrue(resume_entered.wait(timeout=3))
                self.app.processEvents()
                self.assertTrue(win.banners.busy_bar_card.isVisible())
                resume_release.set()
                self._pump_until(
                    lambda: (
                        not win._busy
                        and not bool((win.snapshot.get("pause") or {}).get("active"))
                    )
                )
            self.assertNotEqual(resume_tids[0], main_tid)

            # 4. Resolve runs off main thread with busy bar
            resolve_tids: list[int] = []
            resolve_entered = threading.Event()
            resolve_release = threading.Event()

            def slow_resolve(attempt_id: int, resolution: str) -> dict:
                resolve_tids.append(threading.get_ident())
                resolve_entered.set()
                resolve_release.wait(timeout=5)
                return {"ok": True, "message": "Resolvido"}

            with (
                patch.object(backend, "resolve", side_effect=slow_resolve),
                patch.object(
                    ResolveAttemptDialog,
                    "exec",
                    return_value=QDialog.DialogCode.Accepted,
                ),
                patch.object(
                    ResolveAttemptDialog,
                    "__init__",
                    lambda dlg, att, parent=None: (
                        QDialog.__init__(dlg, parent),
                        setattr(dlg, "chosen_resolution", "not-posted"),
                    )[0],
                ),
            ):
                win._open_resolve_dialog({"id": 42, "filename": "video_a.mp4"})
                self.assertTrue(resolve_entered.wait(timeout=3))
                self.app.processEvents()
                self.assertTrue(win.banners.busy_bar_card.isVisible())
                resolve_release.set()
                self._pump_until(lambda: not win._busy)
            self.assertNotEqual(resolve_tids[0], main_tid)
            win.close()

    def test_open_framing_dialog_postprocesses_in_worker_with_loading_bar(self) -> None:
        backend = self._make_backend()
        main_tid = threading.get_ident()
        worker_tids: list[int] = []
        entered = threading.Event()
        release = threading.Event()

        framed_dir = self.wdir / "framed"
        framed_dir.mkdir(parents=True, exist_ok=True)
        copy_path = framed_dir / "framed_copy.mp4"
        copy_path.write_bytes(b"framed-copy-bytes")
        thumb_path = self.tdir / "framed_thumb.png"
        self.tdir.mkdir(parents=True, exist_ok=True)
        img = QImage(90, 160, QImage.Format.Format_RGB32)
        img.fill(0x224466)
        img.save(str(thumb_path))

        fake_copy = FramedCopyResult(
            original_sha256="a" * 64,
            copy_path=copy_path,
            copy_sha256="b" * 64,
            mode="fill",
            offset=0.0,
            width=1080,
            height=1920,
            duration=10.0,
            has_audio=True,
        )

        def slow_load_thumb(fc: FramedCopyResult) -> str:
            worker_tids.append(threading.get_ident())
            entered.set()
            release.wait(timeout=5)
            return str(thumb_path)

        def tracked_protected_hashes() -> set[str]:
            worker_tids.append(threading.get_ident())
            return set()

        with (
            patch.object(stories, "media_probe", return_value=_probe_vertical_ok()),
            patch.object(
                stories, "make_thumbnail", side_effect=lambda p, output_path=None: p
            ),
            patch.object(backend, "load_framed_thumb", side_effect=slow_load_thumb),
            patch.object(
                backend, "protected_framed_hashes", side_effect=tracked_protected_hashes
            ),
        ):
            win = MainWindow(backend, tray_available=False)
            self.addCleanup(win.shutdown_workers)
            win.show()
            self._pump_until(lambda: bool(win.snapshot))

            fake_dlg = type(
                "FakeDlg",
                (),
                {
                    "exec": lambda self: QDialog.DialogCode.Accepted,
                    "result_copy": fake_copy,
                },
            )()
            with patch(
                "stories_app.ui.app.FramingDialog", return_value=fake_dlg
            ) as mock_cls:
                mock_cls.DialogCode = QDialog.DialogCode
                win._open_framing_dialog()

            self.assertTrue(entered.wait(timeout=3))
            self.app.processEvents()
            self.assertTrue(win.next_tab.framing_progress_box.isVisible())
            self.assertFalse(win.next_tab.btn_frame.isEnabled())
            self.assertFalse(win.next_tab.btn_publish.isEnabled())
            release.set()
            self._pump_until(lambda: not win._framing_busy)

            self.assertFalse(win.next_tab.framing_progress_box.isVisible())
            self.assertIsNotNone(win.framed_thumb)
            self.assertFalse(win.framed_thumb.isNull())
            self.assertEqual(len(worker_tids), 2)
            self.assertTrue(all(tid != main_tid for tid in worker_tids))
            win.close()

    def test_snapshot_worker_coalescing_and_stale_request_id_dropped(self) -> None:
        backend = self._make_backend()
        calls: list[tuple[int, str]] = []
        first_entered = threading.Event()
        first_release = threading.Event()
        orig_load = backend.load_snapshot

        def gated_load(*, page=1, page_size=20, status_filter=None, date_filter=None):
            calls.append((page, str(status_filter or "all")))
            if len(calls) == 1:
                first_entered.set()
                first_release.wait(timeout=5)
            return orig_load(
                page=page,
                page_size=page_size,
                status_filter=status_filter,
                date_filter=date_filter,
            )

        with (
            patch.object(stories, "media_probe", return_value=_probe_vertical_ok()),
            patch.object(
                stories, "make_thumbnail", side_effect=lambda p, output_path=None: p
            ),
            patch.object(backend, "load_snapshot", side_effect=gated_load),
        ):
            win = MainWindow(backend, tray_available=False)
            self.addCleanup(win.shutdown_workers)
            win.show()
            self.assertTrue(first_entered.wait(timeout=3))

            # Trigger multiple overlapping snapshot refreshes while worker 1 is still in flight
            win.history_page = 2
            req2 = win.refresh_snapshot()
            win.history_tab.cmb_status.blockSignals(True)
            win.history_tab.cmb_status.setCurrentIndex(
                win.history_tab.cmb_status.findData("posted")
            )
            win.history_tab.cmb_status.blockSignals(False)
            win.history_page = 1
            req3 = win.refresh_snapshot()
            self.assertGreater(req3, req2)
            self.assertTrue(win._snapshot_pending)

            first_release.set()
            self._pump_until(lambda: win._applied_snapshot_seq == req3)

            # Overlapping requests coalesced into just 2 load_snapshot calls total (initial + latest)
            self.assertEqual(len(calls), 2)
            self.assertEqual(calls[1], (1, "posted"))
            self.assertEqual(win.snapshot["history"]["status_filter"], "posted")

            # Directly simulate an out-of-order completion with a lower request ID: must NOT overwrite newer state
            stale_snap = dict(win.snapshot)
            stale_snap["headline"] = "STALE_HEADLINE"
            stale_snap["history"] = dict(
                win.snapshot["history"], status_filter="failed", page=99
            )
            win._apply_snapshot(stale_snap, None, None, request_id=req2)
            self.assertNotEqual(win.snapshot.get("headline"), "STALE_HEADLINE")
            self.assertEqual(win.snapshot["history"]["status_filter"], "posted")
            win.close()

    def test_diagnostics_cancel_defaults_and_neutral_summary_reset(self) -> None:
        svc = _make_health_service(self.base)
        svc.save(
            {
                "IG_USERNAME": "conta_demo",
                "POST_TIME": "09:00",
                "TIMEZONE": "America/Sao_Paulo",
                "DRIVE_ENABLED": "false",
                "DRIVE_REMOTE": "",
            }
        )
        diag = DiagnosticsTab(svc)
        self.addCleanup(diag.wait)
        diag.show()

        def _assert_neutral_summary() -> None:
            ss = diag.summary.styleSheet()
            self.assertNotIn(PALETTE["danger"], ss)
            self.assertNotIn(PALETTE["success"], ss)
            self.assertNotIn(PALETTE["attention"], ss)

        def _seed_colored_summary() -> None:
            diag.summary.setStyleSheet(
                f"font-size: 12pt; font-weight: 600; padding: 4px 2px; color: {PALETTE['danger']};"
            )

        # 1. Non-cancellable methods hide btn_cancel and reset summary color while running
        non_cancellable_cases = [
            (
                "run_all",
                "offline",
                lambda: diag.run_all(),
                [health.CheckResult("ok", "Ok", health.OK, "ok")],
            ),
            (
                "run_offline",
                "offline",
                lambda: diag.run_offline(),
                [health.CheckResult("ok", "Ok", health.OK, "ok")],
            ),
            (
                "register_task",
                "register_task",
                lambda: diag.register_task(),
                (True, "ok"),
            ),
            (
                "_after_register_task",
                "offline",
                lambda: diag._after_register_task((True, "ok")),
                [health.CheckResult("ok", "Ok", health.OK, "ok")],
            ),
            (
                "run_login",
                "login",
                lambda: diag.run_login(),
                health.CheckResult("ig_login", "Login", health.OK, "ok"),
            ),
        ]
        for name, target_attr, trigger, ret in non_cancellable_cases:
            with self.subTest(method=name):
                _seed_colored_summary()
                entered = threading.Event()
                release = threading.Event()

                def _slow(*_a, _entered=entered, _release=release, _ret=ret, **_kw):
                    _entered.set()
                    _release.wait(timeout=5)
                    return _ret

                patch_ctx = [
                    patch.object(svc, target_attr, side_effect=_slow),
                    patch.object(svc, "active", return_value=[]),
                ]
                if target_attr != "offline":
                    patch_ctx.append(
                        patch.object(
                            svc,
                            "offline",
                            return_value=[
                                health.CheckResult("ok", "Ok", health.OK, "ok")
                            ],
                        )
                    )
                with patch_ctx[0], patch_ctx[1]:
                    if len(patch_ctx) == 3:
                        patch_ctx[2].start()
                    try:
                        trigger()
                        self.assertTrue(entered.wait(timeout=3))
                        self.app.processEvents()
                        self.assertTrue(diag.progress_bar.isVisible())
                        self.assertFalse(diag.progress_bar.btn_cancel.isVisible())
                        _assert_neutral_summary()
                        release.set()
                        self._pump_until(lambda: not diag.progress_bar.isVisible())
                        diag.wait()
                    finally:
                        if len(patch_ctx) == 3:
                            patch_ctx[2].stop()

        # 2. Cancellable methods (install, connect_drive) show btn_cancel and set cancel_event
        for name, target_attr, trigger in (
            ("install", "install_tool", lambda: diag.install("rclone")),
            ("connect_drive", "connect_drive", lambda: diag.connect_drive()),
        ):
            with self.subTest(cancellable_method=name):
                _seed_colored_summary()
                entered = threading.Event()
                seen_events: list[threading.Event] = []

                def _cancellable(
                    *_a, cancel_event=None, _entered=entered, _seen=seen_events, **_kw
                ):
                    assert cancel_event is not None
                    _seen.append(cancel_event)
                    _entered.set()
                    cancel_event.wait(timeout=5)
                    return False, "Cancelado"

                with (
                    patch.object(
                        QMessageBox,
                        "question",
                        return_value=QMessageBox.StandardButton.Yes,
                    ),
                    patch.object(svc, target_attr, side_effect=_cancellable),
                    patch.object(diag, "show_help"),
                ):
                    trigger()
                    self.assertTrue(entered.wait(timeout=3))
                    self.app.processEvents()
                    self.assertTrue(diag.progress_bar.isVisible())
                    self.assertTrue(diag.progress_bar.btn_cancel.isVisible())
                    _assert_neutral_summary()
                    diag.progress_bar.btn_cancel.click()
                    self._pump_until(lambda: not diag.progress_bar.isVisible())
                    diag.wait()
                    self.assertEqual(len(seen_events), 1)
                    self.assertTrue(seen_events[0].is_set())

        diag.close()

    def test_config_tab_schedule_failures_route_to_danger_lbl_error(self) -> None:
        svc = _make_health_service(self.base)
        svc.save(
            {
                "IG_USERNAME": "conta_demo",
                "POST_TIME": "09:00",
                "TIMEZONE": "America/Sao_Paulo",
                "DRIVE_ENABLED": "false",
                "DRIVE_REMOTE": "",
            }
        )
        cfg = ConfigTab(svc, task_time_fn=lambda _t: (False, "acesso negado"))
        self.addCleanup(cfg.wait)
        cfg.show()
        # load() é assíncrono: espera o usuário carregado antes de salvar (senão a validação falha)
        self._pump_until(lambda: cfg.ed_user.text() == "conta_demo")

        # 1. task_time_fn returns (False, detail)
        cfg.ed_time.setText("10:15")
        warnings: list[str] = []
        with patch.object(
            QMessageBox,
            "warning",
            side_effect=lambda *args: warnings.append(str(args[2])),
        ):
            cfg._save()
            self._pump_until(lambda: len(warnings) == 1)
        self.assertTrue(cfg.lbl_error.isVisible())
        self.assertIn(PALETTE["danger"], cfg.lbl_error.styleSheet())
        self.assertIn("acesso negado", cfg.lbl_error.text())
        self.assertFalse(cfg.lbl_feedback.isVisible())

        # 2. task_time_fn raises exception -> _on_task_time_failed
        cfg.task_time_fn = lambda _t: (_ for _ in ()).throw(
            RuntimeError("schtasks falhou")
        )
        cfg.ed_time.setText("11:45")
        with patch.object(
            QMessageBox,
            "warning",
            side_effect=lambda *args: warnings.append(str(args[2])),
        ):
            cfg._save()
            self._pump_until(lambda: len(warnings) == 2)
        self.assertTrue(cfg.lbl_error.isVisible())
        self.assertIn(PALETTE["danger"], cfg.lbl_error.styleSheet())
        self.assertIn("schtasks falhou", cfg.lbl_error.text())
        self.assertFalse(cfg.lbl_feedback.isVisible())
        cfg.close()

    def test_config_tab_keeps_schedule_sync_when_password_save_fails(self) -> None:
        svc = _make_health_service(self.base)
        svc.save(
            {
                "IG_USERNAME": "conta_demo",
                "POST_TIME": "09:00",
                "TIMEZONE": "America/Sao_Paulo",
                "DRIVE_ENABLED": "false",
                "DRIVE_REMOTE": "",
            }
        )
        task_calls: list[str] = []
        busy_on_saved: list[bool] = []
        events: list[str] = []

        def ok_task_time(hhmm: str) -> tuple[bool, str]:
            task_calls.append(hhmm)
            return True, f"Tarefa agendada passou a rodar às {hhmm}."

        cfg = ConfigTab(svc, task_time_fn=ok_task_time)
        self.addCleanup(cfg.wait)
        feedback_events: list[tuple[str, str]] = []
        cfg.controller.feedback_requested.connect(
            lambda msg, tone, _ms: feedback_events.append((msg, tone))
        )
        cfg.saved.connect(
            lambda: (
                busy_on_saved.append(cfg.controller.is_busy),
                events.append("saved"),
            )
        )
        cfg.show()
        self._pump_until(lambda: cfg.ed_user.text() == "conta_demo")

        with patch.object(
            svc, "save_password", side_effect=RuntimeError("keyring bloqueado")
        ):
            # 1. Password fails, POST_TIME changes, task_time_fn succeeds
            cfg.ed_time.setText("10:30")
            cfg.ed_pwd.setText("nova-senha")
            cfg._save()
            self._pump_until(lambda: len(busy_on_saved) == 1 and not cfg._saving)
            self.assertEqual(task_calls, ["10:30"])
            self.assertEqual(busy_on_saved, [False])
            self.assertTrue(cfg.lbl_pwd_error.isVisible())
            self.assertIn("keyring bloqueado", cfg.lbl_pwd_error.text())
            self.assertFalse(cfg.lbl_feedback.isVisible())
            self.assertEqual(len(feedback_events), 1)
            self.assertEqual(feedback_events[0][1], "attention")
            self.assertIn("10:30", feedback_events[0][0])
            self.assertIn("senha não foi guardada", feedback_events[0][0])

            # 2. Password fails and task_time_fn returns (False, detail)
            def fail_task_time(hhmm: str) -> tuple[bool, str]:
                task_calls.append(hhmm)
                return False, "acesso negado"

            cfg.task_time_fn = fail_task_time
            events.clear()
            warnings: list[str] = []
            cfg.ed_time.setText("11:15")
            cfg.ed_pwd.setText("outra-senha")
            with patch.object(
                QMessageBox,
                "warning",
                side_effect=lambda *args: (
                    events.append("warning"),
                    warnings.append(str(args[2])),
                ),
            ):
                cfg._save()
                self._pump_until(lambda: len(warnings) == 1 and not cfg._saving)
            self.assertEqual(task_calls, ["10:30", "11:15"])
            self.assertEqual(busy_on_saved, [False, False])
            self.assertEqual(events, ["saved", "warning"])
            self.assertTrue(cfg.lbl_pwd_error.isVisible())
            self.assertIn("keyring bloqueado", cfg.lbl_pwd_error.text())
            self.assertTrue(cfg.lbl_error.isVisible())
            self.assertIn("acesso negado", cfg.lbl_error.text())

            # 3. Password fails and task_time_fn raises exception
            def raise_task_time(hhmm: str) -> tuple[bool, str]:
                task_calls.append(hhmm)
                raise RuntimeError("schtasks erro")

            cfg.task_time_fn = raise_task_time
            events.clear()
            cfg.ed_time.setText("12:00")
            cfg.ed_pwd.setText("terceira-senha")
            with patch.object(
                QMessageBox,
                "warning",
                side_effect=lambda *args: (
                    events.append("warning"),
                    warnings.append(str(args[2])),
                ),
            ):
                cfg._save()
                self._pump_until(lambda: len(warnings) == 2 and not cfg._saving)
            self.assertEqual(task_calls, ["10:30", "11:15", "12:00"])
            self.assertEqual(busy_on_saved, [False, False, False])
            self.assertEqual(events, ["saved", "warning"])
            self.assertTrue(cfg.lbl_pwd_error.isVisible())
            self.assertIn("keyring bloqueado", cfg.lbl_pwd_error.text())
            self.assertTrue(cfg.lbl_error.isVisible())
            self.assertIn("schtasks erro", cfg.lbl_error.text())

        cfg.close()

    def test_framing_dialog_render_locks_primary_button_and_cancel_failure_states(
        self,
    ) -> None:
        opened: list[Path] = []
        dlg = FramingDialog(
            self.vdir / "video_a.mp4",
            "video_a.mp4",
            "a" * 64,
            {"width": 1280, "height": 720, "orientation": "horizontal"},
            QPixmap(160, 90),
            out_dir=self.wdir / "framed",
            open_video_fn=opened.append,
        )
        self.addCleanup(dlg._stop_worker)
        self.addCleanup(dlg.close)
        dlg.show()
        self.app.processEvents()

        def _assert_single_primary(expected_primary) -> None:
            names = [dlg.btn_render.objectName(), dlg.btn_apply.objectName()]
            self.assertEqual(
                names.count("PrimaryButton"),
                1,
                f"Expected single PrimaryButton, got {names}",
            )
            self.assertEqual(expected_primary.objectName(), "PrimaryButton")

        # Initial: btn_render is the sole PrimaryButton
        _assert_single_primary(dlg.btn_render)
        dlg.rb_fill.setChecked(True)
        self.app.processEvents()
        self.assertTrue(dlg.offset_slider.isEnabled())

        fake_copy = FramedCopyResult(
            original_sha256="a" * 64,
            copy_path=self.wdir / "framed" / "copy.mp4",
            copy_sha256="c" * 64,
            mode="fill",
            offset=0.0,
            width=1080,
            height=1920,
            duration=8.0,
            has_audio=True,
        )

        # 1. During render: controls locked; on done: controls restored & btn_apply promoted
        entered = threading.Event()
        release = threading.Event()

        def _slow_render(*_a, **_kw):
            entered.set()
            release.wait(timeout=5)
            return fake_copy

        with patch(
            "stories_app.ui.framing_dialog.render_framed_copy", side_effect=_slow_render
        ):
            dlg._start_render()
            self.assertTrue(entered.wait(timeout=3))
            self.app.processEvents()
            self.assertFalse(dlg.rb_fit.isEnabled())
            self.assertFalse(dlg.rb_fill.isEnabled())
            self.assertFalse(dlg.offset_slider.isEnabled())
            self.assertFalse(dlg.btn_preview_copy.isEnabled())
            self.assertTrue(dlg.btn_cancel_render.isVisible())
            self.assertTrue(dlg.btn_cancel_render.isEnabled())
            self.assertEqual(dlg.status_label.styleSheet(), "")
            _assert_single_primary(dlg.btn_render)

            release.set()
            self._pump_until(lambda: dlg.result_copy is not None)

        self.assertTrue(dlg.rb_fit.isEnabled())
        self.assertTrue(dlg.rb_fill.isEnabled())
        self.assertTrue(dlg.offset_slider.isEnabled())
        self.assertTrue(dlg.btn_preview_copy.isEnabled())
        self.assertTrue(dlg.btn_preview_copy.isVisible())
        self.assertTrue(dlg.btn_apply.isEnabled())
        _assert_single_primary(dlg.btn_apply)
        self.assertIn(PALETTE["success"], dlg.status_label.styleSheet())

        # 2. Control change demotes btn_apply, restores btn_render as PrimaryButton, resets status style
        dlg.offset_slider.setValue(25)
        self.app.processEvents()
        self.assertIsNone(dlg.result_copy)
        self.assertFalse(dlg.btn_apply.isEnabled())
        _assert_single_primary(dlg.btn_render)
        self.assertEqual(dlg.status_label.styleSheet(), "")

        # 3. Cancel disables btn_cancel_render immediately, hides progress, resets status style;
        #    failure hides progress, restores controls, and shows red danger text
        entered2 = threading.Event()
        release2 = threading.Event()

        def _failing_render(*_a, cancel_event=None, **_kw):
            entered2.set()
            release2.wait(timeout=5)
            raise RuntimeError("ffmpeg cancelado")

        with patch(
            "stories_app.ui.framing_dialog.render_framed_copy",
            side_effect=_failing_render,
        ):
            dlg._start_render()
            self.assertTrue(entered2.wait(timeout=3))
            self.app.processEvents()
            dlg.btn_cancel_render.click()
            self.app.processEvents()
            self.assertFalse(dlg.btn_cancel_render.isEnabled())
            self.assertFalse(dlg.progress.isVisible())
            self.assertEqual(dlg.status_label.styleSheet(), "")

            release2.set()
            self._pump_until(lambda: dlg.btn_render.isEnabled())

        self.assertFalse(dlg.progress.isVisible())
        self.assertTrue(dlg.rb_fit.isEnabled())
        self.assertTrue(dlg.rb_fill.isEnabled())
        self.assertTrue(dlg.offset_slider.isEnabled())
        self.assertTrue(dlg.btn_preview_copy.isEnabled())
        self.assertFalse(dlg.btn_preview_copy.isVisible())
        self.assertIn(PALETTE["danger"], dlg.status_label.styleSheet())
        _assert_single_primary(dlg.btn_render)

    def test_mainwindow_status_pill_and_next_badge_use_update_badge_semantic_colors(
        self,
    ) -> None:
        backend = self._make_backend()
        with (
            patch.object(stories, "media_probe", return_value=_probe_vertical_ok()),
            patch.object(
                stories, "make_thumbnail", side_effect=lambda p, output_path=None: p
            ),
        ):
            win = MainWindow(backend, tray_available=False)
            self.addCleanup(win.shutdown_workers)
            win.show()
            self._pump_until(lambda: bool(win.snapshot))

            # Busy syncing state updates status pill via update_badge (11px pill radius)
            win._set_busy(True, "Sincronizando…", syncing=True)
            self.assertIn(
                "border-radius: 11px;", win.header.lbl_status_pill.styleSheet()
            )
            self.assertIn(PALETTE["scheduled"], win.header.lbl_status_pill.styleSheet())
            win._set_busy(False)

            base_snap = dict(win.snapshot)
            cases = [
                ("ready", "Pronto", PALETTE["success"], PALETTE["success_bg"]),
                ("paused", "Pausado", PALETTE["paused"], PALETTE["paused_bg"]),
                (
                    "needs_attention",
                    "Atenção",
                    PALETTE["attention"],
                    PALETTE["attention_bg"],
                ),
            ]
            for state, label, fg, bg in cases:
                with self.subTest(tray_state=state):
                    snap = dict(base_snap, tray_state=state, tray_label=label)
                    win.header.update_status_badge(snap)
                    win._update_next_tab(snap)
                    for badge in (
                        win.header.lbl_status_pill,
                        win.next_tab.lbl_next_badge,
                    ):
                        ss = badge.styleSheet()
                        self.assertIn("border-radius: 11px;", ss)
                        self.assertIn(fg, ss)
                        self.assertIn(bg, ss)

            # Empty queue uses neutral semantic colors via update_badge
            empty_snap = dict(
                base_snap,
                next_candidate=None,
                tray_state="no_videos",
                tray_label="Sem vídeos",
            )
            win.header.update_status_badge(empty_snap)
            win._update_next_tab(empty_snap)
            for badge in (win.header.lbl_status_pill, win.next_tab.lbl_next_badge):
                ss = badge.styleSheet()
                self.assertIn("border-radius: 11px;", ss)
                self.assertIn(PALETTE["text_secondary"], ss)
                self.assertIn(PALETTE["surface_alt"], ss)

            win.close()

    def test_callable_worker_emits_completed_off_main_thread(self) -> None:
        main_tid = threading.get_ident()
        worker_tids: list[int] = []
        results: list[object] = []
        errors: list[str] = []

        def work() -> dict[str, int]:
            worker_tids.append(threading.get_ident())
            return {"count": 42}

        worker = CallableWorker(work)
        worker.completed.connect(results.append)
        worker.failed.connect(errors.append)
        worker.start()
        self.addCleanup(worker.wait)
        self._pump_until(lambda: len(results) == 1)
        worker.wait()

        self.assertEqual(results, [{"count": 42}])
        self.assertEqual(errors, [])
        self.assertEqual(len(worker_tids), 1)
        self.assertNotEqual(worker_tids[0], main_tid)

    def test_callable_worker_emits_failed_on_exception(self) -> None:
        results: list[object] = []
        errors: list[str] = []

        def boom() -> object:
            raise RuntimeError("falha simulada no worker")

        worker = CallableWorker(boom)
        worker.completed.connect(results.append)
        worker.failed.connect(errors.append)
        worker.start()
        self.addCleanup(worker.wait)
        self._pump_until(lambda: len(errors) == 1)
        worker.wait()

        self.assertEqual(results, [])
        self.assertEqual(errors, ["falha simulada no worker"])

    def test_health_service_has_password_with_username_skips_env_read(self) -> None:
        svc = _make_health_service(self.base)
        svc.save(
            {
                "IG_USERNAME": "conta_demo",
                "POST_TIME": "09:00",
                "TIMEZONE": "America/Sao_Paulo",
                "DRIVE_ENABLED": "false",
                "DRIVE_REMOTE": "",
            }
        )
        svc.save_password("segredo", username="conta_demo")

        with patch.object(
            svc,
            "settings",
            side_effect=AssertionError("settings() não deveria ser chamado"),
        ):
            self.assertTrue(svc.has_password(username="conta_demo"))
            self.assertTrue(svc.has_password("@conta_demo"))
            self.assertFalse(svc.has_password(username="outro_usuario"))
            self.assertFalse(svc.has_password(username=""))

        self.assertTrue(svc.has_password())

    def test_snapshot_apply_busy_toggle_and_framing_do_zero_main_thread_io(
        self,
    ) -> None:
        svc = _make_health_service(self.base)
        svc.save(
            {
                "IG_USERNAME": "conta_demo",
                "POST_TIME": "09:00",
                "TIMEZONE": "America/Sao_Paulo",
                "DRIVE_ENABLED": "false",
                "DRIVE_REMOTE": "",
            }
        )
        svc.save_password("segredo", username="conta_demo")

        main_tid = threading.get_ident()
        io_events: list[tuple[str, int]] = []
        orig_settings = svc.settings
        orig_has_pwd = svc.has_password
        orig_iterdir = Path.iterdir

        def tracked_settings():
            io_events.append(("settings", threading.get_ident()))
            return orig_settings()

        def tracked_has_pwd(username=None):
            io_events.append(("has_password", threading.get_ident()))
            return orig_has_pwd(username=username)

        def tracked_iterdir(path_self: Path):
            if path_self == self.vdir:
                io_events.append(("iterdir", threading.get_ident()))
            return orig_iterdir(path_self)

        backend = AppBackend(
            db_path=self.db_path,
            video_dir=self.vdir,
            work_dir=self.wdir,
            thumb_dir=self.tdir,
            lock_path=self.base / "process.lock",
            session_path=self.session_path,
            clock=self.clock,
            drive_sync_fn=lambda: None,
            uploader=lambda s, t, m: type("S", (), {"pk": "pk-1"})(),
            schedule_inspector=lambda: {
                "supported": True,
                "task_name": "InstagramStoriesPessoal",
                "exists": True,
                "enabled": True,
                "state": "Ready",
                "last_run_at": None,
                "next_run_at": "2026-12-03T09:00:00-03:00",
                "last_result": 0,
                "timezone_mismatch": False,
                "stale": False,
                "error": None,
            },
            startup_toggle_fn=lambda enabled: enabled,
            health_service=svc,
            is_demo=False,
        )

        with (
            patch.object(stories, "media_probe", return_value=_probe_vertical_ok()),
            patch.object(
                stories, "make_thumbnail", side_effect=lambda p, output_path=None: p
            ),
            patch.object(svc, "settings", side_effect=tracked_settings),
            patch.object(svc, "has_password", side_effect=tracked_has_pwd),
            patch.object(Path, "iterdir", tracked_iterdir),
        ):
            win = MainWindow(backend, tray_available=False)
            self.addCleanup(win.shutdown_workers)
            win.show()
            self._pump_until(lambda: bool(win.snapshot))
            win.config_tab.wait()
            self.app.processEvents()

            # Initial load ran entirely off the main thread
            main_thread_io = [ev for ev in io_events if ev[1] == main_tid]
            self.assertEqual(
                main_thread_io,
                [],
                f"I/O síncrono na thread principal: {main_thread_io}",
            )
            self.assertIsNotNone(win.snapshot.get("setup_state"))
            self.assertTrue(win.next_tab.onboarding.setup_card.isHidden())

            # Subsequent UI refreshes, busy toggles, and framing callbacks must do ZERO I/O
            io_events.clear()
            win._apply_snapshot(win.snapshot, None, None)
            win._set_busy(True, "Teste")
            win._set_busy(False)
            win._on_framing_postprocess_done({"framed_copy": None, "thumb_file": None})
            self.assertEqual(
                io_events, [], f"UI callbacks executaram I/O inesperado: {io_events}"
            )
            win.close()

        # Demo mode must skip setup_state I/O even in load_snapshot
        demo_backend = self._make_backend()
        demo_svc = demo_backend.health_service
        with (
            patch.object(stories, "media_probe", return_value=_probe_vertical_ok()),
            patch.object(
                stories, "make_thumbnail", side_effect=lambda p, output_path=None: p
            ),
            patch.object(
                demo_svc,
                "settings",
                side_effect=AssertionError("demo não deve ler .env"),
            ),
            patch.object(
                demo_svc,
                "has_password",
                side_effect=AssertionError("demo não deve consultar cofre"),
            ),
        ):
            snap, _thumb, _notif = demo_backend.load_snapshot()
            self.assertIsNone(snap.get("setup_state"))

    def test_config_tab_offloads_load_save_password_and_zero_keystroke_io(self) -> None:
        svc = _make_health_service(self.base)
        svc.save(
            {
                "IG_USERNAME": "conta_demo",
                "POST_TIME": "09:00",
                "TIMEZONE": "America/Sao_Paulo",
                "DRIVE_ENABLED": "false",
                "DRIVE_REMOTE": "",
            }
        )
        svc.save_password("senha-inicial", username="conta_demo")

        main_tid = threading.get_ident()
        tids: dict[str, list[int]] = {
            "settings": [],
            "has_password": [],
            "save": [],
            "save_password": [],
        }
        orig_settings = svc.settings
        orig_has_pwd = svc.has_password
        orig_save = svc.save
        orig_save_pwd = svc.save_password

        save_entered = threading.Event()
        save_release = threading.Event()
        pwd_entered = threading.Event()
        pwd_release = threading.Event()

        def tracked_settings():
            tids["settings"].append(threading.get_ident())
            return orig_settings()

        def tracked_has_pwd(username=None):
            tids["has_password"].append(threading.get_ident())
            return orig_has_pwd(username=username)

        def tracked_save(values):
            tids["save"].append(threading.get_ident())
            save_entered.set()
            save_release.wait(timeout=5)
            return orig_save(values)

        def tracked_save_pwd(password, *, username=None):
            tids["save_password"].append(threading.get_ident())
            pwd_entered.set()
            pwd_release.wait(timeout=5)
            return orig_save_pwd(password, username=username)

        with (
            patch.object(svc, "settings", side_effect=tracked_settings),
            patch.object(svc, "has_password", side_effect=tracked_has_pwd),
            patch.object(svc, "save", side_effect=tracked_save),
            patch.object(svc, "save_password", side_effect=tracked_save_pwd),
        ):
            cfg = ConfigTab(svc)
            self.addCleanup(cfg.wait)
            cfg.show()
            self._pump_until(lambda: cfg.ed_user.text() == "conta_demo")
            self.assertEqual(cfg.lbl_pwd.text(), "Guardada no cofre do Windows.")

            # Reloading should update _refresh_password_label only once (signals blocked on ed_user)
            refresh_calls = 0
            orig_refresh = cfg._refresh_password_label

            def count_refresh():
                nonlocal refresh_calls
                refresh_calls += 1
                orig_refresh()

            with patch.object(
                cfg, "_refresh_password_label", side_effect=count_refresh
            ):
                cfg.load()
                cfg.wait()
                self.app.processEvents()
            self.assertEqual(refresh_calls, 1)

            # All load I/O ran off the main thread
            self.assertTrue(tids["settings"])
            self.assertTrue(all(t != main_tid for t in tids["settings"]))
            self.assertTrue(all(t != main_tid for t in tids["has_password"]))

            # Typing in ed_user must perform ZERO .env or keyring I/O
            before_settings = len(tids["settings"])
            before_has_pwd = len(tids["has_password"])
            for typed in (
                "conta_d",
                "conta_de",
                "conta_dem",
                "conta_demo",
                "outro_user",
                "conta_demo",
            ):
                cfg.ed_user.setText(typed)
            self.assertEqual(len(tids["settings"]), before_settings)
            self.assertEqual(len(tids["has_password"]), before_has_pwd)
            self.assertEqual(cfg.lbl_pwd.text(), "Guardada no cofre do Windows.")

            # _save runs in worker and disables save buttons while running
            cfg.ed_time.setText("10:15")
            cfg._save()
            self.assertTrue(save_entered.wait(timeout=3))
            self.app.processEvents()
            self.assertFalse(cfg.btn_save.isEnabled())
            self.assertFalse(cfg.btn_revert.isEnabled())
            save_release.set()
            self._pump_until(lambda: not cfg._saving)
            # Após salvar o formulário fica limpo: save/revert seguem o dirty-tracking (desabilitados)
            self.assertFalse(cfg._is_dirty())
            self.assertFalse(cfg.btn_save.isEnabled())
            self.assertFalse(cfg.btn_revert.isEnabled())
            self.assertTrue(all(t != main_tid for t in tids["save"]))

            # Salvar nova senha usa o mesmo _save() em worker e desabilita botões enquanto executa
            save_entered.clear()
            save_release.set()
            cfg.ed_pwd.setText("nova-senha")
            self.assertTrue(cfg.btn_save.isEnabled())
            cfg._save()
            self.assertTrue(pwd_entered.wait(timeout=3))
            self.app.processEvents()
            self.assertFalse(cfg.btn_save.isEnabled())
            self.assertFalse(cfg.btn_revert.isEnabled())
            pwd_release.set()
            self._pump_until(lambda: not cfg._saving)
            self.assertEqual(cfg.ed_pwd.text(), "")
            self.assertIn("senha salvas", cfg.lbl_feedback.text().lower())
            self.assertTrue(all(t != main_tid for t in tids["save_password"]))
            cfg.close()

    def test_config_tab_stale_load_guard_and_partial_save_error(self) -> None:
        svc = _make_health_service(self.base)
        svc.save(
            {
                "IG_USERNAME": "usuario_antigo",
                "POST_TIME": "09:00",
                "TIMEZONE": "America/Sao_Paulo",
                "DRIVE_ENABLED": "false",
                "DRIVE_REMOTE": "",
            }
        )
        load_entered = threading.Event()
        load_release = threading.Event()
        orig_settings = svc.settings

        def gated_settings():
            if not load_entered.is_set():
                load_entered.set()
                load_release.wait(timeout=5)
            return orig_settings()

        with patch.object(svc, "settings", side_effect=gated_settings):
            cfg = ConfigTab(svc)
            self.addCleanup(cfg.wait)
            self.assertTrue(load_entered.wait(timeout=3))
            self.app.processEvents()
            # Initial async load locks inputs with progress indicator until first load finishes
            self.assertFalse(cfg.ed_user.isEnabled())
            self.assertFalse(cfg.ed_pwd.isEnabled())
            self.assertFalse(cfg.btn_save.isEnabled())
            self.assertFalse(cfg.progress_bar.isHidden())
            load_release.set()
            cfg.wait()
            self.app.processEvents()

        self.assertTrue(cfg.ed_user.isEnabled())
        self.assertTrue(cfg.progress_bar.isHidden())
        self.assertEqual(cfg.ed_user.text(), "usuario_antigo")

        # Subsequent stale reload must NOT overwrite user edits
        load_entered.clear()
        load_release.clear()
        with patch.object(svc, "settings", side_effect=gated_settings):
            cfg.load()
            self.assertTrue(load_entered.wait(timeout=3))
            cfg.ed_user.setText("usuario_novo")
            cfg.ed_time.setText("14:15")
            cfg.chk_drive.setChecked(False)
            load_release.set()
            cfg.wait()
            self.app.processEvents()

        # Stale load result must NOT overwrite user edits
        self.assertEqual(cfg.ed_user.text(), "usuario_novo")
        self.assertEqual(cfg.ed_time.text(), "14:15")

        # Partial save error: .env succeeds, keyring fails
        cfg.ed_pwd.setText("senha-que-falha")
        with patch.object(
            svc, "save_password", side_effect=RuntimeError("cofre indisponível")
        ):
            cfg._save()
            self._pump_until(lambda: not cfg._saving)

        self.assertEqual(svc.settings()["IG_USERNAME"], "usuario_novo")
        self.assertEqual(svc.settings()["POST_TIME"], "14:15")
        self.assertEqual(cfg.ed_pwd.text(), "senha-que-falha")
        self.assertTrue(cfg.lbl_error.isHidden())
        self.assertFalse(cfg.lbl_pwd_error.isHidden())
        self.assertIn(
            "Configuração salva, mas não foi possível guardar a senha",
            cfg.lbl_pwd_error.text(),
        )
        self.assertTrue(cfg.btn_save.isEnabled())
        cfg.close()

    def test_config_tab_empty_password_guard_local_error_and_session_vault_status(
        self,
    ) -> None:
        vault: dict[tuple[str, str], str] = {}
        svc = _make_health_service(self.base)
        svc._password_get = lambda s, u: vault.get((s, u))
        svc._password_set = lambda s, u, p: vault.__setitem__((s, u), p)
        svc.save(
            {
                "IG_USERNAME": "usuario_inicial",
                "POST_TIME": "09:00",
                "TIMEZONE": "America/Sao_Paulo",
                "DRIVE_ENABLED": "false",
                "DRIVE_REMOTE": "",
            }
        )

        cfg = ConfigTab(svc)
        self.addCleanup(cfg.wait)
        self.addCleanup(cfg.close)
        cfg.show()
        self._pump_until(lambda: cfg.ed_user.text() == "usuario_inicial")

        # 1) Empty password keeps btn_save disabled when clean; typing one character enables it
        self.assertEqual(cfg.ed_pwd.text(), "")
        self.assertFalse(cfg.btn_save.isEnabled())
        cfg.ed_pwd.setText("a")
        self.assertTrue(cfg.btn_save.isEnabled())
        cfg.ed_pwd.clear()
        self.assertFalse(cfg.btn_save.isEnabled())

        # 2) Saving clean form with empty ed_pwd never invokes save_password
        with patch.object(svc, "save_password") as save_pwd_mock:
            cfg._save()
            self._pump_until(lambda: not cfg._saving)
        save_pwd_mock.assert_not_called()

        # 3) Password save failure renders inside account card (lbl_pwd_error), leaving top lbl_error hidden
        cfg.ed_pwd.setText("segredo-123")
        with patch.object(
            svc, "save_password", side_effect=RuntimeError("cofre indisponível")
        ):
            cfg._save()
            self._pump_until(lambda: not cfg._saving)
        self.assertTrue(cfg.lbl_error.isHidden())
        self.assertFalse(cfg.lbl_pwd_error.isHidden())
        self.assertIn("cofre indisponível", cfg.lbl_pwd_error.text())
        self.assertNotIn("segredo-123", cfg.lbl_pwd_error.text())

        # Editing ed_pwd clears lbl_pwd_error
        cfg.ed_pwd.setText("segredo-456")
        self.assertTrue(cfg.lbl_pwd_error.isHidden())
        self.assertEqual(cfg.lbl_pwd_error.text(), "")

        # _revert clears lbl_pwd_error
        with patch.object(
            svc, "save_password", side_effect=RuntimeError("erro temporário")
        ):
            cfg._save()
            self._pump_until(lambda: not cfg._saving)
        self.assertFalse(cfg.lbl_pwd_error.isHidden())
        with patch(
            "stories_app.ui.config_tab.confirm_revert_config", return_value=True
        ):
            cfg._revert()
        self.assertTrue(cfg.lbl_pwd_error.isHidden())
        cfg.wait()
        self.app.processEvents()

        # Starting a new save clears lbl_pwd_error even if form validation fails
        cfg.ed_pwd.setText("segredo-789")
        with patch.object(svc, "save_password", side_effect=RuntimeError("erro 2")):
            cfg._save()
            self._pump_until(lambda: not cfg._saving)
        self.assertFalse(cfg.lbl_pwd_error.isHidden())
        cfg.ed_time.setText("99:99")
        cfg._save()
        self.assertTrue(cfg.lbl_pwd_error.isHidden())
        self.assertFalse(cfg.lbl_time_error.isHidden())
        self.assertEqual(cfg.ed_time.property("invalid"), "true")

        # 4) Saving username + password together updates lbl_pwd immediately
        cfg.ed_time.setText("09:00")
        cfg.ed_user.setText("novo_usuario")
        cfg.ed_pwd.setText("senha-nova")
        cfg._save()
        self._pump_until(lambda: not cfg._saving)
        self.assertEqual(cfg.ed_pwd.text(), "")
        self.assertFalse(cfg.btn_save.isEnabled())
        self.assertEqual(cfg.lbl_pwd.text(), "Guardada no cofre do Windows.")
        self.assertTrue(cfg.lbl_feedback.isVisible())

    def test_main_thread_wall_time_with_populated_cache_and_slow_keyring(self) -> None:
        for idx in range(250):
            (self.vdir / f"clip_{idx:03d}.mp4").write_bytes(b"0")

        vault: dict[tuple[str, str], str] = {
            ("InstagramStoriesPessoal", "conta_demo"): "segredo"
        }

        def slow_password_get(service: str, username: str) -> str | None:
            time.sleep(0.04)
            return vault.get((service, username))

        svc = health.HealthService(
            env_path=self.base / ".env",
            video_dir=self.vdir,
            state_dir=self.base / "state",
            session_path=self.session_path,
            db_path=self.db_path,
            which=lambda t: f"/bin/{t}",
            password_get=slow_password_get,
            password_set=lambda s, u, p: vault.__setitem__((s, u), p),
            schedule_inspector=lambda: {
                "supported": True,
                "exists": True,
                "enabled": True,
                "last_result": 0,
            },
        )
        svc.save(
            {
                "IG_USERNAME": "conta_demo",
                "POST_TIME": "09:00",
                "TIMEZONE": "America/Sao_Paulo",
                "DRIVE_ENABLED": "false",
                "DRIVE_REMOTE": "",
            }
        )
        backend = AppBackend(
            db_path=self.db_path,
            video_dir=self.vdir,
            work_dir=self.wdir,
            thumb_dir=self.tdir,
            lock_path=self.base / "process.lock",
            session_path=self.session_path,
            clock=self.clock,
            drive_sync_fn=lambda: None,
            schedule_inspector=lambda: {
                "supported": True,
                "task_name": "InstagramStoriesPessoal",
                "exists": True,
                "enabled": True,
                "state": "Ready",
                "last_run_at": None,
                "next_run_at": "2026-12-03T09:00:00-03:00",
                "last_result": 0,
                "timezone_mismatch": False,
                "stale": False,
                "error": None,
            },
            health_service=svc,
            is_demo=False,
        )

        with (
            patch.object(stories, "media_probe", return_value=_probe_vertical_ok()),
            patch.object(
                stories, "make_thumbnail", side_effect=lambda p, output_path=None: p
            ),
        ):
            win = MainWindow(backend, tray_available=False)
            self.addCleanup(win.shutdown_workers)
            win.show()
            self._pump_until(
                lambda: (
                    bool(win.snapshot) and win.config_tab.ed_user.text() == "conta_demo"
                )
            )

            t0 = time.perf_counter()
            win._apply_snapshot(win.snapshot, None, None)
            win._set_busy(False)
            for _ in range(10):
                win.config_tab.ed_user.setText("conta_demo")
            elapsed_ms = (time.perf_counter() - t0) * 1000.0

            # With 40ms keyring latency, 12 synchronous calls would take >480ms; cached/precomputed path stays fast.
            self.assertLess(
                elapsed_ms, 200.0, f"Main thread blocked for {elapsed_ms:.1f}ms"
            )
            win.close()

    def test_tray_quit_stops_timers_and_joins_active_snapshot_worker(self) -> None:
        backend = self._make_backend()
        entered = threading.Event()
        release = threading.Event()
        worker_finished = threading.Event()
        orig_load = backend.load_snapshot

        def gated_load(*args, **kwargs):
            entered.set()
            release.wait(timeout=5)
            try:
                return orig_load(*args, **kwargs)
            finally:
                worker_finished.set()

        with (
            patch.object(stories, "media_probe", return_value=_probe_vertical_ok()),
            patch.object(
                stories, "make_thumbnail", side_effect=lambda p, output_path=None: p
            ),
            patch.object(backend, "load_snapshot", side_effect=gated_load),
        ):
            win = MainWindow(backend, tray_available=True)
            self.addCleanup(
                lambda: (release.set(), win.shutdown_workers(wait_for_completion=True))
            )
            tray = setup_tray(win, self.app)
            win.show()
            self.assertTrue(entered.wait(timeout=3))
            self.assertTrue(win._worker_pool.workers)

            # Closing window while allow_quit is False must still hide to tray without shutting down.
            with patch.object(tray, "isVisible", return_value=True):
                win.close()
            self.assertFalse(win.isVisible())
            self.assertFalse(win._shutting_down)
            self.assertTrue(win.poll_timer.isActive())

            quit_action = next(
                a for a in tray.contextMenu().actions() if a.text() == "Sair"
            )
            quit_states: list[tuple[bool, bool, int]] = []

            def record_quit() -> None:
                quit_states.append(
                    (
                        worker_finished.is_set(),
                        win._shutting_down,
                        len(win._worker_pool.workers),
                    )
                )

            releaser = threading.Timer(0.05, release.set)
            releaser.start()
            self.addCleanup(releaser.cancel)
            with patch.object(self.app, "quit", side_effect=record_quit) as quit_mock:
                quit_action.trigger()

            quit_mock.assert_called_once()
            self.assertEqual(quit_states, [(True, True, 0)])
            self.assertTrue(win.allow_quit)
            self.assertTrue(win._shutting_down)
            self.assertFalse(win.poll_timer.isActive())
            self.assertFalse(win._startup_diag_timer.isActive())
            self.assertEqual(win._worker_pool.workers, [])

    def test_run_gui_normal_mode_teardown_shuts_down_workers_and_closes_guard(
        self,
    ) -> None:
        backend = AppBackend(
            db_path=self.db_path,
            video_dir=self.vdir,
            work_dir=self.wdir,
            thumb_dir=self.tdir,
            lock_path=self.base / "process.lock",
            session_path=self.session_path,
            clock=self.clock,
            drive_sync_fn=lambda: None,
            uploader=lambda s, t, m: type("S", (), {"pk": "pk-1"})(),
            schedule_inspector=lambda: {
                "supported": True,
                "task_name": "InstagramStoriesPessoal",
                "exists": True,
                "enabled": True,
                "state": "Ready",
                "last_run_at": None,
                "next_run_at": "2026-12-03T09:00:00-03:00",
                "last_result": 0,
                "timezone_mismatch": False,
                "stale": False,
                "error": None,
            },
            startup_toggle_fn=lambda enabled: enabled,
            health_service=_make_health_service(self.base),
            is_demo=False,
        )
        entered = threading.Event()
        release = threading.Event()
        worker_finished = threading.Event()
        orig_load = backend.load_snapshot

        def gated_load(*args, **kwargs):
            entered.set()
            release.wait(timeout=5)
            try:
                return orig_load(*args, **kwargs)
            finally:
                worker_finished.set()

        class FakeGuard(QObject):
            activate_requested = Signal()

            def __init__(self, _name: str) -> None:
                super().__init__()
                self.closed = False

            def try_acquire(self) -> bool:
                return True

            def close(self) -> None:
                self.closed = True

        guards: list[FakeGuard] = []
        created_windows: list[MainWindow] = []
        orig_main_window = MainWindow

        def make_guard(name: str) -> FakeGuard:
            g = FakeGuard(name)
            guards.append(g)
            return g

        def make_window(*args, **kwargs) -> MainWindow:
            w = orig_main_window(*args, **kwargs)
            created_windows.append(w)
            return w

        def fake_exec() -> int:
            self.assertTrue(entered.wait(timeout=3))
            releaser = threading.Timer(0.05, release.set)
            releaser.start()
            self.addCleanup(releaser.cancel)
            return 0

        self.addCleanup(release.set)
        with (
            patch.object(stories, "media_probe", return_value=_probe_vertical_ok()),
            patch.object(
                stories, "make_thumbnail", side_effect=lambda p, output_path=None: p
            ),
            patch.object(backend, "load_snapshot", side_effect=gated_load),
            patch("stories_app.ui.app.install_crash_log"),
            patch("stories_app.ui.app.AppBackend", return_value=backend),
            patch("stories_app.ui.app.SingleInstanceGuard", side_effect=make_guard),
            patch("stories_app.ui.app.MainWindow", side_effect=make_window),
            patch.object(QSystemTrayIcon, "isSystemTrayAvailable", return_value=True),
            patch.object(self.app, "exec", side_effect=fake_exec),
        ):
            rc = run_gui(demo=False)

        self.assertEqual(rc, 0)
        self.assertEqual(len(created_windows), 1)
        win = created_windows[0]
        self.assertTrue(worker_finished.is_set())
        self.assertTrue(win._shutting_down)
        self.assertFalse(win.poll_timer.isActive())
        self.assertFalse(win._startup_diag_timer.isActive())
        self.assertEqual(win._worker_pool.workers, [])
        self.assertEqual(len(guards), 1)
        self.assertTrue(guards[0].closed)

    def test_run_gui_closes_guard_even_when_shutdown_workers_raises(self) -> None:
        backend = self._make_backend()

        class FakeGuard(QObject):
            activate_requested = Signal()

            def __init__(self, _name: str) -> None:
                super().__init__()
                self.closed = False

            def try_acquire(self) -> bool:
                return True

            def close(self) -> None:
                self.closed = True

        guards: list[FakeGuard] = []
        created_windows: list[MainWindow] = []
        orig_main_window = MainWindow

        def make_guard(name: str) -> FakeGuard:
            g = FakeGuard(name)
            guards.append(g)
            return g

        def make_window(*args, **kwargs) -> MainWindow:
            w = orig_main_window(*args, **kwargs)
            created_windows.append(w)
            return w

        orig_shutdown = MainWindow.shutdown_workers

        def failing_shutdown(
            win_self: MainWindow, *, wait_for_completion: bool = False
        ) -> None:
            orig_shutdown(win_self, wait_for_completion=wait_for_completion)
            raise RuntimeError("teardown boom")

        with (
            patch.object(stories, "media_probe", return_value=_probe_vertical_ok()),
            patch.object(
                stories, "make_thumbnail", side_effect=lambda p, output_path=None: p
            ),
            patch("stories_app.ui.app.install_crash_log"),
            patch("stories_app.ui.app.AppBackend", return_value=backend),
            patch("stories_app.ui.app.SingleInstanceGuard", side_effect=make_guard),
            patch("stories_app.ui.app.MainWindow", side_effect=make_window),
            patch.object(MainWindow, "shutdown_workers", failing_shutdown),
            patch.object(QSystemTrayIcon, "isSystemTrayAvailable", return_value=False),
            patch.object(self.app, "exec", return_value=0),
            self.assertRaisesRegex(RuntimeError, "teardown boom"),
        ):
            run_gui(demo=False)

        self.assertEqual(len(guards), 1)
        self.assertTrue(guards[0].closed)

    def test_diagnostics_worker_failed_normal_and_canceled(self) -> None:
        svc = _make_health_service(self.base)
        diag = DiagnosticsTab(svc)
        self.addCleanup(diag.wait)
        self.addCleanup(diag.close)
        diag.show()

        # Normal failure unlocks buttons and renders sanitized red error in summary
        with patch.object(svc, "offline", side_effect=RuntimeError("falha inesperada")):
            diag.run_offline()
            self._pump_until(lambda: not diag.progress_bar.isVisible())
        self.assertTrue(diag.btn_run.isEnabled())
        self.assertTrue(diag.btn_login.isEnabled())
        self.assertIn("falha inesperada", diag.summary.text())
        self.assertIn("color:", diag.summary.styleSheet())

        # Canceled failure renders neutral cancel message
        entered = threading.Event()

        def canceling_install(
            _tool: str, *, cancel_event: threading.Event | None = None
        ) -> tuple[bool, str]:
            entered.set()
            if cancel_event is not None:
                cancel_event.wait(timeout=5)
            raise RuntimeError("interrompido após cancelamento")

        with (
            patch.object(
                QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes
            ),
            patch.object(svc, "install_tool", side_effect=canceling_install),
        ):
            diag.install("rclone")
            self.assertTrue(entered.wait(timeout=3))
            self.app.processEvents()
            diag.progress_bar.btn_cancel.click()
            self._pump_until(lambda: not diag.progress_bar.isVisible())
        self.assertTrue(diag.btn_run.isEnabled())
        self.assertIn("Operação cancelada.", diag.summary.text())

    def test_framing_dialog_async_preview_reload_states_errors_and_close_safety(
        self,
    ) -> None:
        from stories_app.ui import framing_dialog as fd_mod
        from stories_app.ui.framing_dialog import FramingDialog

        video = self.base / "clip.mp4"
        video.write_bytes(b"fake-video")
        meta = {"width": 1280, "height": 720, "orientation": "horizontal"}

        # 1) Async reload returns immediately, prevents duplicate clicks, and surfaces error
        entered = threading.Event()
        release = threading.Event()
        calls = 0

        def slow_fail_reload(cancel_event: threading.Event) -> tuple[None, str]:
            nonlocal calls
            calls += 1
            entered.set()
            release.wait(timeout=5)
            return None, "FFmpeg falhou ao extrair quadro"

        dlg = FramingDialog(
            video,
            "clip.mp4",
            "a" * 64,
            meta,
            None,
            out_dir=self.base / "framed",
            preview_error="Prévia indisponível",
            reload_preview_fn=slow_fail_reload,
        )
        self.addCleanup(dlg.close)
        dlg.show()
        self.app.processEvents()

        dlg.btn_reload_preview.click()
        self.assertTrue(entered.wait(timeout=3))
        self.app.processEvents()
        self.assertFalse(dlg.btn_reload_preview.isEnabled())
        self.assertEqual(dlg.btn_reload_preview.text(), "Recarregando prévia…")
        self.assertTrue(dlg.reload_progress.isVisible())
        self.assertTrue(dlg.preview._loading)

        # Duplicate click while running is ignored
        dlg.btn_reload_preview.click()
        self.assertEqual(calls, 1)

        release.set()
        self._pump_until(lambda: dlg.btn_reload_preview.isEnabled())
        self.assertEqual(dlg.btn_reload_preview.text(), "Recarregar prévia")
        self.assertFalse(dlg.reload_progress.isVisible())
        self.assertFalse(dlg.preview._loading)
        self.assertIn("FFmpeg falhou", dlg.status_label.text())
        self.assertIn("color:", dlg.status_label.styleSheet())

        # 2) Closing dialog mid-reload cancels cooperatively and safely reaps via WorkerPool
        from stories_app.ui.workers import WorkerPool

        pool = WorkerPool(self.app)
        entered2 = threading.Event()
        release2 = threading.Event()
        observed_cancel: list[threading.Event] = []

        def slow_cancel_reload(cancel_event: threading.Event) -> tuple[None, str]:
            observed_cancel.append(cancel_event)
            entered2.set()
            cancel_event.wait(timeout=5)
            release2.wait(timeout=5)
            return None, "Cancelado"

        self.assertFalse(hasattr(fd_mod, "_DETACHED_RELOAD_WORKERS"))
        dlg2 = FramingDialog(
            video,
            "clip.mp4",
            "a" * 64,
            meta,
            None,
            out_dir=self.base / "framed",
            preview_error="Prévia indisponível",
            reload_preview_fn=slow_cancel_reload,
            worker_pool=pool,
        )
        dlg2.show()
        self.app.processEvents()
        dlg2.btn_reload_preview.click()
        self.assertTrue(entered2.wait(timeout=3))
        dlg2.reject()
        self.assertTrue(observed_cancel and observed_cancel[0].is_set())
        release2.set()
        self._pump_until(lambda: not pool.workers)

        # 3) Reload completion during an active render keeps offset_slider locked and preserves result_copy
        entered3 = threading.Event()
        release3 = threading.Event()

        def slow_reload_during_render(
            cancel_event: threading.Event,
        ) -> tuple[None, str]:
            entered3.set()
            release3.wait(timeout=5)
            return None, "Falha de prévia"

        dlg3 = FramingDialog(
            video,
            "clip.mp4",
            "a" * 64,
            meta,
            None,
            out_dir=self.base / "framed",
            preview_error="Prévia indisponível",
            reload_preview_fn=slow_reload_during_render,
            worker_pool=pool,
        )
        self.addCleanup(dlg3.close)
        dlg3.show()
        self.app.processEvents()
        dlg3.btn_reload_preview.click()
        self.assertTrue(entered3.wait(timeout=3))
        # Simulate active render state + existing result_copy
        sentinel_copy = object()
        dlg3.result_copy = sentinel_copy  # type: ignore[assignment]
        dlg3._render_worker = object()  # type: ignore[assignment]
        dlg3._set_controls_locked(True)
        self.assertFalse(dlg3.offset_slider.isEnabled())
        release3.set()
        self._pump_until(lambda: dlg3._reload_worker is None)
        self.assertFalse(dlg3.offset_slider.isEnabled())
        self.assertIs(dlg3.result_copy, sentinel_copy)
        dlg3._render_worker = None
        dlg3._set_controls_locked(False)
        pool.wait_all()


if __name__ == "__main__":
    unittest.main()
