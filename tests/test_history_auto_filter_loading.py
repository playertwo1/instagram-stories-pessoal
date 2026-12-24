"""Testes para auto-aplicação de filtros por data com debounce e estado de carregamento no Histórico."""

from __future__ import annotations

import os
import tempfile
import threading
import time
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QDate
from PySide6.QtWidgets import QApplication

import stories
from stories_app.engine import Clock
from stories_app.ui.app import AppBackend, MainWindow
from stories_app.ui.history_tab import HistoryTab


def _probe_vertical_ok() -> dict:
    return {
        "ok": True,
        "status": "ok",
        "width": 1080,
        "height": 1920,
        "duration": 5.0,
        "summary": "OK",
        "error": None,
    }


class HistoryAutoFilterLoadingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.vdir = self.root / "videos"
        self.vdir.mkdir()
        self.db_path = self.root / "state.sqlite3"
        self.session_path = self.root / "session.json"
        self.clock = Clock(
            lambda: datetime(2026, 12, 18, 9, 0, tzinfo=ZoneInfo("America/Sao_Paulo"))
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _pump_until(self, predicate, timeout: float = 4.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.app.processEvents()
            if predicate():
                return
            time.sleep(0.015)
        self.app.processEvents()
        self.assertTrue(predicate(), "Timeout aguardando condição na UI")

    def _pump_for(self, seconds: float) -> None:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.015)

    def _seed_history_db(self, count: int = 12) -> None:
        (self.vdir / "video_a.mp4").write_bytes(b"fake-mp4-data")
        conn = stories.database(self.db_path)
        stories.sync_files(conn, self.vdir)
        with conn:
            cycle_id = stories.ensure_cycle(conn)
            vid = conn.execute("SELECT id FROM videos ORDER BY id LIMIT 1").fetchone()[
                "id"
            ]
            for i in range(count):
                day = f"2026-12-{18 - i:02d}"
                status = "unknown" if i == 0 else ("posted" if i % 2 == 0 else "failed")
                conn.execute(
                    """INSERT INTO attempts(local_day, observed_local_day, cycle_id, video_id, status,
                       origin, started_at, finished_at, story_pk, error)
                       VALUES(?, ?, ?, ?, ?, 'scheduled', ?, ?, ?, ?)""",
                    (
                        day,
                        day,
                        cycle_id,
                        vid,
                        status,
                        f"{day}T09:00:00-03:00",
                        f"{day}T09:00:05-03:00",
                        f"pk-{i}" if status == "posted" else None,
                        "Erro de teste" if status == "failed" else None,
                    ),
                )

    def _make_backend(self) -> AppBackend:
        return AppBackend(
            db_path=self.db_path,
            video_dir=self.vdir,
            session_path=self.session_path,
            clock=self.clock,
            schedule_inspector=lambda: {
                "supported": True,
                "exists": True,
                "enabled": True,
                "task_name": "StoriesPessoal",
                "next_run": "19/12/2026 09:00",
            },
        )

    def test_date_toggle_and_debounced_date_edits_on_history_tab(self) -> None:
        tab = HistoryTab(initial_date=date(2026, 12, 18))
        self.addCleanup(tab.close)
        self.addCleanup(tab.stop_timers)

        self.assertFalse(hasattr(tab, "btn_filter"))
        self.assertFalse(hasattr(tab, "lbl_history_filter_error"))
        self.assertFalse(tab.btn_clear_filters.isEnabled())
        self.assertFalse(tab.date_filter_edit.isEnabled())
        self.assertFalse(tab.loading_strip.isVisible())

        emitted: list[tuple[int, str, str]] = []
        tab.filters_changed.connect(
            lambda: emitted.append((tab.page, tab.status_filter(), tab.date_filter()))
        )

        # Editing date while unchecked must NOT emit any refresh
        tab.date_filter_edit.setDate(QDate(2026, 12, 15))
        self._pump_for(0.35)
        self.assertEqual(emitted, [])

        # Toggling date checkbox on resets to page 1 and immediately emits refresh
        tab.page = 3
        tab.chk_date_filter.setChecked(True)
        self.assertTrue(tab.date_filter_edit.isEnabled())
        self.assertTrue(tab.btn_clear_filters.isEnabled())
        self.assertEqual(emitted, [(1, "all", "2026-12-15")])

        # Rapid date edits while checked debounce into a single page-1 refresh after 250ms
        tab.page = 2
        tab.date_filter_edit.setDate(QDate(2026, 12, 14))
        self._pump_for(0.08)
        tab.date_filter_edit.setDate(QDate(2026, 12, 13))
        self._pump_for(0.08)
        tab.date_filter_edit.setDate(QDate(2026, 12, 12))
        self.assertEqual(len(emitted), 1)

        self._pump_until(lambda: len(emitted) == 2, timeout=1.5)
        self.assertEqual(emitted[-1], (1, "all", "2026-12-12"))

        # Toggling date checkbox off immediately resets to page 1 and disables date picker & clear button
        tab.page = 2
        tab.chk_date_filter.setChecked(False)
        self.assertFalse(tab.date_filter_edit.isEnabled())
        self.assertFalse(tab.btn_clear_filters.isEnabled())
        self.assertEqual(emitted[-1], (1, "all", ""))

    def test_set_loading_and_set_busy_coordinate_resolve_buttons(self) -> None:
        tab = HistoryTab(initial_date=date(2026, 12, 18))
        self.addCleanup(tab.close)
        self.addCleanup(tab.stop_timers)
        tab.show()
        self.app.processEvents()

        snap = {
            "history": {
                "items": [
                    {
                        "id": 1,
                        "status": "unknown",
                        "status_label": "Resultado incerto",
                        "origin_label": "Manual",
                        "local_day": "2026-12-18",
                        "filename": "praia.mp4",
                    }
                ],
                "total": 24,
                "page_size": 10,
            }
        }
        tab.update_view(snap, busy=False)
        self.assertEqual(len(tab._history_resolve_buttons), 1)
        btn_res = tab._history_resolve_buttons[0]
        self.assertTrue(btn_res.isEnabled())
        self.assertFalse(tab.btn_prev_page.isEnabled())
        self.assertTrue(tab.btn_next_page.isEnabled())

        # Start global busy (e.g. publish/sync) and history loading concurrently
        tab.set_busy(True)
        tab.set_loading(True)
        self.assertTrue(tab.loading_strip.isVisible())
        self.assertEqual(tab.lbl_loading.text(), "Carregando histórico…")
        self.assertEqual(tab.loading_progress.minimum(), 0)
        self.assertEqual(tab.loading_progress.maximum(), 0)
        self.assertFalse(btn_res.isEnabled())
        self.assertFalse(tab.cmb_status.isEnabled())
        self.assertFalse(tab.chk_date_filter.isEnabled())
        self.assertFalse(tab.date_filter_edit.isEnabled())
        self.assertFalse(tab.btn_clear_filters.isEnabled())
        self.assertFalse(tab.btn_prev_page.isEnabled())
        self.assertFalse(tab.btn_next_page.isEnabled())

        # Finishing history load while global busy is still True must NOT re-enable resolve buttons
        tab.set_loading(False)
        self.assertFalse(tab.loading_strip.isVisible())
        self.assertFalse(btn_res.isEnabled())
        self.assertTrue(tab.cmb_status.isEnabled())
        self.assertTrue(tab.chk_date_filter.isEnabled())
        self.assertFalse(tab.date_filter_edit.isEnabled())
        self.assertFalse(tab.btn_prev_page.isEnabled())
        self.assertTrue(tab.btn_next_page.isEnabled())

        # Ending global busy restores resolve buttons
        tab.set_busy(False)
        self.assertTrue(btn_res.isEnabled())

    def test_window_refresh_history_locks_controls_and_restores_on_success_and_failure(
        self,
    ) -> None:
        self._seed_history_db(count=12)
        backend = self._make_backend()

        with (
            patch.object(stories, "media_probe", return_value=_probe_vertical_ok()),
            patch.object(
                stories, "make_thumbnail", side_effect=lambda p, output_path=None: p
            ),
        ):
            win = MainWindow(backend, tray_available=False)
            self.addCleanup(win.shutdown_workers)
            self.addCleanup(win.close)
            win.show()
            self._pump_until(
                lambda: bool(win.snapshot) and win._snapshot_worker is None
            )
            win.show_tab("history")
            self.app.processEvents()

            self.assertFalse(win.history_tab.loading_strip.isVisible())
            self.assertFalse(win.history_tab.btn_prev_page.isEnabled())
            self.assertTrue(win.history_tab.btn_next_page.isEnabled())
            self.assertFalse(win.history_tab.btn_clear_filters.isEnabled())

            # Gate HistoryWorker to observe active loading state
            orig_load_history = backend.load_history_page
            entered = threading.Event()
            release = threading.Event()

            def gated_load_history(*args, **kwargs):
                entered.set()
                release.wait(timeout=3)
                return orig_load_history(*args, **kwargs)

            with patch.object(
                backend, "load_history_page", side_effect=gated_load_history
            ):
                win.history_tab.btn_next_page.click()
                self.assertTrue(entered.wait(timeout=3))
                self.app.processEvents()

                self.assertTrue(win.history_tab.is_loading())
                self.assertTrue(win.history_tab.loading_strip.isVisible())
                self.assertFalse(win.history_tab.cmb_status.isEnabled())
                self.assertFalse(win.history_tab.chk_date_filter.isEnabled())
                self.assertFalse(win.history_tab.date_filter_edit.isEnabled())
                self.assertFalse(win.history_tab.btn_clear_filters.isEnabled())
                self.assertFalse(win.history_tab.btn_prev_page.isEnabled())
                self.assertFalse(win.history_tab.btn_next_page.isEnabled())
                for btn in win.history_tab._history_resolve_buttons:
                    self.assertFalse(btn.isEnabled())

                release.set()
                self._pump_until(
                    lambda: (
                        win._history_worker is None and not win.history_tab.is_loading()
                    )
                )

            self.assertFalse(win.history_tab.loading_strip.isVisible())
            self.assertTrue(win.history_tab.cmb_status.isEnabled())
            self.assertTrue(win.history_tab.chk_date_filter.isEnabled())
            self.assertFalse(win.history_tab.date_filter_edit.isEnabled())
            self.assertTrue(win.history_tab.btn_prev_page.isEnabled())
            self.assertFalse(win.history_tab.btn_next_page.isEnabled())

            # Verify failure also clears loading state and restores controls (including checked date picker)
            entered_fail = threading.Event()
            release_fail = threading.Event()

            def failing_load_history(*args, **kwargs):
                entered_fail.set()
                release_fail.wait(timeout=3)
                raise RuntimeError("Falha simulada no SQLite")

            with patch.object(
                backend, "load_history_page", side_effect=failing_load_history
            ):
                win.history_tab.chk_date_filter.setChecked(True)
                self.assertTrue(entered_fail.wait(timeout=3))
                self.app.processEvents()
                self.assertTrue(win.history_tab.loading_strip.isVisible())
                self.assertFalse(win.history_tab.date_filter_edit.isEnabled())

                release_fail.set()
                self._pump_until(
                    lambda: (
                        win._history_worker is None and not win.history_tab.is_loading()
                    )
                )

            self.assertFalse(win.history_tab.loading_strip.isVisible())
            self.assertTrue(win.history_tab.chk_date_filter.isChecked())
            self.assertTrue(win.history_tab.date_filter_edit.isEnabled())
            self.assertTrue(win.history_tab.btn_clear_filters.isEnabled())


if __name__ == "__main__":
    unittest.main()
