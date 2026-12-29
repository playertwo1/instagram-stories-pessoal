"""Testes integrados das soluções de recuperação inline, estados unificados, polling/fingerprint e thumbnails atômicas."""

from __future__ import annotations

import sqlite3
import statistics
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

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtWidgets import QApplication, QMessageBox

import stories
from stories_app import health, scheduler_info
from stories_app.core import media as core_media
from stories_app.core.queries import SCHEMA_VERSION, clear_schema_cache
from stories_app.engine import Clock
from stories_app.engine.fingerprint import get_dashboard_state_fingerprint
from stories_app.health.schedule import _schedule_check
from stories_app.ui.app import MainWindow
from stories_app.ui.backend import AppBackend
from stories_app.ui.config_tab import ConfigTab
from stories_app.ui.diagnostics_tab import DiagnosticsTab
from stories_app.ui.onboarding import OnboardingChecklistWidget
from stories_app.ui.shell_widgets import ActionErrorBanner, FooterBar
from stories_app.ui.widgets import ActionBanner
from tests._ui_helpers import (
    make_synthetic_mp4,
    probe_vertical_ok,
    pump_until,
)

TZ = ZoneInfo("America/Sao_Paulo")


class UiRecoveryAndPollingPerfTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.vdir = self.base / "videos"
        self.vdir.mkdir()
        self.state_dir = self.base / "state"
        self.state_dir.mkdir()
        self.db_path = self.state_dir / "stories.sqlite3"
        self.session_path = self.state_dir / "session.json"
        self.session_path.write_text('{"ok": true}', encoding="utf-8")
        self.env_path = self.base / ".env"
        self.env_path.write_text(
            "IG_USERNAME=conta_demo\nDRIVE_ENABLED=false\nPOST_TIME=09:00\nTIMEZONE=America/Sao_Paulo\n",
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _make_health_service(self, **kwargs: object) -> health.HealthService:
        return health.HealthService(
            env_path=self.env_path,
            video_dir=self.vdir,
            state_dir=self.state_dir,
            session_path=self.session_path,
            db_path=self.db_path,
            which=lambda t: f"/bin/{t}",
            password_get=lambda _s, _u: "segredo",
            password_set=lambda _s, _u, _p: None,
            schedule_inspector=lambda: scheduler_info.build_schedule_status(
                supported=True,
                task_name="StoriesTask",
                exists=True,
                enabled=True,
                state="Ready",
                expected_timezone="America/Sao_Paulo",
                scheduled_time="09:00",
                time_mismatch=False,
            ),
            app_root=self.base,
            **kwargs,  # type: ignore[arg-type]
        )

    def _make_backend(self, *, clock: Clock | None = None) -> AppBackend:
        svc = self._make_health_service()
        return AppBackend(
            db_path=self.db_path,
            video_dir=self.vdir,
            work_dir=self.base / "work",
            thumb_dir=self.base / "thumbs",
            lock_path=self.state_dir / "process.lock",
            session_path=self.session_path,
            clock=clock or Clock(lambda: datetime(2026, 12, 2, 10, 0, tzinfo=TZ)),
            drive_sync_fn=lambda: None,
            schedule_inspector=svc.schedule_inspector,
            health_service=svc,
            is_demo=False,
        )

    # -- Solution #1: Unified loading & error states ---------------------------------------
    def test_unified_loading_error_post_busy_and_recovery_lifecycle(self) -> None:
        make_synthetic_mp4(self.vdir / "clip.mp4", 1080, 1920, "#112233")
        conn = stories.database(self.db_path)
        stories.sync_files(conn, self.vdir)
        with conn:
            stories.ensure_cycle(conn)
        conn.close()

        backend = self._make_backend()
        entered = threading.Event()
        release = threading.Event()
        mode = {"step": "block_then_fail"}
        orig_load = backend.load_snapshot

        def controlled_load(**kwargs: object):
            if mode["step"] == "block_then_fail":
                entered.set()
                release.wait(timeout=5)
                raise sqlite3.OperationalError("database is locked")
            return orig_load(**kwargs)  # type: ignore[arg-type]

        with (
            patch.object(stories, "media_probe", return_value=probe_vertical_ok()),
            patch.object(
                stories, "make_thumbnail", side_effect=lambda p, output_path=None: p
            ),
            patch.object(backend, "load_snapshot", side_effect=controlled_load),
        ):
            win = MainWindow(backend, tray_available=True)
            self.addCleanup(win.shutdown_workers)
            win.show()
            self.assertTrue(entered.wait(timeout=3))
            self.app.processEvents()

            # 1. Loading state before first snapshot
            self.assertEqual(win.header.lbl_status_pill.text(), "Carregando")
            self.assertFalse(win.header.btn_pause.isEnabled())
            self.assertFalse(win.footer.chk_startup.isEnabled())
            self.assertIs(
                win.next_tab.content_stack.currentWidget(), win.next_tab.loading_page
            )
            self.assertFalse(win.next_tab.btn_watch.isEnabled())
            self.assertFalse(win.next_tab.btn_frame.isEnabled())
            self.assertFalse(win.next_tab.btn_publish.isEnabled())

            # 2. Initial snapshot failure propagates across shell and all 3 tabs
            release.set()
            pump_until(
                lambda: (
                    win.next_tab.content_stack.currentWidget()
                    is win.next_tab.error_page
                )
            )
            self.assertEqual(win.header.lbl_status_pill.text(), "Erro ao atualizar")
            self.assertIn("indisponível", win.footer.lbl_schedule.text().lower())
            self.assertFalse(win.header.btn_pause.isEnabled())
            self.assertFalse(win.footer.chk_startup.isEnabled())
            self.assertIn(
                "Não foi possível carregar a fila",
                win.queue_tab.lbl_queue_header.text(),
            )

            # 3. Post-busy transition with empty snapshot must NOT reset badge to "Pronto"
            win._set_busy(True, "Sincronizando…", op_id="sync", syncing=True)
            win._set_busy(False)
            self.assertEqual(win.header.lbl_status_pill.text(), "Erro ao atualizar")
            self.assertFalse(win.header.btn_pause.isEnabled())
            self.assertFalse(win.footer.chk_startup.isEnabled())

            # 4. Retry button inside NextTab error card recovers cleanly
            mode["step"] = "ok"
            win.next_tab.next_error_card.buttons[0].click()
            pump_until(lambda: bool(win.snapshot))
            self.assertIs(
                win.next_tab.content_stack.currentWidget(), win.next_tab.preview_page
            )
            self.assertTrue(win.header.btn_pause.isEnabled())
            self.assertTrue(win.footer.chk_startup.isEnabled())
            win.close()

    # -- Solution #2: Inline recovery & schedule drift detection ---------------------------
    def test_config_tab_schedule_retry_action_works_when_clean_and_clears_banner(
        self,
    ) -> None:
        svc = self._make_health_service()
        calls: list[str] = []
        state = {"fail": True}

        def flaky_task_time(hhmm: str) -> tuple[bool, str]:
            calls.append(hhmm)
            if state["fail"]:
                return False, "acesso negado"
            return True, f"Tarefa atualizada para {hhmm}."

        cfg = ConfigTab(svc, task_time_fn=flaky_task_time)
        self.addCleanup(cfg.wait)
        self.addCleanup(cfg.close)
        cfg.show()
        pump_until(lambda: cfg.ed_user.text() == "conta_demo")

        cfg.ed_time.setText("14:30")
        with patch.object(QMessageBox, "warning") as warn_mock:
            cfg._save()
            pump_until(lambda: not cfg._saving and cfg.error_banner.isVisible())
            warn_mock.assert_not_called()

        self.assertFalse(cfg.has_unsaved_changes())
        self.assertEqual(cfg.error_banner.btn_action.text(), "Tentar atualizar horário")
        self.assertIsNotNone(cfg.error_banner.details_disclosure)

        state["fail"] = False
        cfg.error_banner.btn_action.click()
        pump_until(lambda: not cfg._saving and not cfg.error_banner.isVisible())
        self.assertEqual(calls, ["14:30", "14:30"])
        self.assertTrue(cfg.lbl_feedback.isVisible())

    def test_diagnostics_tab_inline_recovery_for_register_worker_and_login(
        self,
    ) -> None:
        svc = self._make_health_service(
            register_task_fn=lambda _t: (False, "acesso negado no agendador"),
        )
        diag = DiagnosticsTab(svc)
        self.addCleanup(diag.wait)
        self.addCleanup(diag.close)
        diag.show()

        # 1. register_task failure -> inline ActionErrorBanner, no QMessageBox.warning
        with patch.object(QMessageBox, "warning") as warn_mock:
            diag.register_task()
            pump_until(lambda: not diag._running and diag.error_banner.isVisible())
            warn_mock.assert_not_called()
        self.assertIn("acesso negado", diag.error_banner.lbl_message.text())
        self.assertEqual(diag.error_banner.btn_action.text(), "Tentar novamente")
        self.assertIsNotNone(diag.error_banner.details_disclosure)

        # 2. _worker_failed -> inline ActionErrorBanner with retry
        diag._retry_op = diag.run_all
        diag._worker_failed("falha inesperada no worker")
        self.assertTrue(diag.error_banner.isVisible())
        self.assertIn("falha inesperada", diag.error_banner.lbl_message.text())
        self.assertEqual(diag.error_banner.btn_action.text(), "Tentar novamente")

        # 3. _merge_login with tab="config" and technical_detail -> secondary button + disclosure
        goto_emitted: list[bool] = []
        diag.goto_config.connect(lambda: goto_emitted.append(True))
        diag._merge_login(
            health.CheckResult(
                "ig_login",
                "Login no Instagram",
                health.FAIL,
                "Senha ausente",
                "Configure a senha na aba Configuração.",
                tab="config",
                action="login",
                technical_detail="KeyringMissingError: no password",
            )
        )
        self.assertTrue(diag.error_banner.isVisible())
        self.assertTrue(diag.error_banner.btn_secondary.isVisible())
        self.assertEqual(diag.error_banner.btn_secondary.text(), "Abrir Configuração")
        self.assertIsNotNone(diag.error_banner.details_disclosure)
        diag.error_banner.btn_secondary.click()
        self.assertEqual(goto_emitted, [True])

    def test_schedule_time_drift_detection_across_inspector_health_onboarding_and_footer(
        self,
    ) -> None:
        ps_out = (
            '{"exists":true,"state":"Ready","enabled":true,'
            '"lastRun":"2026-12-02T09:00:00-03:00","nextRun":"2026-12-03T09:00:00-03:00",'
            '"lastResult":0,"scheduledTime":"09:00"}'
        )
        completed = subprocess.CompletedProcess(
            ["powershell"], 0, stdout=ps_out, stderr=""
        )
        with (
            patch.object(scheduler_info, "_is_windows", return_value=True),
            patch.object(subprocess, "run", return_value=completed),
            patch.object(
                scheduler_info,
                "_inspect_timezone",
                return_value={
                    "mismatch": False,
                    "system_timezone": "America/Sao_Paulo",
                },
            ),
        ):
            info = scheduler_info.inspect_windows_task(
                "StoriesTask",
                "America/Sao_Paulo",
                expected_post_time="14:30",
                use_cache=False,
            )
        self.assertEqual(info["scheduled_time"], "09:00")
        self.assertTrue(info["time_mismatch"])

        check = _schedule_check(lambda: info, expected_post_time="14:30")
        self.assertEqual(check.status, health.WARN)
        self.assertEqual(check.action, "register_task")
        self.assertIn("09:00", check.detail)
        self.assertIn("14:30", check.detail)

        snap = {
            "account": "conta_demo",
            "has_password": True,
            "session_ready": True,
            "queue": {"remaining": [{"filename": "a.mp4"}]},
            "post_time": "14:30",
            "schedule": info,
        }
        steps = {s["id"]: s for s in OnboardingChecklistWidget.compute_steps(snap)}
        self.assertFalse(steps["schedule"]["done"])

        footer = FooterBar()
        self.addCleanup(footer.close)
        footer.update_from_snapshot(snap, schedule_in_strip=False)
        self.assertIn("diverge do configurado", footer.lbl_schedule.text())
        self.assertFalse(footer.btn_register_task.isHidden())
        self.assertEqual(footer.btn_register_task.text(), "Atualizar agendamento")

    # -- Solution #3: Indexed fingerprint queries & tray caching ---------------------------
    def test_fingerprint_query_plan_migration_caching_notifications_and_benchmark(
        self,
    ) -> None:
        # 1. v2 -> v3 migration creates idx_attempts_resolved_at
        conn = stories.database(self.db_path)
        conn.execute("DROP INDEX IF EXISTS idx_attempts_resolved_at")
        conn.execute("PRAGMA user_version = 2")
        conn.commit()
        conn.close()
        clear_schema_cache()

        conn = stories.database(self.db_path)
        try:
            self.assertEqual(SCHEMA_VERSION, 3)
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 3)
            idx_names = {
                r["name"]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='attempts'"
                ).fetchall()
            }
            self.assertIn("idx_attempts_resolved_at", idx_names)

            # 2. EXPLAIN QUERY PLAN: zero TEMP B-TREE for ORDER BY and indexed resolved_at lookup
            plan_resolved = [
                r["detail"]
                for r in conn.execute(
                    "EXPLAIN QUERY PLAN SELECT resolved_at FROM attempts "
                    "WHERE resolved_at IS NOT NULL ORDER BY resolved_at DESC LIMIT 1"
                ).fetchall()
            ]
            self.assertTrue(
                any("idx_attempts_resolved_at" in d for d in plan_resolved),
                f"Expected idx_attempts_resolved_at in {plan_resolved}",
            )
            self.assertFalse(any("TEMP B-TREE" in d for d in plan_resolved))

            plan_claimed = [
                r["detail"]
                for r in conn.execute(
                    "EXPLAIN QUERY PLAN SELECT id, started_at FROM attempts "
                    "WHERE status = 'claimed' ORDER BY id DESC LIMIT 1"
                ).fetchall()
            ]
            self.assertFalse(any("TEMP B-TREE" in d for d in plan_claimed))
        finally:
            conn.close()

        # 3. Idle visible & hidden polls reuse cached tray status (0 extra get_tray_status_snapshot calls)
        backend = self._make_backend()
        import stories_app.ui.backend as backend_mod

        with (
            patch.object(stories, "media_probe", return_value=probe_vertical_ok()),
            patch.object(
                backend_mod,
                "get_tray_status_snapshot",
                wraps=backend_mod.get_tray_status_snapshot,
            ) as tray_mock,
        ):
            snap1, _thumb1, _notif1 = backend.load_snapshot(periodic=False)
            self.assertFalse(snap1.get("unchanged"))
            calls_after_first = tray_mock.call_count

            snap2, _thumb2, _notif2 = backend.load_snapshot(periodic=True)
            self.assertTrue(snap2.get("unchanged"))
            self.assertEqual(tray_mock.call_count, calls_after_first)

            tray_snap, _t3, _notif3 = backend.load_tray_status()
            self.assertEqual(tray_snap.get("tray_state"), snap1.get("tray_state"))
            self.assertEqual(tray_mock.call_count, calls_after_first)

            # External DB change invalidates cache
            from stories_app.engine import set_pause_until

            conn = stories.database(self.db_path)
            with conn:
                set_pause_until(
                    conn,
                    "2026-12-10",
                    clock=Clock(lambda: datetime(2026, 12, 2, 10, 5, tzinfo=TZ)),
                )
            conn.close()
            tray_snap2, _t4, _notif4 = backend.load_tray_status()
            self.assertEqual(tray_mock.call_count, calls_after_first + 1)
            self.assertEqual(tray_snap2.get("tray_state"), "paused")

        # 4. Dual consecutive incident notifications both deliver
        queued: list[dict[str, str]] = [
            {"kind": "a", "title": "Alerta 1", "body": "Primeiro"},
            {"kind": "b", "title": "Alerta 2", "body": "Segundo"},
        ]

        class _FakeTracker:
            def __init__(self, _conn: object, clock: object = None) -> None:
                pass

            def pending_notification(self, _status: dict) -> dict[str, str] | None:
                return queued.pop(0) if queued else None

        with patch.object(backend_mod, "IncidentTracker", _FakeTracker):
            backend._notifications_drained = False
            _s1, _t1, n1 = backend.load_tray_status()
            _s2, _t2, n2 = backend.load_tray_status()
            _s3, _t3, n3 = backend.load_tray_status()
        self.assertIsNotNone(n1)
        self.assertIsNotNone(n2)
        self.assertIsNone(n3)
        self.assertTrue(backend._notifications_drained)

        # 5. Synthetic 500-video / 5,000-attempt benchmark (< 10ms median)
        bench_db = self.base / "bench.sqlite3"
        bconn = stories.database(bench_db)
        try:
            with bconn:
                bconn.executemany(
                    "INSERT INTO videos(sha256, filename, active, first_seen_at, file_size, mtime_ns) "
                    "VALUES(?, ?, 1, '2026-01-01T00:00:00Z', 1024, 1)",
                    [(f"{i:064x}", f"v{i:04d}.mp4") for i in range(500)],
                )
                bconn.execute(
                    "INSERT INTO cycles(started_at, completed_at) VALUES('2026-01-01T00:00:00Z', NULL)"
                )
                bconn.executemany(
                    "INSERT INTO cycle_items(cycle_id, video_id, position, status) VALUES(1, ?, ?, 'pending')",
                    [(i + 1, i + 1) for i in range(500)],
                )
                bconn.executemany(
                    "INSERT INTO attempts(local_day, cycle_id, video_id, origin, status, "
                    "started_at, finished_at, resolved_at) "
                    "VALUES(?, 1, ?, 'auto', 'posted', '2026-01-01T09:00:00Z', "
                    "'2026-01-01T09:01:00Z', ?)",
                    [
                        (
                            f"2020-{i:05d}",
                            (i % 500) + 1,
                            f"2026-01-{(i % 28) + 1:02d}T10:00:00Z"
                            if i % 5 == 0
                            else None,
                        )
                        for i in range(5000)
                    ],
                )
            samples_ms: list[float] = []
            for _ in range(15):
                t0 = time.perf_counter()
                get_dashboard_state_fingerprint(
                    bconn, clock=Clock(lambda: datetime(2026, 12, 2, 10, 0, tzinfo=TZ))
                )
                samples_ms.append((time.perf_counter() - t0) * 1000.0)
            self.assertLess(
                statistics.median(samples_ms), 10.0, f"Median too slow: {samples_ms}"
            )
        finally:
            bconn.close()

    # -- Solution #5: ActionErrorBanner subclasses ActionBanner ----------------------------
    def test_action_error_banner_subclasses_action_banner_and_auto_hides_before_callback(
        self,
    ) -> None:
        banner = ActionErrorBanner()
        self.addCleanup(banner.close)
        self.assertIsInstance(banner, ActionBanner)
        self.assertEqual(banner.btn_dismiss.accessibleName(), "Fechar aviso de erro")

        was_hidden_in_cb: list[bool] = []
        banner.show_error(
            "Falha ao executar",
            action_text="Tentar novamente",
            on_action=lambda: was_hidden_in_cb.append(banner.isHidden()),
            technical_details="Traceback: erro",
        )
        self.assertFalse(banner.isHidden())
        self.assertIsNotNone(banner.details_disclosure)

        banner.set_actions_enabled(False)
        self.assertFalse(banner.btn_action.isEnabled())
        banner.set_actions_enabled(True)
        self.assertTrue(banner.btn_action.isEnabled())

        banner.btn_action.click()
        self.assertEqual(was_hidden_in_cb, [True])
        self.assertTrue(banner.isHidden())
        self.assertIsNone(banner.details_disclosure)

    # -- Solution #6: Atomic thumbnails & 0-byte cache recovery ----------------------------
    def test_make_thumbnail_atomic_cleanup_and_backend_zero_byte_recovery(self) -> None:
        src = self.vdir / "sample.mp4"
        make_synthetic_mp4(src, 1080, 1920, "#223344")
        dest = self.base / "thumbs" / "sample.jpg"
        dest.parent.mkdir(parents=True, exist_ok=True)

        # 1. CalledProcessError leaves no temp file and no dest
        with (
            patch.object(
                subprocess,
                "run",
                side_effect=subprocess.CalledProcessError(1, ["ffmpeg"], stderr="boom"),
            ),
            self.assertRaises(RuntimeError),
        ):
            core_media.make_thumbnail(src, dest)
        self.assertFalse(dest.exists())
        self.assertEqual(list(dest.parent.glob(".thumb_*")), [])

        # 2. Zero-byte ffmpeg output raises RuntimeError and leaves no 0-byte dest
        def fake_zero_byte(
            cmd: list[str], **_kwargs: object
        ) -> subprocess.CompletedProcess[str]:
            Path(cmd[-1]).write_bytes(b"")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with (
            patch.object(subprocess, "run", side_effect=fake_zero_byte),
            self.assertRaises(RuntimeError),
        ):
            core_media.make_thumbnail(src, dest)
        self.assertFalse(dest.exists())
        self.assertEqual(list(dest.parent.glob(".thumb_*")), [])

        # 3. Cancellable non-zero exit cleans up temp file
        class _FakeProc:
            returncode = 1
            stdout = None
            stderr = None

            def poll(self) -> int:
                return 1

            def communicate(self, timeout: float | None = None) -> tuple[str, str]:
                return ("", "ffmpeg error")

            def terminate(self) -> None:
                return None

            def kill(self) -> None:
                return None

        with (
            patch.object(subprocess, "Popen", return_value=_FakeProc()),
            self.assertRaises(RuntimeError),
        ):
            core_media.make_thumbnail(src, dest, cancel_event=threading.Event())
        self.assertFalse(dest.exists())
        self.assertEqual(list(dest.parent.glob(".thumb_*")), [])

        # 4. AppBackend.load_snapshot and load_framed_thumb recover from 0-byte cached files
        conn = stories.database(self.db_path)
        stories.sync_files(conn, self.vdir)
        with conn:
            stories.ensure_cycle(conn)
        sha = conn.execute("SELECT sha256 FROM videos LIMIT 1").fetchone()["sha256"]
        conn.close()

        backend = self._make_backend()
        backend.thumb_dir.mkdir(parents=True, exist_ok=True)
        cached_orig = backend.thumb_dir / f"{sha[:16]}.jpg"
        cached_orig.write_bytes(b"")

        snap, thumb_path, _notif = backend.load_snapshot(periodic=False)
        self.assertIsNotNone(thumb_path)
        assert thumb_path is not None
        self.assertGreater(Path(thumb_path).stat().st_size, 0)
        self.assertIsNone(snap.get("thumb_error"))

        from stories_app.framing import FramedCopyResult

        copy_sha = "c" * 64
        cached_framed = backend.thumb_dir / f"framed_{copy_sha[:16]}.jpg"
        cached_framed.write_bytes(b"")
        framed_copy = FramedCopyResult(
            original_sha256=sha,
            copy_path=src,
            copy_sha256=copy_sha,
            mode="fit",
            offset=0.0,
            width=1080,
            height=1920,
            duration=2.0,
            has_audio=True,
        )
        framed_thumb = backend.load_framed_thumb(framed_copy)
        self.assertIsNotNone(framed_thumb)
        assert framed_thumb is not None
        self.assertGreater(Path(framed_thumb).stat().st_size, 0)

    def test_history_filters_gated_before_initial_load_and_snapshot_not_corrupted(
        self,
    ) -> None:
        backend = self._make_backend()
        orig_load = backend.load_snapshot
        mode = {"fail": True}

        def controlled_load(**kwargs: object):
            if mode["fail"]:
                raise sqlite3.OperationalError("database is locked")
            return orig_load(**kwargs)  # type: ignore[arg-type]

        with (
            patch.object(backend, "load_snapshot", side_effect=controlled_load),
            patch.object(backend, "load_history_page") as hist_mock,
        ):
            win = MainWindow(backend, tray_available=True)
            self.addCleanup(win.shutdown_workers)
            win.show()
            pump_until(
                lambda: (
                    win.next_tab.content_stack.currentWidget()
                    is win.next_tab.error_page
                )
            )
            # Filters stay disabled on HistoryTab before any full snapshot succeeds
            self.assertFalse(win.history_tab.cmb_status.isEnabled())
            self.assertFalse(win.history_tab.chk_date_filter.isEnabled())
            self.assertFalse(win.history_tab.btn_clear_filters.isEnabled())
            self.assertFalse(win._has_loaded_snapshot())

            # Standalone refresh_history is a no-op before first full snapshot
            win.refresh_history()
            self.app.processEvents()
            hist_mock.assert_not_called()

            # Even if a stale history payload arrives, it must not poison win.snapshot
            win._on_history_loaded(
                win._history_seq,
                {"items": [], "page": 1, "total_pages": 1, "total": 0},
            )
            self.assertFalse(win._has_loaded_snapshot())
            self.assertEqual(win.snapshot, {})

            # Busy transition still preserves error state
            win._set_busy(True, "Sincronizando…")
            win._set_busy(False)
            self.assertEqual(win.header.lbl_status_pill.text(), "Erro ao atualizar")

            # Recovery enables HistoryTab filters
            mode["fail"] = False
            win.refresh_snapshot()
            pump_until(win._has_loaded_snapshot)
            self.assertTrue(win.history_tab.cmb_status.isEnabled())
            self.assertTrue(win.history_tab.chk_date_filter.isEnabled())
            win.close()

    def test_derived_snapshot_fingerprint_matches_standalone_and_avoids_extra_query(
        self,
    ) -> None:
        make_synthetic_mp4(self.vdir / "clip.mp4", 1080, 1920, "#112233")
        conn = stories.database(self.db_path)
        stories.sync_files(conn, self.vdir)
        with conn:
            stories.ensure_cycle(conn)
        conn.close()

        backend = self._make_backend()
        with (
            patch.object(stories, "media_probe", return_value=probe_vertical_ok()),
            patch.object(
                stories, "make_thumbnail", side_effect=lambda p, output_path=None: p
            ),
            patch(
                "stories_app.ui.backend.get_dashboard_state_fingerprint",
                wraps=get_dashboard_state_fingerprint,
            ) as fp_spy,
        ):
            snap, _thumb, _notif = backend.load_snapshot(periodic=False)
            self.assertFalse(snap.get("unchanged", False))
            self.assertEqual(fp_spy.call_count, 0)

            # Compare derived DB fingerprint directly against standalone query
            conn2 = stories.database(self.db_path)
            try:
                standalone = get_dashboard_state_fingerprint(conn2, clock=backend.clock)
            finally:
                conn2.close()
            assert backend._last_snapshot_fingerprint is not None
            self.assertEqual(backend._last_snapshot_fingerprint[0], standalone)

            # Subsequent periodic poll hits unchanged=True immediately
            snap_periodic, _thumb2, _notif2 = backend.load_snapshot(periodic=True)
            self.assertTrue(snap_periodic.get("unchanged"))
            self.assertEqual(fp_spy.call_count, 1)

    def test_periodic_poll_failure_invalidates_fingerprint_and_recovers_shell(
        self,
    ) -> None:
        make_synthetic_mp4(self.vdir / "clip.mp4", 1080, 1920, "#112233")
        conn = stories.database(self.db_path)
        stories.sync_files(conn, self.vdir)
        with conn:
            stories.ensure_cycle(conn)
        conn.close()

        backend = self._make_backend()
        state = {"fail_next": False}
        seen_unchanged: list[bool] = []
        orig_load = backend.load_snapshot

        def controlled_load(**kwargs: object):
            if state["fail_next"]:
                state["fail_next"] = False
                raise sqlite3.OperationalError("database is locked")
            snap, thumb, notif = orig_load(**kwargs)  # type: ignore[arg-type]
            seen_unchanged.append(bool(snap.get("unchanged")))
            return snap, thumb, notif

        with (
            patch.object(stories, "media_probe", return_value=probe_vertical_ok()),
            patch.object(
                stories, "make_thumbnail", side_effect=lambda p, output_path=None: p
            ),
            patch.object(backend, "load_snapshot", side_effect=controlled_load),
        ):
            win = MainWindow(backend, tray_available=True)
            self.addCleanup(win.shutdown_workers)
            win.show()
            pump_until(lambda: bool(win.snapshot))

            orig_headline = win.header.lbl_subtitle.text()
            orig_pill = win.header.lbl_status_pill.text()
            self.assertEqual(win._snapshot_state, "ready")
            self.assertIsNotNone(backend._last_snapshot_fingerprint)
            self.assertTrue(win.banners.banner.isHidden())

            # 1. Transient periodic poll failure on loaded window
            state["fail_next"] = True
            fail_seq = win.refresh_snapshot(periodic=True)
            pump_until(
                lambda: (
                    win._snapshot_state == "failed"
                    and not win.banners.banner.isHidden()
                )
            )
            self.assertEqual(win.header.lbl_status_pill.text(), "Erro ao atualizar")
            self.assertIn("database is locked", win.banners.banner.lbl_message.text())
            self.assertIsNone(backend._last_snapshot_fingerprint)

            # 2. First healthy periodic poll with unchanged DB performs full load & restores shell
            seen_unchanged.clear()
            recover_seq = win.refresh_snapshot(periodic=True)
            pump_until(lambda: win._applied_snapshot_seq >= recover_seq)
            self.assertEqual(seen_unchanged, [False])
            self.assertEqual(win._snapshot_state, "ready")
            self.assertEqual(win._snapshot_error, "")
            self.assertEqual(win.header.lbl_subtitle.text(), orig_headline)
            self.assertEqual(win.header.lbl_status_pill.text(), orig_pill)
            self.assertTrue(win.banners.banner.isHidden())
            self.assertIsNotNone(backend._last_snapshot_fingerprint)

            # 3. Subsequent healthy periodic poll still takes unchanged=True fast path
            seen_unchanged.clear()
            fast_seq = win.refresh_snapshot(periodic=True)
            pump_until(lambda: win._applied_snapshot_seq >= fast_seq)
            self.assertEqual(seen_unchanged, [True])

            # 4. Out-of-order stale failure does NOT invalidate cache or flip _snapshot_state
            fp_before = backend._last_snapshot_fingerprint
            win._on_snapshot_failed(fail_seq, "erro atrasado")
            self.assertEqual(win._snapshot_state, "ready")
            self.assertEqual(backend._last_snapshot_fingerprint, fp_before)

            # 5. Defensive unchanged=True recovery directly in _apply_snapshot
            win._on_snapshot_failed(win._snapshot_seq, "erro defensivo")
            self.assertEqual(win._snapshot_state, "failed")
            self.assertFalse(win.banners.banner.isHidden())
            win._apply_snapshot(
                {
                    "unchanged": True,
                    "tray_state": win.snapshot.get("tray_state", "ready"),
                    "tray_label": win.snapshot.get("tray_label", "Pronto"),
                    "pause": win.snapshot.get("pause") or {},
                },
                None,
                None,
            )
            self.assertEqual(win._snapshot_state, "ready")
            self.assertEqual(win._snapshot_error, "")
            self.assertEqual(win.header.lbl_subtitle.text(), orig_headline)
            self.assertEqual(win.header.lbl_status_pill.text(), orig_pill)
            self.assertTrue(win.banners.banner.isHidden())

            # 6. Failure during busy clears _snapshot_state when busy ends
            win._set_busy(True, "Sincronizando…", op_id="sync", syncing=True)
            win._on_snapshot_failed(win._snapshot_seq, "falha durante busy")
            self.assertEqual(win._snapshot_state, "failed")
            win._set_busy(False)
            self.assertEqual(win._snapshot_state, "ready")
            self.assertEqual(win._snapshot_error, "")
            self.assertEqual(win.header.lbl_status_pill.text(), orig_pill)
            win.close()


if __name__ == "__main__":
    unittest.main()
