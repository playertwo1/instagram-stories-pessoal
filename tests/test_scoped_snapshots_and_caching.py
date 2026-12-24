import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QDate
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QSystemTrayIcon

import stories
from stories_app import engine, health, scheduler_info, settings_store
from stories_app.engine import (
    Clock,
    IncidentTracker,
    clear_media_inspect_cache,
    get_dashboard_snapshot,
    get_tray_status_snapshot,
    inspect_media_file,
    set_pause_until,
)
from stories_app.scheduler_info import (
    inspect_windows_task,
    invalidate_windows_task_cache,
    register_windows_task,
    update_task_time,
)
from stories_app.ui.app import AppBackend, MainWindow
from stories_app.ui.next_tab import NextTab
from stories_app.ui.queue_tab import QueueTab
from stories_app.ui.settings_tabs import DiagnosticsTab
from stories_app.ui.theme import APP_QSS
from stories_app.ui.widgets import clear_tray_icon_cache, create_tray_icon

TZ = ZoneInfo("America/Sao_Paulo")


def _probe_vertical_ok() -> dict:
    return {
        "format": {"duration": "12.0", "size": "1048576"},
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


def _make_jpg(path: Path, color: int = 0x3A2D4C) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = QImage(108, 192, QImage.Format.Format_RGB32)
    img.fill(color)
    img.save(str(path), "JPG")
    return path


class ScopedSnapshotsAndCachingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyleSheet(APP_QSS)

    def setUp(self) -> None:
        clear_media_inspect_cache()
        invalidate_windows_task_cache()
        clear_tray_icon_cache()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(clear_media_inspect_cache)
        self.addCleanup(invalidate_windows_task_cache)
        self.base = Path(self.tmp.name)
        self.vdir = self.base / "cache"
        self.wdir = self.base / "work"
        self.tdir = self.base / "thumbs"
        self.vdir.mkdir()
        self.db_path = self.base / "stories.sqlite3"
        self.session_path = self.base / "session.json"
        self.session_path.write_text('{"ok": true}', encoding="utf-8")

        for i in range(1, 5):
            (self.vdir / f"video_{i:02d}.mp4").write_bytes(f"video-bytes-{i}".encode())

        conn = stories.database(self.db_path)
        stories.sync_files(conn, self.vdir)
        with conn:
            stories.ensure_cycle(conn)
            vids = conn.execute("SELECT id FROM videos ORDER BY id").fetchall()
            # Insert 15 attempts across two statuses and dates for pagination/filtering
            for idx in range(15):
                status = "posted" if idx % 2 == 0 else "failed"
                day = f"2026-11-{idx + 10:02d}"
                conn.execute(
                    """INSERT INTO attempts(local_day, observed_local_day, cycle_id, video_id, status,
                                            started_at, finished_at, observed_at, origin, error)
                       VALUES(?, ?, 1, ?, ?, ?, ?, ?, 'scheduled', ?)""",
                    (
                        day,
                        day,
                        vids[idx % len(vids)]["id"],
                        status,
                        f"{day}T12:00:00+00:00",
                        f"{day}T12:01:00+00:00",
                        f"{day}T12:01:00+00:00",
                        "erro de rede" if status == "failed" else None,
                    ),
                )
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

    def _make_backend(self, *, schedule_inspector=None) -> AppBackend:
        return AppBackend(
            db_path=self.db_path,
            video_dir=self.vdir,
            work_dir=self.wdir,
            thumb_dir=self.tdir,
            lock_path=self.base / "process.lock",
            session_path=self.session_path,
            clock=self.clock,
            drive_sync_fn=lambda: None,
            uploader=lambda s, t, m: type("S", (), {"pk": "pk-1"})(),
            schedule_inspector=schedule_inspector,
            startup_toggle_fn=lambda enabled: enabled,
            is_demo=True,
        )

    # ---- Requirement 2: No duplicate ffprobe & in-memory media inspection cache ----

    def test_inspect_media_file_probes_once_and_caches_until_file_changes(self) -> None:
        video = self.vdir / "video_01.mp4"
        with patch.object(
            stories, "media_probe", return_value=_probe_vertical_ok()
        ) as mock_probe:
            first = inspect_media_file(video)
            second = inspect_media_file(video)
            self.assertTrue(first["ok"])
            self.assertEqual(first, second)
            # Called once on first check (media_validate reused probe_data), zero times on second check
            self.assertEqual(mock_probe.call_count, 1)

            # Mutating returned dict does not corrupt cache
            first["issues"].append("mutated")
            third = inspect_media_file(video)
            self.assertEqual(third["issues"], [])
            self.assertEqual(mock_probe.call_count, 1)

            # Modifying file size/mtime invalidates cache entry
            video.write_bytes(b"video-bytes-1-modified-content")
            fourth = inspect_media_file(video)
            self.assertTrue(fourth["ok"])
            self.assertEqual(mock_probe.call_count, 2)

    # ---- Requirement 3: inspect_windows_task TTL cache and invalidations ----

    def test_inspect_windows_task_ttl_cache_and_invalidation(self) -> None:
        ps_stdout = '{"exists":true,"state":"Ready","enabled":true,"lastRun":null,"nextRun":null,"lastResult":0}'
        fake_now = [1000.0]

        with (
            patch.object(scheduler_info, "_is_windows", return_value=True),
            patch.object(
                scheduler_info.time, "monotonic", side_effect=lambda: fake_now[0]
            ),
            patch.object(
                scheduler_info.subprocess,
                "run",
                return_value=subprocess.CompletedProcess(
                    ["powershell.exe"], 0, ps_stdout, ""
                ),
            ) as mock_run,
        ):
            r1 = inspect_windows_task("StoriesTask", "America/Sao_Paulo")
            r2 = inspect_windows_task("StoriesTask", "America/Sao_Paulo")
            self.assertTrue(r1["exists"])
            self.assertEqual(r1, r2)
            self.assertEqual(mock_run.call_count, 1)

            # After TTL expires, spawns powershell.exe again
            fake_now[0] += 301.0
            inspect_windows_task("StoriesTask", "America/Sao_Paulo")
            self.assertEqual(mock_run.call_count, 2)

            # update_task_time invalidates cache immediately
            ok, _ = update_task_time("10:30", task_name="StoriesTask")
            self.assertTrue(ok)
            calls_after_update = mock_run.call_count
            inspect_windows_task("StoriesTask", "America/Sao_Paulo")
            self.assertEqual(mock_run.call_count, calls_after_update + 1)

            # register_windows_task invalidates cache immediately
            ok_reg, _ = register_windows_task(
                "11:00",
                self.base,
                task_name="StoriesTask",
                runner=lambda *a, **k: subprocess.CompletedProcess(a, 0, "", ""),
            )
            self.assertTrue(ok_reg)
            calls_after_reg = mock_run.call_count
            inspect_windows_task("StoriesTask", "America/Sao_Paulo")
            self.assertEqual(mock_run.call_count, calls_after_reg + 1)

            # HealthService.save invalidates cache
            svc = health.HealthService(
                env_path=self.base / ".env",
                video_dir=self.vdir,
                state_dir=self.base,
                session_path=self.session_path,
                db_path=self.db_path,
                which=lambda _t: None,
                password_get=lambda _s, _u: None,
                schedule_inspector=lambda: inspect_windows_task(
                    "StoriesTask", "America/Sao_Paulo"
                ),
                enable_active=False,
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
            calls_after_save = mock_run.call_count
            inspect_windows_task("StoriesTask", "America/Sao_Paulo")
            self.assertEqual(mock_run.call_count, calls_after_save + 1)

            # Manual diagnostics (DiagnosticsTab.run_all) invalidates cache
            diag = DiagnosticsTab(svc)
            self.addCleanup(diag.wait)
            calls_before_diag = mock_run.call_count
            diag.run_all()
            diag.wait()
            self.app.processEvents()
            self.assertEqual(mock_run.call_count, calls_before_diag + 1)

            # allow_subprocess=False reuses cached entry even past TTL without spawning powershell.exe
            fake_now[0] += 9999.0
            calls_before_no_sub = mock_run.call_count
            cached_r = inspect_windows_task(
                "StoriesTask", "America/Sao_Paulo", allow_subprocess=False
            )
            self.assertTrue(cached_r["exists"])
            self.assertEqual(mock_run.call_count, calls_before_no_sub)

    def test_schedule_status_branches_and_tray_unknown_provider_share_13_key_schema(
        self,
    ) -> None:
        expected_keys = {
            "supported",
            "task_name",
            "exists",
            "enabled",
            "state",
            "last_run_at",
            "next_run_at",
            "last_result",
            "timezone_mismatch",
            "system_timezone",
            "expected_timezone",
            "stale",
            "error",
        }
        ps_ok = '{"exists":true,"state":"Ready","enabled":true,"lastRun":"2026-12-02T09:00:00-03:00","nextRun":null,"lastResult":0}'

        # 1. Non-Windows branch (unavailable)
        with patch.object(scheduler_info, "_is_windows", return_value=False):
            unavailable = inspect_windows_task(
                "StoriesTask", "America/Sao_Paulo", use_cache=False
            )
        self.assertEqual(set(unavailable.keys()), expected_keys)
        self.assertFalse(unavailable["supported"])
        self.assertEqual(unavailable["state"], "unavailable")
        self.assertFalse(unavailable["stale"])
        self.assertEqual(unavailable["expected_timezone"], "America/Sao_Paulo")

        # 2. Windows allow_subprocess=False without cache (unknown)
        with patch.object(scheduler_info, "_is_windows", return_value=True):
            unknown = inspect_windows_task(
                "StoriesTask",
                "America/Sao_Paulo",
                use_cache=False,
                allow_subprocess=False,
            )
        self.assertEqual(set(unknown.keys()), expected_keys)
        self.assertTrue(unknown["supported"])
        self.assertEqual(unknown["state"], "unknown")
        self.assertTrue(unknown["stale"])
        self.assertEqual(unknown["expected_timezone"], "America/Sao_Paulo")

        # 3. Non-zero returncode branch (error)
        with (
            patch.object(scheduler_info, "_is_windows", return_value=True),
            patch.object(
                scheduler_info.subprocess,
                "run",
                return_value=subprocess.CompletedProcess(["powershell.exe"], 1, "", ""),
            ),
        ):
            rc_err = inspect_windows_task(
                "StoriesTask", "America/Sao_Paulo", use_cache=False
            )
        self.assertEqual(set(rc_err.keys()), expected_keys)
        self.assertEqual(rc_err["state"], "error")
        self.assertTrue(rc_err["stale"])
        self.assertEqual(rc_err["error"], "Não foi possível consultar o Agendador.")

        # 4. Parsed success branch (Ready)
        with (
            patch.object(scheduler_info, "_is_windows", return_value=True),
            patch.object(
                scheduler_info.subprocess,
                "run",
                return_value=subprocess.CompletedProcess(
                    ["powershell.exe"], 0, ps_ok, ""
                ),
            ),
        ):
            ready = inspect_windows_task(
                "StoriesTask", "America/Sao_Paulo", use_cache=False
            )
        self.assertEqual(set(ready.keys()), expected_keys)
        self.assertTrue(ready["exists"])
        self.assertTrue(ready["enabled"])
        self.assertEqual(ready["state"], "Ready")
        self.assertEqual(ready["last_run_at"], "2026-12-02T09:00:00-03:00")
        self.assertFalse(ready["stale"])

        # 5. Exception branch (error)
        with (
            patch.object(scheduler_info, "_is_windows", return_value=True),
            patch.object(
                scheduler_info.subprocess, "run", side_effect=OSError("ps boom")
            ),
        ):
            exc_err = inspect_windows_task(
                "StoriesTask", "America/Sao_Paulo", use_cache=False
            )
        self.assertEqual(set(exc_err.keys()), expected_keys)
        self.assertEqual(exc_err["state"], "error")
        self.assertTrue(exc_err["stale"])
        self.assertIn("ps boom", exc_err["error"])

        # 6. AppBackend._tray_schedule_inspector unknown provider (lightweight, no _inspect_timezone call)
        backend = self._make_backend(schedule_inspector=lambda: dict(ready))
        provider = backend._tray_schedule_inspector()
        self.assertIsNotNone(provider)
        assert provider is not None
        with patch.object(
            scheduler_info,
            "_inspect_timezone",
            side_effect=AssertionError(
                "_inspect_timezone must not be called by _tray_schedule_inspector"
            ),
        ):
            tray_unknown = provider()
        self.assertEqual(set(tray_unknown.keys()), expected_keys)
        self.assertEqual(tray_unknown["supported"], os.name == "nt")
        self.assertEqual(tray_unknown["task_name"], scheduler_info.TASK_NAME)
        self.assertEqual(tray_unknown["state"], "unknown")
        self.assertTrue(tray_unknown["stale"])
        self.assertIsNone(tray_unknown["system_timezone"])
        self.assertIsNone(tray_unknown["expected_timezone"])

    def test_powershell_mutations_invalidate_cache_on_error_and_exception(self) -> None:
        ps_stdout = '{"exists":true,"state":"Ready","enabled":true,"lastRun":null,"nextRun":null,"lastResult":0}'
        with (
            patch.object(scheduler_info, "_is_windows", return_value=True),
            patch.object(
                scheduler_info.subprocess,
                "run",
                return_value=subprocess.CompletedProcess(
                    ["powershell.exe"], 0, ps_stdout, ""
                ),
            ) as mock_run,
        ):
            inspect_windows_task("StoriesTask", "America/Sao_Paulo")
            self.assertEqual(mock_run.call_count, 1)

            # update_task_time non-zero exit still invalidates cache
            mock_run.return_value = subprocess.CompletedProcess(
                ["powershell.exe"], 1, "", ""
            )
            ok, msg = update_task_time("10:30", task_name="StoriesTask")
            self.assertFalse(ok)
            self.assertEqual(msg, "O Agendador recusou a alteração.")
            mock_run.return_value = subprocess.CompletedProcess(
                ["powershell.exe"], 0, ps_stdout, ""
            )
            inspect_windows_task("StoriesTask", "America/Sao_Paulo")
            self.assertEqual(mock_run.call_count, 3)

            # update_task_time OSError still invalidates cache
            mock_run.side_effect = OSError("acesso negado")
            ok, msg = update_task_time("10:30", task_name="StoriesTask")
            self.assertFalse(ok)
            self.assertIn("acesso negado", msg)
            mock_run.side_effect = None
            mock_run.return_value = subprocess.CompletedProcess(
                ["powershell.exe"], 0, ps_stdout, ""
            )
            inspect_windows_task("StoriesTask", "America/Sao_Paulo")
            self.assertEqual(mock_run.call_count, 5)

            # register_windows_task exception still invalidates cache
            def failing_runner(*_a, **_k):
                raise RuntimeError("falha inesperada")

            ok_reg, msg_reg = register_windows_task(
                "11:00", self.base, task_name="StoriesTask", runner=failing_runner
            )
            self.assertFalse(ok_reg)
            self.assertIn("falha inesperada", msg_reg)
            inspect_windows_task("StoriesTask", "America/Sao_Paulo")
            self.assertEqual(mock_run.call_count, 6)

    # ---- Requirement 4: Single directory scan of vdir per snapshot ----

    def test_dashboard_snapshot_scans_vdir_once(self) -> None:
        # Remove one file so we verify both True and False file_exists results
        (self.vdir / "video_04.mp4").unlink()
        conn = stories.database(self.db_path)
        self.addCleanup(conn.close)

        real_scandir = os.scandir
        scandir_calls: list[Path] = []

        def tracked_scandir(path="."):
            scandir_calls.append(Path(path))
            return real_scandir(path)

        with (
            patch.object(engine.os, "scandir", side_effect=tracked_scandir),
            patch.object(stories, "media_probe", return_value=_probe_vertical_ok()),
        ):
            snap = get_dashboard_snapshot(
                conn,
                video_dir=self.vdir,
                clock=self.clock,
                schedule_inspector=lambda: {
                    "supported": False,
                    "exists": False,
                    "enabled": False,
                },
                probe_media=False,
                session_path=self.session_path,
            )

        self.assertEqual(scandir_calls, [self.vdir])
        by_name = {
            item["filename"]: item["file_exists"] for item in snap["queue"]["remaining"]
        }
        self.assertTrue(by_name["video_01.mp4"])
        self.assertTrue(by_name["video_02.mp4"])
        self.assertTrue(by_name["video_03.mp4"])
        self.assertFalse(by_name["video_04.mp4"])

    # ---- Requirement 1: History actions invoke only scoped History query ----

    def test_history_filter_clear_and_pagination_use_scoped_worker_only(self) -> None:
        sched_calls = 0

        def count_sched() -> dict:
            nonlocal sched_calls
            sched_calls += 1
            return {
                "supported": True,
                "task_name": "InstagramStoriesPessoal",
                "exists": True,
                "enabled": True,
                "state": "Ready",
                "last_run_at": None,
                "next_run_at": None,
                "last_result": 0,
                "timezone_mismatch": False,
                "stale": False,
                "error": None,
            }

        backend = self._make_backend(schedule_inspector=count_sched)
        thumb_path = _make_jpg(self.tdir / "thumb.jpg")

        with (
            patch.object(
                stories, "media_probe", return_value=_probe_vertical_ok()
            ) as mock_probe,
            patch.object(stories, "make_thumbnail", return_value=thumb_path),
            patch.object(
                engine, "inspect_media_file", wraps=inspect_media_file
            ) as spy_inspect,
            patch.object(
                backend, "load_history_page", wraps=backend.load_history_page
            ) as spy_hist,
        ):
            win = MainWindow(backend, tray_available=False)
            self.addCleanup(win.shutdown_workers)
            win.show()
            self._pump_until(
                lambda: bool(win.snapshot) and win._snapshot_worker is None
            )

            # Reset counters after initial full snapshot
            sched_before = sched_calls
            inspect_before = spy_inspect.call_count
            probe_before = mock_probe.call_count
            hist_before = spy_hist.call_count

            with (
                patch.object(
                    backend,
                    "load_snapshot",
                    side_effect=AssertionError("load_snapshot must not run"),
                ) as _,
                patch.object(
                    win,
                    "_update_queue_tab",
                    side_effect=AssertionError("_update_queue_tab must not run"),
                ) as _,
            ):
                # 1. Next page
                win.history_tab._next_page()
                self._pump_until(
                    lambda: (
                        win._applied_history_seq == win._history_seq
                        and win._history_worker is None
                    )
                )
                self.assertEqual(win.history_page, 2)
                self.assertEqual(len(win.snapshot["history"]["items"]), 5)

                # 2. Prev page
                win.history_tab._prev_page()
                self._pump_until(
                    lambda: (
                        win._applied_history_seq == win._history_seq
                        and win._history_worker is None
                    )
                )
                self.assertEqual(win.history_page, 1)
                self.assertEqual(len(win.snapshot["history"]["items"]), 10)

                # 3. Filter by status
                win.history_tab.cmb_status.setCurrentIndex(
                    win.history_tab.cmb_status.findData("failed")
                )
                self._pump_until(
                    lambda: (
                        win._applied_history_seq == win._history_seq
                        and win._history_worker is None
                    )
                )
                self.assertEqual(win.snapshot["history"]["status_filter"], "failed")
                self.assertEqual(win.snapshot["history"]["total"], 7)

                # 4. Filter by date
                win.history_tab.chk_date_filter.setChecked(True)
                win.history_tab.date_filter_edit.setDate(QDate(2026, 11, 15))
                win.history_tab._reset_page_and_emit()
                self._pump_until(
                    lambda: (
                        win._applied_history_seq == win._history_seq
                        and win._history_worker is None
                    )
                )
                self.assertEqual(win.snapshot["history"]["date_filter"], "2026-11-15")

                # 5. Clear filters
                win.history_tab.clear_filters()
                self._pump_until(
                    lambda: (
                        win._applied_history_seq == win._history_seq
                        and win._history_worker is None
                    )
                )
                self.assertEqual(win.snapshot["history"]["total"], 15)

                # Stale history response with lower request_id must be dropped
                stale_hist = {
                    "items": [],
                    "page": 99,
                    "page_size": 10,
                    "total": 0,
                    "status_filter": "failed",
                    "date_filter": None,
                }
                win._on_history_loaded(win._applied_history_seq - 1, stale_hist)
                self.assertEqual(win.snapshot["history"]["total"], 15)

            self.assertEqual(sched_calls, sched_before)
            self.assertEqual(spy_inspect.call_count, inspect_before)
            self.assertEqual(mock_probe.call_count, probe_before)
            self.assertGreaterEqual(spy_hist.call_count, hist_before + 5)
            win.close()

    # ---- Requirement 5: Visibility-aware hidden tray polling ----

    def test_hidden_tray_poll_skips_subprocesses_and_hidden_tabs_but_notifies(
        self,
    ) -> None:
        ps_stdout = '{"exists":true,"state":"Ready","enabled":true,"lastRun":null,"nextRun":null,"lastResult":0}'
        backend = self._make_backend(schedule_inspector=None)
        thumb_path = _make_jpg(self.tdir / "thumb_tray.jpg")

        with (
            patch.object(scheduler_info, "_is_windows", return_value=True),
            patch.object(
                scheduler_info.subprocess,
                "run",
                return_value=subprocess.CompletedProcess(
                    ["powershell.exe"], 0, ps_stdout, ""
                ),
            ) as mock_ps,
            patch.object(
                stories, "media_probe", return_value=_probe_vertical_ok()
            ) as mock_probe,
            patch.object(
                stories, "make_thumbnail", return_value=thumb_path
            ) as mock_thumb,
        ):
            win = MainWindow(backend, tray_available=True)
            self.addCleanup(win.shutdown_workers)
            tray = MagicMock(spec=QSystemTrayIcon)
            tray.isVisible.return_value = True
            win.attach_tray(tray)
            win.show()
            self._pump_until(
                lambda: bool(win.snapshot) and win._snapshot_worker is None
            )

            # Clear media & scheduler caches to prove hidden poll executes ZERO ffprobe and ZERO powershell.exe
            clear_media_inspect_cache()
            invalidate_windows_task_cache()
            ps_before = mock_ps.call_count
            probe_before = mock_probe.call_count
            thumb_before = mock_thumb.call_count

            # Simulate closing window to system tray
            win.close()
            self.assertFalse(win.isVisible())

            # Insert a scheduled posted attempt for today so IncidentTracker fires a tray notification
            conn = stories.database(self.db_path)
            vid_id = conn.execute(
                "SELECT id FROM videos ORDER BY id LIMIT 1"
            ).fetchone()["id"]
            with conn:
                conn.execute(
                    """INSERT INTO attempts(local_day, observed_local_day, cycle_id, video_id, status,
                                            started_at, finished_at, observed_at, origin)
                       VALUES('2026-12-02', '2026-12-02', 1, ?, 'posted',
                              '2026-12-02T12:00:00+00:00', '2026-12-02T12:01:00+00:00',
                              '2026-12-02T12:01:00+00:00', 'scheduled')""",
                    (vid_id,),
                )
            conn.close()

            with (
                patch.object(
                    win,
                    "_update_queue_tab",
                    side_effect=AssertionError("hidden queue tab must not rebuild"),
                ),
                patch.object(
                    win,
                    "_update_history_tab",
                    side_effect=AssertionError("hidden history tab must not rebuild"),
                ),
                patch.object(
                    win,
                    "_update_next_tab",
                    side_effect=AssertionError("hidden next tab must not rebuild"),
                ),
            ):
                seq_before = win._snapshot_seq
                win._on_poll_timer()
                self._pump_until(
                    lambda: (
                        win._applied_snapshot_seq > seq_before
                        and win._snapshot_worker is None
                    )
                )

            # Zero ffprobe, zero powershell.exe, zero make_thumbnail during hidden tray poll
            self.assertEqual(mock_ps.call_count, ps_before)
            self.assertEqual(mock_probe.call_count, probe_before)
            self.assertEqual(mock_thumb.call_count, thumb_before)

            # Tray notification and tooltip updated!
            self.assertTrue(tray.showMessage.called)
            self.assertIn("Story publicado", tray.showMessage.call_args[0][0])
            self.assertTrue(
                any(
                    "Publicado às" in call.args[0]
                    for call in tray.setToolTip.call_args_list
                )
            )

            # Restoring window triggers full refresh (probes media and refreshes scheduler)
            seq_before_show = win._snapshot_seq
            win.show_and_focus()
            self._pump_until(
                lambda: (
                    win._applied_snapshot_seq > seq_before_show
                    and win._snapshot_worker is None
                )
            )
            self.assertEqual(mock_probe.call_count, probe_before + 1)
            self.assertEqual(mock_ps.call_count, ps_before + 1)

            win.allow_quit = True
            win.close()

    # ---- Requirement 6: Memoized tray icons, thumbnails, and diffed tab updates ----

    def test_identical_snapshots_reuse_thumb_tray_icon_and_skip_queue_history_teardown(
        self,
    ) -> None:
        icon1 = create_tray_icon("ready")
        icon2 = create_tray_icon("ready")
        icon_paused = create_tray_icon("paused")
        self.assertIs(icon1, icon2)
        self.assertIsNot(icon1, icon_paused)

        backend = self._make_backend(
            schedule_inspector=lambda: {
                "supported": True,
                "task_name": "T",
                "exists": True,
                "enabled": True,
                "state": "Ready",
                "last_run_at": None,
                "next_run_at": None,
                "last_result": 0,
                "timezone_mismatch": False,
                "stale": False,
                "error": None,
            }
        )
        thumb_path = _make_jpg(self.tdir / "memo_thumb.jpg")

        with (
            patch.object(stories, "media_probe", return_value=_probe_vertical_ok()),
            patch.object(stories, "make_thumbnail", return_value=thumb_path),
        ):
            win = MainWindow(backend, tray_available=True)
            self.addCleanup(win.shutdown_workers)
            tray = MagicMock(spec=QSystemTrayIcon)
            tray.isVisible.return_value = True
            win.attach_tray(tray)
            win.show()
            self._pump_until(
                lambda: bool(win.snapshot) and win._snapshot_worker is None
            )

            snap = dict(win.snapshot)
            # First explicit apply with thumb_path
            win._apply_snapshot(snap, str(thumb_path), None)
            first_thumb_obj = win.current_thumb
            first_queue_widget = win.queue_tab.queue_list_container.itemAt(0).widget()
            first_history_widget = win.history_tab.history_list_layout.itemAt(
                0
            ).widget()
            tray.setIcon.reset_mock()

            # Second identical apply: reuses QPixmap, skips scaled(), skips setIcon, skips _clear_layout
            with (
                patch.object(
                    QueueTab, "_clear_layout", wraps=QueueTab._clear_layout
                ) as spy_clear,
                patch.object(QPixmap, "scaled", wraps=QPixmap.scaled) as spy_scaled,
            ):
                win._apply_snapshot(snap, str(thumb_path), None)
                self.assertEqual(spy_clear.call_count, 0)
                self.assertEqual(spy_scaled.call_count, 0)

            self.assertIs(win.current_thumb, first_thumb_obj)
            self.assertEqual(tray.setIcon.call_count, 0)
            self.assertIs(
                win.queue_tab.queue_list_container.itemAt(0).widget(),
                first_queue_widget,
            )
            self.assertIs(
                win.history_tab.history_list_layout.itemAt(0).widget(),
                first_history_widget,
            )

            win.allow_quit = True
            win.close()

    # ---- Dedicated tray status query and backend path ----

    def test_tray_status_snapshot_matches_dashboard_snapshot_across_all_states(
        self,
    ) -> None:
        clk = Clock(lambda: datetime(2026, 12, 2, 10, 0, tzinfo=TZ))
        sched_enabled = {
            "supported": True,
            "task_name": "InstagramStoriesPessoal",
            "exists": True,
            "enabled": True,
            "state": "Ready",
            "last_run_at": None,
            "next_run_at": None,
            "last_result": 0,
            "timezone_mismatch": False,
            "stale": False,
            "error": None,
        }
        sched_disabled = {**sched_enabled, "exists": False, "enabled": False}

        def assert_parity(conn, *, sched: dict, label: str) -> tuple[dict, dict]:
            full = get_dashboard_snapshot(
                conn,
                video_dir=self.vdir,
                clock=clk,
                schedule_inspector=lambda: dict(sched),
                probe_media=False,
                allow_schedule_subprocess=False,
                session_path=self.session_path,
            )
            tray = get_tray_status_snapshot(
                conn,
                clock=clk,
                schedule_inspector=lambda: dict(sched),
                allow_schedule_subprocess=False,
            )
            for field in (
                "tray_state",
                "tray_label",
                "pause",
                "blocking_reason",
                "attempt_summary",
                "today_status",
                "headline",
            ):
                self.assertEqual(
                    tray[field], full[field], f"Mismatch in {field} for state {label}"
                )
            full_cycle_id = (full.get("cycle") or {}).get("id")
            tray_cycle_id = (tray.get("cycle") or {}).get("id")
            self.assertEqual(
                tray_cycle_id, full_cycle_id, f"Mismatch in cycle.id for state {label}"
            )
            return full, tray

        conn = stories.database(self.db_path)
        self.addCleanup(conn.close)

        # 1. Scheduled
        _, tray = assert_parity(conn, sched=sched_enabled, label="scheduled")
        self.assertEqual(tray["tray_state"], "ready")
        self.assertEqual(tray["today_status"], "scheduled")

        # 2. Ready (idle)
        _, tray = assert_parity(conn, sched=sched_disabled, label="ready")
        self.assertEqual(tray["tray_state"], "ready")
        self.assertEqual(tray["tray_label"], "Pronto")

        # 3. Offline stale sync
        with conn:
            conn.execute(
                """INSERT INTO sync_metadata(id, last_attempt_at, last_success_at, stale, last_error)
                   VALUES(1, '2026-12-02T12:00:00+00:00', '2026-12-01T12:00:00+00:00', 1, 'network timeout')
                   ON CONFLICT(id) DO UPDATE SET stale=1, last_error='network timeout' """
            )
        _, tray = assert_parity(conn, sched=sched_enabled, label="offline")
        self.assertEqual(tray["tray_state"], "offline")
        with conn:
            conn.execute("UPDATE sync_metadata SET stale=0, last_error=NULL WHERE id=1")

        # 4. Paused
        set_pause_until(conn, "2026-12-10", clock=clk)
        _, tray = assert_parity(conn, sched=sched_enabled, label="paused")
        self.assertEqual(tray["tray_state"], "paused")
        with conn:
            conn.execute("DELETE FROM profile_settings")

        # 5. Session expiry in latest attempt
        vid_id = conn.execute("SELECT id FROM videos ORDER BY id LIMIT 1").fetchone()[
            "id"
        ]
        with conn:
            conn.execute(
                """INSERT INTO attempts(local_day, observed_local_day, cycle_id, video_id, status,
                                        started_at, finished_at, observed_at, origin, error)
                   VALUES('2026-12-01', '2026-12-01', 1, ?, 'failed',
                          '2026-12-01T12:00:00+00:00', '2026-12-01T12:01:00+00:00',
                          '2026-12-01T12:01:00+00:00', 'scheduled', 'LoginRequired: session expired')""",
                (vid_id,),
            )
        full, tray = assert_parity(conn, sched=sched_enabled, label="session_expiry")
        self.assertEqual(
            IncidentTracker(conn, clock=clk)._detect_incidents(tray),
            IncidentTracker(conn, clock=clk)._detect_incidents(full),
        )

        # 6. Posted today
        with conn:
            conn.execute(
                """INSERT INTO attempts(local_day, observed_local_day, cycle_id, video_id, status,
                                        started_at, finished_at, observed_at, origin)
                   VALUES('2026-12-02', '2026-12-02', 1, ?, 'posted',
                          '2026-12-02T12:00:00+00:00', '2026-12-02T12:01:00+00:00',
                          '2026-12-02T12:01:00+00:00', 'scheduled')""",
                (vid_id,),
            )
        _, tray = assert_parity(conn, sched=sched_enabled, label="posted_today")
        self.assertEqual(tray["today_status"], "posted")

        # 7. Uncertain attempt (takes precedence over posted today)
        with conn:
            conn.execute(
                """INSERT INTO attempts(local_day, observed_local_day, cycle_id, video_id, status,
                                        started_at, origin)
                   VALUES('2026-12-01', '2026-12-01', 1, ?, 'unknown',
                          '2026-12-01T12:30:00+00:00', 'manual')""",
                (vid_id,),
            )
        _, tray = assert_parity(conn, sched=sched_enabled, label="uncertain_attempt")
        self.assertEqual(tray["tray_state"], "needs_attention")
        self.assertEqual(tray["blocking_reason"]["code"], "uncertain_attempt")

        # 8. No cycle defined yet (active videos exist, but no open cycle)
        with conn:
            conn.execute("DELETE FROM attempts")
            conn.execute("UPDATE cycles SET completed_at='2026-12-01T00:00:00+00:00'")
        _, tray = assert_parity(conn, sched=sched_enabled, label="no_cycle_yet")
        self.assertEqual(tray["tray_state"], "no_videos")
        self.assertIsNone(tray["cycle"])
        self.assertIsNone(tray["blocking_reason"])

        # 9. Empty queue (no active videos)
        with conn:
            conn.execute("UPDATE videos SET active=0")
        _, tray = assert_parity(conn, sched=sched_enabled, label="empty_queue")
        self.assertEqual(tray["tray_state"], "no_videos")
        self.assertEqual(tray["blocking_reason"]["code"], "empty_queue")

    def test_hidden_tray_poll_uses_dedicated_tray_status_and_skips_disk_env_keyring_and_history(
        self,
    ) -> None:
        ps_stdout = '{"exists":true,"state":"Ready","enabled":true,"lastRun":null,"nextRun":null,"lastResult":0}'
        backend = self._make_backend(schedule_inspector=None)
        thumb_path = _make_jpg(self.tdir / "thumb_dedicated.jpg")

        with (
            patch.object(scheduler_info, "_is_windows", return_value=True),
            patch.object(
                scheduler_info.subprocess,
                "run",
                return_value=subprocess.CompletedProcess(
                    ["powershell.exe"], 0, ps_stdout, ""
                ),
            ) as mock_ps,
            patch.object(
                stories, "media_probe", return_value=_probe_vertical_ok()
            ) as mock_probe,
            patch.object(
                stories, "make_thumbnail", return_value=thumb_path
            ) as mock_thumb,
        ):
            win = MainWindow(backend, tray_available=True)
            self.addCleanup(win.shutdown_workers)
            tray = MagicMock(spec=QSystemTrayIcon)
            tray.isVisible.return_value = True
            win.attach_tray(tray)
            win.show()
            self._pump_until(
                lambda: bool(win.snapshot) and win._snapshot_worker is None
            )

            clear_media_inspect_cache()
            invalidate_windows_task_cache()
            ps_before = mock_ps.call_count
            probe_before = mock_probe.call_count
            thumb_before = mock_thumb.call_count

            # Close window to system tray
            win.close()
            self.assertFalse(win.isVisible())

            # Insert an uncertain attempt so IncidentTracker notifies while minimized
            conn = stories.database(self.db_path)
            vid_id = conn.execute(
                "SELECT id FROM videos ORDER BY id LIMIT 1"
            ).fetchone()["id"]
            with conn:
                conn.execute(
                    """INSERT INTO attempts(local_day, observed_local_day, cycle_id, video_id, status,
                                            started_at, origin)
                       VALUES('2026-12-02', '2026-12-02', 1, ?, 'unknown',
                              '2026-12-02T12:30:00+00:00', 'manual')""",
                    (vid_id,),
                )
            conn.close()

            service = backend.health_service
            with (
                patch.object(
                    backend, "load_tray_status", wraps=backend.load_tray_status
                ) as spy_tray,
                patch.object(
                    backend,
                    "load_snapshot",
                    side_effect=AssertionError(
                        "load_snapshot must not run on hidden poll"
                    ),
                ),
                patch.object(
                    os,
                    "scandir",
                    side_effect=AssertionError(
                        "os.scandir must not run on hidden poll"
                    ),
                ),
                patch.object(
                    Path,
                    "iterdir",
                    side_effect=AssertionError(
                        "video_dir.iterdir must not run on hidden poll"
                    ),
                ),
                patch.object(
                    service,
                    "settings",
                    side_effect=AssertionError(
                        "health_service.settings must not run on hidden poll"
                    ),
                ),
                patch.object(
                    service,
                    "has_password",
                    side_effect=AssertionError(
                        "health_service.has_password must not run on hidden poll"
                    ),
                ),
                patch.object(
                    engine,
                    "get_history_page",
                    side_effect=AssertionError(
                        "get_history_page must not run on hidden poll"
                    ),
                ),
                patch.object(
                    engine,
                    "get_start_with_windows",
                    side_effect=AssertionError(
                        "get_start_with_windows must not run on hidden poll"
                    ),
                ),
            ):
                seq_before = win._snapshot_seq
                win._on_poll_timer()
                self._pump_until(
                    lambda: (
                        win._applied_snapshot_seq > seq_before
                        and win._snapshot_worker is None
                    )
                )
                self.assertEqual(spy_tray.call_count, 1)

            self.assertEqual(mock_ps.call_count, ps_before)
            self.assertEqual(mock_probe.call_count, probe_before)
            self.assertEqual(mock_thumb.call_count, thumb_before)
            self.assertTrue(tray.showMessage.called)
            self.assertIn("verificação", tray.showMessage.call_args[0][1])
            self.assertTrue(
                any(
                    "Aguardando verificação" in call.args[0]
                    for call in tray.setToolTip.call_args_list
                )
            )

            # Direct load_snapshot(light_poll=True) also delegates to load_tray_status without setup_state or I/O
            with (
                patch.object(
                    backend, "load_tray_status", wraps=backend.load_tray_status
                ) as spy_direct_tray,
                patch.object(
                    os, "scandir", side_effect=AssertionError("os.scandir must not run")
                ),
                patch.object(
                    service,
                    "settings",
                    side_effect=AssertionError("settings must not run"),
                ),
                patch.object(
                    service,
                    "has_password",
                    side_effect=AssertionError("has_password must not run"),
                ),
            ):
                status_snap, status_thumb, _status_notif = backend.load_snapshot(
                    light_poll=True
                )
                self.assertEqual(spy_direct_tray.call_count, 1)
                self.assertIsNone(status_thumb)
                self.assertNotIn("setup_state", status_snap)
                self.assertNotIn("queue", status_snap)
                self.assertNotIn("history", status_snap)

            # Restoring window triggers full load_snapshot with setup_state, queue, history, and media checks
            seq_before_show = win._snapshot_seq
            win.show_and_focus()
            self._pump_until(
                lambda: (
                    win._applied_snapshot_seq > seq_before_show
                    and win._snapshot_worker is None
                )
            )
            self.assertIn("queue", win.snapshot)
            self.assertIn("history", win.snapshot)
            self.assertIn("setup_state", win.snapshot)
            self.assertEqual(mock_probe.call_count, probe_before + 1)
            self.assertEqual(mock_ps.call_count, ps_before + 1)

            win.allow_quit = True
            win.close()

    def _make_real_backend(self, *, clock: Clock | None = None) -> AppBackend:
        env_path = self.base / ".env"
        env_path.write_text(
            "IG_USERNAME=conta_teste\nPOST_TIME=09:00\nTIMEZONE=America/Sao_Paulo\nDRIVE_ENABLED=false\n",
            encoding="utf-8",
        )
        vault: dict[tuple[str, str], str] = {
            (settings_store.KEYRING_SERVICE, "conta_teste"): "segredo"
        }
        sched = lambda: {  # noqa: E731
            "supported": True,
            "exists": True,
            "enabled": True,
            "state": "Ready",
            "timezone_mismatch": False,
        }
        svc = health.HealthService(
            env_path=env_path,
            video_dir=self.vdir,
            state_dir=self.base,
            session_path=self.session_path,
            db_path=self.db_path,
            password_get=lambda s, u: vault.get((s, u)),
            password_set=lambda s, u, p: vault.__setitem__((s, u), p),
            schedule_inspector=sched,
        )
        return AppBackend(
            db_path=self.db_path,
            video_dir=self.vdir,
            work_dir=self.wdir,
            thumb_dir=self.tdir,
            lock_path=self.base / "process.lock",
            session_path=self.session_path,
            clock=clock or self.clock,
            drive_sync_fn=lambda: None,
            uploader=lambda s, t, m: type("S", (), {"pk": "pk-1"})(),
            schedule_inspector=sched,
            startup_toggle_fn=lambda enabled: enabled,
            health_service=svc,
            is_demo=False,
        )

    def test_steady_state_visible_poll_skips_env_keyring_disk_history_and_ui_is_file(
        self,
    ) -> None:
        backend = self._make_real_backend()
        thumb_path = _make_jpg(self.tdir / "thumb_visible_steady.jpg")

        with (
            patch.object(stories, "media_probe", return_value=_probe_vertical_ok()),
            patch.object(stories, "make_thumbnail", return_value=thumb_path),
        ):
            win = MainWindow(backend, tray_available=False)
            self.addCleanup(win.shutdown_workers)
            win.show()
            self._pump_until(
                lambda: bool(win.snapshot) and win._snapshot_worker is None
            )
            self.assertEqual(win.snapshot["setup_state"]["mp4_count"], 4)
            self.assertTrue(win.snapshot["next_candidate"]["file_exists"])

            service = backend.health_service
            with (
                patch.object(
                    service,
                    "settings",
                    side_effect=AssertionError(
                        "service.settings must not run on idle visible poll"
                    ),
                ),
                patch.object(
                    service,
                    "has_password",
                    side_effect=AssertionError(
                        "service.has_password must not run on idle visible poll"
                    ),
                ),
                patch.object(
                    settings_store,
                    "read_settings",
                    side_effect=AssertionError(
                        "dotenv_values must not run on idle visible poll"
                    ),
                ),
                patch.object(
                    settings_store,
                    "has_password",
                    side_effect=AssertionError(
                        "keyring must not run on idle visible poll"
                    ),
                ),
                patch.object(
                    os,
                    "scandir",
                    side_effect=AssertionError(
                        "os.scandir must not run on idle visible poll"
                    ),
                ),
                patch.object(
                    Path,
                    "iterdir",
                    side_effect=AssertionError(
                        "Path.iterdir must not run on idle visible poll"
                    ),
                ),
                patch.object(
                    engine,
                    "get_history_page",
                    side_effect=AssertionError(
                        "get_history_page must not run on idle visible poll"
                    ),
                ),
                patch.object(
                    Path,
                    "is_file",
                    side_effect=AssertionError(
                        "UI-thread Path.is_file must not run on idle visible poll"
                    ),
                ),
            ):
                seq_before = win._snapshot_seq
                win._on_poll_timer()
                self._pump_until(
                    lambda: (
                        win._applied_snapshot_seq > seq_before
                        and win._snapshot_worker is None
                    )
                )

            # Snapshot data remains intact after unchanged periodic poll
            self.assertIn("queue", win.snapshot)
            self.assertIn("setup_state", win.snapshot)
            win.close()

    def test_full_refresh_scans_video_dir_once_and_preserves_mp4_count(self) -> None:
        backend = self._make_real_backend()
        real_scandir = os.scandir
        scandir_calls: list[Path] = []

        def tracked_scandir(path="."):
            scandir_calls.append(Path(path))
            return real_scandir(path)

        with (
            patch.object(stories, "media_probe", return_value=_probe_vertical_ok()),
            patch.object(stories, "make_thumbnail", return_value=None),
            patch.object(engine.os, "scandir", side_effect=tracked_scandir),
            patch.object(
                Path,
                "iterdir",
                side_effect=AssertionError("video_dir.iterdir must not run"),
            ),
        ):
            snap, _thumb, _notif = backend.load_snapshot(page=1, page_size=10)

        self.assertEqual(scandir_calls, [self.vdir])
        self.assertEqual(snap["setup_state"]["mp4_count"], 4)

    def test_health_service_caches_settings_and_password_and_invalidates_on_mutations_and_explicit_refresh(
        self,
    ) -> None:
        backend = self._make_real_backend()
        service = backend.health_service

        read_calls = 0
        pwd_calls = 0
        orig_read = settings_store.read_settings
        orig_pwd = settings_store.has_password

        def counted_read(env_path: Path):
            nonlocal read_calls
            read_calls += 1
            return orig_read(env_path)

        def counted_pwd(username: str, *, get=None):
            nonlocal pwd_calls
            pwd_calls += 1
            return orig_pwd(username, get=get)

        with (
            patch.object(settings_store, "read_settings", side_effect=counted_read),
            patch.object(settings_store, "has_password", side_effect=counted_pwd),
            patch.object(stories, "media_probe", return_value=_probe_vertical_ok()),
            patch.object(stories, "make_thumbnail", return_value=None),
        ):
            # Repeated calls reuse cache
            self.assertEqual(service.settings()["IG_USERNAME"], "conta_teste")
            self.assertEqual(service.settings()["IG_USERNAME"], "conta_teste")
            self.assertTrue(service.has_password("conta_teste"))
            self.assertTrue(service.has_password("conta_teste"))
            self.assertEqual(read_calls, 1)
            self.assertEqual(pwd_calls, 1)

            # save() invalidates both caches
            service.save(
                {
                    "IG_USERNAME": "conta_teste",
                    "POST_TIME": "10:30",
                    "TIMEZONE": "America/Sao_Paulo",
                    "DRIVE_ENABLED": "false",
                    "DRIVE_REMOTE": "",
                }
            )
            self.assertEqual(service.settings()["POST_TIME"], "10:30")
            self.assertTrue(service.has_password("conta_teste"))
            self.assertEqual(read_calls, 2)
            self.assertEqual(pwd_calls, 2)

            # save_password() invalidates cache
            service.save_password("nova_senha", username="conta_teste")
            self.assertTrue(service.has_password("conta_teste"))
            self.assertEqual(pwd_calls, 3)

            # Explicit load_snapshot(periodic=False) invalidates cache and refreshes
            backend.load_snapshot(page=1, page_size=10, periodic=False)
            self.assertEqual(read_calls, 3)
            self.assertEqual(pwd_calls, 4)

    def test_periodic_visible_poll_detects_state_changes_and_lazy_loads_history_on_tab_switch(
        self,
    ) -> None:
        current_now = [datetime(2026, 12, 2, 10, 0, tzinfo=TZ)]
        clock = Clock(lambda: current_now[0])
        backend = self._make_real_backend(clock=clock)
        thumb_path = _make_jpg(self.tdir / "thumb_lazy_history.jpg")

        with (
            patch.object(stories, "media_probe", return_value=_probe_vertical_ok()),
            patch.object(stories, "make_thumbnail", return_value=thumb_path),
        ):
            win = MainWindow(backend, tray_available=False)
            self.addCleanup(win.shutdown_workers)
            win.show()
            self._pump_until(
                lambda: bool(win.snapshot) and win._snapshot_worker is None
            )
            self.assertIs(win.tabs.currentWidget(), win.next_tab)
            self.assertEqual(win.snapshot["history"]["total"], 15)

            # External job inserts a new attempt while History tab is inactive
            conn = stories.database(self.db_path)
            vid_id = conn.execute(
                "SELECT id FROM videos ORDER BY id LIMIT 1"
            ).fetchone()["id"]
            with conn:
                conn.execute(
                    """INSERT INTO attempts(local_day, observed_local_day, cycle_id, video_id, status,
                                            started_at, finished_at, origin)
                       VALUES('2026-12-01', '2026-12-01', 1, ?, 'posted',
                              '2026-12-01T12:00:00+00:00', '2026-12-01T12:01:00+00:00', 'scheduled')""",
                    (vid_id,),
                )
            conn.close()

            # Periodic visible poll detects DB change, refreshes panel, but skips get_history_page()
            with patch.object(
                engine,
                "get_history_page",
                side_effect=AssertionError(
                    "history query must be skipped while History tab is inactive"
                ),
            ):
                seq_before = win._snapshot_seq
                win._on_poll_timer()
                self._pump_until(
                    lambda: (
                        win._applied_snapshot_seq > seq_before
                        and win._snapshot_worker is None
                    )
                )
            self.assertTrue(win._history_dirty)

            # Switching to History tab triggers refresh_history() and loads fresh rows
            hist_before = win._history_seq
            win.show_tab("history")
            self._pump_until(
                lambda: (
                    win._applied_history_seq > hist_before
                    and win._history_worker is None
                )
            )
            self.assertFalse(win._history_dirty)
            self.assertEqual(win.snapshot["history"]["total"], 16)

            # Local midnight rollover busts the fingerprint on periodic poll
            current_now[0] = datetime(2026, 12, 3, 0, 5, tzinfo=TZ)
            from stories_app.ui import backend as backend_mod

            with patch.object(
                backend_mod,
                "get_dashboard_snapshot",
                wraps=backend_mod.get_dashboard_snapshot,
            ) as spy_snap:
                seq_before_day = win._snapshot_seq
                win._on_poll_timer()
                self._pump_until(
                    lambda: (
                        win._applied_snapshot_seq > seq_before_day
                        and win._snapshot_worker is None
                    )
                )
                self.assertEqual(spy_snap.call_count, 1)
            self.assertTrue(win.snapshot["local_now"].startswith("2026-12-03"))

            win.close()

    def test_next_tab_update_view_uses_worker_file_exists_and_keeps_synthetic_fallback(
        self,
    ) -> None:
        backend = self._make_real_backend()
        tab = NextTab()
        cand_base = {
            "filename": "video_01.mp4",
            "path": str(self.vdir / "video_01.mp4"),
            "sha256": "abc123",
            "account": "conta_teste",
            "position": 1,
            "total_in_cycle": 4,
            "cycle_id": 1,
            "media_check": {
                "ok": True,
                "status": "ok",
                "duration": 12.0,
                "summary": "OK",
            },
        }
        snap = {
            "tray_state": "ready",
            "tray_label": "Pronto",
            "today_status": "idle",
            "headline": "Pronto",
            "session_ready": True,
            "blocking_reason": None,
            "next_candidate": {**cand_base, "file_exists": True},
            "setup_state": None,
        }
        view_kwargs = {
            "backend": backend,
            "current_thumb": None,
            "framed_thumb": None,
            "active_framed_copy": None,
            "busy": False,
            "framing_busy": False,
        }
        with patch.object(
            Path,
            "is_file",
            side_effect=AssertionError(
                "Path.is_file must not run when file_exists is provided"
            ),
        ):
            tab.update_view(snap, **view_kwargs)
        self.assertTrue(tab.btn_watch.isEnabled())
        self.assertTrue(tab.btn_publish.isEnabled())

        # Synthetic snapshot omitting file_exists falls back to Path.is_file()
        synthetic_snap = {**snap, "next_candidate": dict(cand_base)}
        tab.update_view(synthetic_snap, **view_kwargs)
        self.assertTrue(tab.btn_watch.isEnabled())

    def test_benchmark_500_videos_10_visible_polls_reduces_io_and_sql(self) -> None:
        with tempfile.TemporaryDirectory() as bench_dir:
            root = Path(bench_dir)
            vdir = root / "videos"
            vdir.mkdir()
            for idx in range(500):
                (vdir / f"bench_{idx:04d}.mp4").write_bytes(
                    f"video-payload-{idx:04d}".encode()
                )
            db_path = root / "bench.sqlite3"
            env_path = root / ".env"
            env_path.write_text(
                "IG_USERNAME=bench_user\nPOST_TIME=09:00\nTIMEZONE=America/Sao_Paulo\n",
                encoding="utf-8",
            )
            session_path = root / "session.json"
            session_path.write_text("{}", encoding="utf-8")

            conn = stories.database(db_path)
            stories.sync_files(conn, vdir)
            with conn:
                stories.ensure_cycle(conn)
            conn.close()

            svc = health.HealthService(
                env_path=env_path,
                video_dir=vdir,
                state_dir=root,
                session_path=session_path,
                db_path=db_path,
                password_get=lambda _s, _u: "secret",
                schedule_inspector=lambda: {
                    "supported": True,
                    "exists": True,
                    "enabled": True,
                    "state": "Ready",
                    "timezone_mismatch": False,
                },
            )
            backend = AppBackend(
                db_path=db_path,
                video_dir=vdir,
                work_dir=root / "work",
                thumb_dir=root / "thumbs",
                lock_path=root / "lock",
                session_path=session_path,
                clock=self.clock,
                schedule_inspector=lambda: {
                    "supported": True,
                    "exists": True,
                    "enabled": True,
                    "state": "Ready",
                    "timezone_mismatch": False,
                },
                health_service=svc,
            )

            counts = {
                "scandir": 0,
                "iterdir": 0,
                "dotenv": 0,
                "keyring": 0,
                "history": 0,
                "sql": 0,
            }
            orig_scandir = os.scandir
            orig_iterdir = Path.iterdir
            orig_read = settings_store.read_settings
            orig_pwd = settings_store.has_password
            orig_hist = engine.get_history_page
            orig_connect = backend._connect

            def counted_scandir(path="."):
                counts["scandir"] += 1
                return orig_scandir(path)

            def counted_iterdir(path_self):
                counts["iterdir"] += 1
                return orig_iterdir(path_self)

            def counted_read(*a, **kw):
                counts["dotenv"] += 1
                return orig_read(*a, **kw)

            def counted_pwd(*a, **kw):
                counts["keyring"] += 1
                return orig_pwd(*a, **kw)

            def counted_hist(*a, **kw):
                counts["history"] += 1
                return orig_hist(*a, **kw)

            def counted_connect():
                c = orig_connect()
                c.set_trace_callback(
                    lambda _sql: counts.__setitem__("sql", counts["sql"] + 1)
                )
                return c

            with (
                patch.object(stories, "media_probe", return_value=_probe_vertical_ok()),
                patch.object(stories, "make_thumbnail", return_value=None),
                patch.object(os, "scandir", side_effect=counted_scandir),
                patch.object(Path, "iterdir", counted_iterdir),
                patch.object(settings_store, "read_settings", side_effect=counted_read),
                patch.object(settings_store, "has_password", side_effect=counted_pwd),
                patch.object(engine, "get_history_page", side_effect=counted_hist),
                patch.object(backend, "_connect", side_effect=counted_connect),
            ):
                # Measure 10 full explicit refreshes (baseline-equivalent)
                backend.load_snapshot(page=1, page_size=10, periodic=False)
                for k in counts:
                    counts[k] = 0
                t0 = time.perf_counter()
                for _ in range(10):
                    backend.load_snapshot(page=1, page_size=10, periodic=False)
                full_ms = (time.perf_counter() - t0) * 1000
                full_counts = dict(counts)

                # Measure 10 steady-state periodic visible polls
                for k in counts:
                    counts[k] = 0
                t1 = time.perf_counter()
                for _ in range(10):
                    snap, _thumb, _notif = backend.load_snapshot(
                        page=1,
                        page_size=10,
                        periodic=True,
                        include_history=False,
                    )
                    self.assertTrue(snap.get("unchanged"))
                periodic_ms = (time.perf_counter() - t1) * 1000
                periodic_counts = dict(counts)

            self.assertEqual(full_counts["scandir"], 10)
            self.assertEqual(full_counts["iterdir"], 0)
            self.assertEqual(periodic_counts["scandir"], 0)
            self.assertEqual(periodic_counts["iterdir"], 0)
            self.assertEqual(periodic_counts["dotenv"], 0)
            self.assertEqual(periodic_counts["keyring"], 0)
            self.assertEqual(periodic_counts["history"], 0)
            self.assertLess(periodic_counts["sql"], full_counts["sql"])
            self.assertLess(periodic_ms, full_ms)

    def test_queue_tab_incremental_diff_reuses_cards_and_updates_first_badge(
        self,
    ) -> None:
        from PySide6.QtWidgets import QLabel

        from stories_app.ui.queue_tab import QueueTab

        qt = QueueTab()
        self.addCleanup(qt.close)
        qt.show()

        def _snap(names: list[tuple[int, str]]) -> dict:
            items = [
                {
                    "video_id": vid,
                    "filename": n,
                    "position": idx + 1,
                    "file_exists": True,
                    "media_check": {"ok": True, "summary": "9:16 OK"},
                }
                for idx, (vid, n) in enumerate(names)
            ]
            return {
                "queue": {
                    "remaining": items,
                    "posted_count": 0,
                    "total_in_cycle": len(items),
                },
                "cycle": {"id": 1, "remaining": len(items), "completed": 0},
            }

        qt.update_view(_snap([(1, "a.mp4"), (2, "b.mp4"), (3, "c.mp4"), (4, "d.mp4")]))
        self.app.processEvents()
        self.assertEqual(len(qt._remaining_widgets), 4)
        initial_cards = {k: id(entry[0]) for k, entry in qt._remaining_widgets.items()}

        # Removing index 0 reuses surviving cards without calling _clear_layout
        with patch.object(
            qt, "_clear_layout", side_effect=AssertionError("should not clear layout")
        ) as clear_mock:
            qt.update_view(_snap([(2, "b.mp4"), (3, "c.mp4"), (4, "d.mp4")]))
            self.app.processEvents()
        clear_mock.assert_not_called()
        self.assertEqual(len(qt._remaining_widgets), 3)
        for vid in (2, 3, 4):
            self.assertEqual(
                id(qt._remaining_widgets[("id", vid)][0]), initial_cards[("id", vid)]
            )

        # New index 0 ('b.mp4') badge updated to 'Próximo'
        first_badges = [
            lbl.text()
            for lbl in qt._remaining_widgets[("id", 2)][0].findChildren(QLabel)
            if lbl.text() == "Próximo"
        ]
        self.assertEqual(len(first_badges), 1)

        # Transition populated -> empty -> populated
        qt.update_view(_snap([]))
        self.app.processEvents()
        self.assertEqual(len(qt._remaining_widgets), 0)
        self.assertIsNotNone(qt._empty_card)

        qt.update_view(_snap([(5, "e.mp4")]))
        self.app.processEvents()
        self.assertEqual(len(qt._remaining_widgets), 1)
        self.assertIsNone(qt._empty_card)

    def test_hidden_queue_tab_defers_updates_until_activated(self) -> None:
        backend = self._make_backend()
        thumb_path = _make_jpg(self.tdir / "thumb.jpg")
        with (
            patch.object(stories, "media_probe", return_value=_probe_vertical_ok()),
            patch.object(stories, "make_thumbnail", return_value=thumb_path),
        ):
            win = MainWindow(backend, tray_available=False)
            self.addCleanup(win.shutdown_workers)
            self.addCleanup(win.close)
            win.show()
            self._pump_until(
                lambda: bool(win.snapshot) and win._snapshot_worker is None
            )

            # Active tab is 'Próximo' (not 'Fila') -> initial load initialized queue; subsequent updates defer
            self.assertIs(win.tabs.currentWidget(), win.next_tab)
            self.assertTrue(win._queue_initialized)
            self.assertFalse(win._queue_dirty)

            with patch.object(
                win.queue_tab, "update_view", wraps=win.queue_tab.update_view
            ) as spy_upd:
                win._apply_snapshot(win.snapshot, thumb_path, None)
                spy_upd.assert_not_called()
                self.assertTrue(win._queue_dirty)

                # Switching to Fila flushes the deferred update
                win.show_tab("queue")
                self.app.processEvents()
                spy_upd.assert_called_once()
                self.assertFalse(win._queue_dirty)


if __name__ == "__main__":
    unittest.main()
