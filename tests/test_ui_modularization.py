"""Testes de modularização da UI, workers compartilhados, query nomeada e contratos públicos."""

from __future__ import annotations

import os
import re
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog

import stories
from stories_app import health
from stories_app.engine import Clock, get_protected_framed_hashes
from stories_app.ui.app import (
    AppBackend,
    FramingDialog,
    MainWindow,
    QMessageBox,
    run_gui,
)
from stories_app.ui.config_tab import ConfigTab
from stories_app.ui.demo import create_demo_backend, schedule_demo
from stories_app.ui.diagnostics_tab import DiagnosticsTab
from stories_app.ui.dialogs import PauseDialog
from stories_app.ui.theme import APP_QSS
from stories_app.ui.workers import CallableWorker, WorkerPool

TZ = ZoneInfo("America/Sao_Paulo")
UI_DIR = Path(__file__).resolve().parents[1] / "stories_app" / "ui"


class UiModularizationTests(unittest.TestCase):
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

    def test_structural_invariants_and_reexports(self) -> None:
        app_path = UI_DIR / "app.py"
        app_src = app_path.read_text(encoding="utf-8")
        widgets_src = (UI_DIR / "widgets.py").read_text(encoding="utf-8")
        config_src = (UI_DIR / "config_tab.py").read_text(encoding="utf-8")
        diag_src = (UI_DIR / "diagnostics_tab.py").read_text(encoding="utf-8")

        line_caps = {
            "app.py": 590,
            "widgets.py": 445,
            "framing_dialog.py": 550,
            "dialogs.py": 400,
            "config_tab.py": 670,
            "diagnostics_tab.py": 620,
        }
        for filename, limit in line_caps.items():
            line_count = len(
                (UI_DIR / filename).read_text(encoding="utf-8").splitlines()
            )
            self.assertLess(
                line_count, limit, f"{filename} exceeded {limit} lines ({line_count})"
            )

        self.assertNotIn("import sqlite3", app_src)
        self.assertNotIn("_set_status_pill", app_src)
        self.assertNotIn("_ActionWorker", app_src)
        self.assertNotIn("_ObjectWorker", app_src)
        self.assertNotIn("__getattr__", app_src)
        self.assertNotIn("_TAB_ATTR_ALIASES", app_src)
        self.assertNotIn("__getattr__", widgets_src)
        self.assertNotIn("_COMPAT_REEXPORTS", widgets_src)
        self.assertNotRegex(app_src, r"config_tab\._")
        self.assertNotRegex(app_src, r"diag_tab\._")

        for tab_name, tab_src in (
            ("config_tab.py", config_src),
            ("diagnostics_tab.py", diag_src),
        ):
            self.assertNotIn(
                "class _Worker", tab_src, f"class _Worker found in {tab_name}"
            )
            self.assertNotIn("_RUNNING", tab_src, f"_RUNNING found in {tab_name}")

        sql_re = re.compile(
            r"\b(SELECT|INSERT|UPDATE|DELETE)\b.+\b(FROM|INTO|SET)\b", re.IGNORECASE
        )
        for py_file in UI_DIR.glob("*.py"):
            src = py_file.read_text(encoding="utf-8")
            self.assertIsNone(sql_re.search(src), f"Raw SQL found in {py_file.name}")

        # Re-exports intact on stories_app.ui.app
        self.assertIsNotNone(AppBackend)
        self.assertIsNotNone(MainWindow)
        self.assertIsNotNone(run_gui)
        self.assertIsNotNone(FramingDialog)
        self.assertIsNotNone(QMessageBox)

    def test_get_protected_framed_hashes_filters_active_statuses(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            db_path = Path(d) / "test.sqlite3"
            conn = stories.database(db_path)
            try:
                vdir = Path(d) / "v"
                vdir.mkdir()
                video_specs = [
                    (
                        "claimed.mp4",
                        b"video-claimed",
                        "2026-12-01",
                        "claimed",
                        "copy-hash-claimed",
                    ),
                    (
                        "unknown.mp4",
                        b"video-unknown",
                        "2026-12-02",
                        "unknown",
                        "copy-hash-unknown",
                    ),
                    (
                        "posted.mp4",
                        b"video-posted",
                        "2026-12-03",
                        "posted",
                        "copy-hash-posted",
                    ),
                    (
                        "failed.mp4",
                        b"video-failed",
                        "2026-12-04",
                        "failed",
                        "copy-hash-failed",
                    ),
                    ("unframed.mp4", b"video-unframed", "2026-12-05", "claimed", None),
                ]
                for fname, payload, _day, _st, _h in video_specs:
                    (vdir / fname).write_bytes(payload)
                stories.sync_files(conn, vdir)
                videos_by_name = {
                    r["filename"]: (r["id"], r["sha256"])
                    for r in conn.execute(
                        "SELECT id, filename, sha256 FROM videos"
                    ).fetchall()
                }
                with conn:
                    cid = stories.ensure_cycle(conn)
                    for fname, _payload, day, st, copy_hash in video_specs:
                        vid, _orig_sha = videos_by_name[fname]
                        conn.execute(
                            """INSERT INTO attempts(local_day, cycle_id, video_id, status, started_at, origin, framed_copy_sha256)
                               VALUES(?,?,?,?,?,?,?)""",
                            (
                                day,
                                cid,
                                vid,
                                st,
                                f"{day}T12:00:00+00:00",
                                "manual",
                                copy_hash,
                            ),
                        )
                expected = {
                    videos_by_name["claimed.mp4"][1],
                    videos_by_name["unknown.mp4"][1],
                }
                self.assertEqual(get_protected_framed_hashes(conn), expected)
            finally:
                conn.close()

    def test_worker_pool_runs_and_reaps_callable_worker(self) -> None:
        pool = WorkerPool()
        results: list[object] = []
        worker = CallableWorker(lambda: 42)
        worker.completed.connect(results.append)
        pool.start(worker)
        self._pump_until(lambda: results == [42] and not pool.workers)
        self.assertEqual(results, [42])
        self.assertEqual(pool.workers, [])

    def test_public_config_save_and_diagnostics_run_offline_include_schedule(
        self,
    ) -> None:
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
                schedule_inspector=schedule_demo,
            )
            cfg = ConfigTab(svc)
            self.addCleanup(cfg.wait)
            cfg.wait()
            self.app.processEvents()
            saved_events: list[bool] = []
            cfg.saved.connect(lambda: saved_events.append(True))
            cfg.ed_user.setText("usuario_publico")
            cfg.chk_drive.setChecked(False)
            cfg.save()
            self._pump_until(lambda: len(saved_events) == 1 and not cfg._saving)
            self.assertEqual(len(saved_events), 1)
            self.assertEqual(svc.settings()["IG_USERNAME"], "usuario_publico")

            diag = DiagnosticsTab(svc)
            self.addCleanup(diag.wait)
            seen_flags: list[bool] = []
            orig_offline = svc.offline

            def spy_offline(*, include_schedule: bool = True):
                seen_flags.append(include_schedule)
                return orig_offline(include_schedule=include_schedule)

            with patch.object(svc, "offline", side_effect=spy_offline):
                diag.run_offline(include_schedule=True)
                diag.wait()
                self.app.processEvents()
            self.assertEqual(seen_flags, [True])

    def test_pause_dialog_uses_active_settings_post_time_and_canonical_badge_style(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            backend = create_demo_backend(tmp)
            backend.clock = Clock(lambda: datetime(2026, 12, 2, 10, 0, tzinfo=TZ))
            backend.health_service.save(
                {
                    "IG_USERNAME": "conta_demo",
                    "POST_TIME": "14:45",
                    "TIMEZONE": "America/Sao_Paulo",
                    "DRIVE_ENABLED": "false",
                    "DRIVE_REMOTE": "",
                }
            )
            self.assertIs(backend.schedule_inspector, schedule_demo)

            win = MainWindow(backend, tray_available=False)
            self.addCleanup(win.shutdown_workers)
            win.show()
            self._pump_until(lambda: bool(win.snapshot))

            seen_post_times: list[str] = []
            orig_init = PauseDialog.__init__

            def capture_pause(
                self_dlg, now, post_time, parent=None, timezone_name=None
            ):
                seen_post_times.append(post_time)
                orig_init(
                    self_dlg, now, post_time, parent=parent, timezone_name=timezone_name
                )

            with (
                patch.object(PauseDialog, "__init__", capture_pause),
                patch.object(
                    PauseDialog, "exec", return_value=int(QDialog.DialogCode.Rejected)
                ),
            ):
                win.trigger_pause_or_resume()
            self.assertEqual(seen_post_times, ["14:45"])

            # Canonical update_badge styling (border-radius: 11px) during busy and failure states
            win._set_busy(True, "Sincronizando…", syncing=True)
            self.assertIn(
                "border-radius: 11px", win.header.lbl_status_pill.styleSheet()
            )
            win._set_busy(False)
            win._on_snapshot_failed(win._snapshot_seq, "falha simulada")
            self.assertIn(
                "border-radius: 11px", win.header.lbl_status_pill.styleSheet()
            )
            win.close()


if __name__ == "__main__":
    unittest.main()
