import json
import os
import sys
import tempfile
import threading
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PySide6.QtCore import QDate, QObject, Signal
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

import stories
from stories_app.engine import Clock, get_dashboard_snapshot, publish_confirmed
from stories_app.ui.app import AppBackend, MainWindow
from stories_app.ui.theme import APP_QSS
from stories_app.ui.widgets import ConfirmPublishDialog, ResolveAttemptDialog

TZ = ZoneInfo("America/Sao_Paulo")
FIXTURES_PATH = Path(__file__).resolve().parent / "fixtures" / "cenarios.json"


class _FakeTray(QObject):
    messageClicked = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.visible = True
        self.icon = None
        self.tooltip = ""
        self.messages: list[tuple[str, str]] = []

    def isVisible(self) -> bool:
        return self.visible

    def setIcon(self, icon) -> None:
        self.icon = icon

    def setToolTip(self, text: str) -> None:
        self.tooltip = text

    def showMessage(self, title: str, body: str, icon=None, msecs: int = 0) -> None:
        self.messages.append((title, body))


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


class V1UiIntegrityTests(unittest.TestCase):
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
        self.lock_path = self.base / "process.lock"
        self.session_path = self.base / "session.json"
        self.session_path.write_text('{"ok": true}', encoding="utf-8")
        self.now = [datetime(2026, 12, 2, 10, 0, tzinfo=TZ)]
        self.clock = Clock(lambda: self.now[0])
        self.upload_calls: list[str] = []
        self.sync_calls = 0
        self.startup_calls: list[bool] = []
        self.scenarios = {
            s["id"]: s
            for s in json.loads(FIXTURES_PATH.read_text(encoding="utf-8"))["scenarios"]
        }

    def _make_backend(self, *, uploader=None) -> AppBackend:
        def _fake_sync():
            self.sync_calls += 1

        def _fake_upload(staged: Path, thumb: Path, mode: str):
            self.upload_calls.append(staged.name)
            return type("Story", (), {"pk": f"pk-{len(self.upload_calls)}"})()

        return AppBackend(
            db_path=self.db_path,
            video_dir=self.vdir,
            work_dir=self.wdir,
            thumb_dir=self.tdir,
            lock_path=self.lock_path,
            session_path=self.session_path,
            clock=self.clock,
            drive_sync_fn=_fake_sync,
            uploader=uploader or _fake_upload,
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
            startup_toggle_fn=lambda enabled: (
                self.startup_calls.append(enabled) or enabled
            ),
            is_demo=True,
        )

    def _pump_until(self, cond, timeout_ms: int = 5000) -> None:
        elapsed = 0
        while elapsed < timeout_ms:
            self.app.processEvents()
            if cond():
                return
            QTest.qWait(25)
            elapsed += 25
        self.fail("Timeout aguardando atualização assíncrona da UI")

    def test_open_and_close_panel_do_not_publish_or_change_schedule(self) -> None:
        (self.vdir / "alpha.mp4").write_bytes(b"fake-mp4-alpha")
        conn = stories.database(self.db_path)
        stories.sync_files(conn, self.vdir)
        conn.close()

        backend = self._make_backend()
        fake_tray = _FakeTray()

        with (
            patch.object(stories, "media_probe", return_value=_probe_vertical_ok()),
            patch.object(
                stories, "make_thumbnail", side_effect=lambda p, output_path=None: p
            ),
        ):
            win = MainWindow(backend, tray_available=True)
            win.attach_tray(fake_tray)
            self.addCleanup(win.shutdown_workers)
            win.show()
            self._pump_until(lambda: bool(win.snapshot))

            self.assertEqual(
                win.snapshot["queue"]["empty_message"],
                "Ordem da próxima rodada ainda não definida",
            )
            self.assertEqual(self.upload_calls, [])
            self.assertEqual(self.sync_calls, 0)
            self.assertEqual(self.startup_calls, [])

            # Fechar com bandeja ativa apenas minimiza (hide) e não altera agendamento nem publica
            win.close()
            self.app.processEvents()
            self.assertFalse(win.isVisible())
            self.assertEqual(self.upload_calls, [])
            self.assertEqual(self.startup_calls, [])

            # Sair explicitamente também não altera agendamento nem cria rodada/tentativas
            win.allow_quit = True
            win.close()
            self.app.processEvents()

        conn = stories.database(self.db_path)
        try:
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM cycles").fetchone()[0], 0
            )
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM attempts").fetchone()[0], 0
            )
        finally:
            conn.close()

    def test_preview_swap_in_ui_blocks_and_requires_new_confirmation(self) -> None:
        scen = self.scenarios["PREVIA_TROCADA"]
        (self.vdir / f"{scen['headAfterSync']}.mp4").write_bytes(b"bytes-a")
        (self.vdir / f"{scen['previewCandidate']}.mp4").write_bytes(b"bytes-b")
        conn = stories.database(self.db_path)
        stories.sync_files(conn, self.vdir)
        with conn:
            cid = stories.ensure_cycle(conn)
        vid_a = conn.execute(
            "SELECT id FROM videos WHERE filename LIKE '%video-a%'"
        ).fetchone()["id"]
        vid_b = conn.execute(
            "SELECT id FROM videos WHERE filename LIKE '%video-b%'"
        ).fetchone()["id"]
        with conn:
            conn.execute("UPDATE cycle_items SET position=99 WHERE cycle_id=?", (cid,))
            conn.execute(
                "UPDATE cycle_items SET position=1 WHERE cycle_id=? AND video_id=?",
                (cid, vid_b),
            )
            conn.execute(
                "UPDATE cycle_items SET position=2 WHERE cycle_id=? AND video_id=?",
                (cid, vid_a),
            )
        conn.close()

        backend = self._make_backend()
        warnings: list[str] = []

        with (
            patch.object(stories, "media_probe", return_value=_probe_vertical_ok()),
            patch.object(
                stories, "make_thumbnail", side_effect=lambda p, output_path=None: p
            ),
            patch.object(
                QMessageBox,
                "warning",
                side_effect=lambda *args: warnings.append(str(args[2])),
            ),
        ):
            win = MainWindow(backend, tray_available=False)
            self.addCleanup(win.shutdown_workers)
            win.show()
            self._pump_until(lambda: bool(win.snapshot))

            self.assertEqual(
                win.next_tab.lbl_next_title.text(), f"{scen['previewCandidate']}.mp4"
            )

            # Cancelar diálogo de confirmação não publica nem cria tentativa
            with patch.object(
                ConfirmPublishDialog, "exec", return_value=QDialog.DialogCode.Rejected
            ):
                win.next_tab.btn_publish.click()
            self.app.processEvents()
            self.assertEqual(self.upload_calls, [])

            # Sincronização remove B do cache e muda cabeça para A antes de confirmar
            (self.vdir / f"{scen['previewCandidate']}.mp4").unlink()
            conn = stories.database(self.db_path)
            stories.sync_files(conn, self.vdir)
            conn.close()

            with patch.object(
                ConfirmPublishDialog, "exec", return_value=QDialog.DialogCode.Accepted
            ):
                win.next_tab.btn_publish.click()
                self._pump_until(
                    lambda: (
                        not win._busy and win.banners.action_error_banner.isVisible()
                    )
                )
                self._pump_until(
                    lambda: (
                        win.next_tab.lbl_next_title.text()
                        == f"{scen['headAfterSync']}.mp4"
                    )
                )

            self.assertEqual(len(self.upload_calls), scen["expectedUploadCalls"])
            self.assertEqual(warnings, [])
            self.assertIn(
                "mudou após a prévia",
                win.banners.action_error_banner.lbl_message.text(),
            )
            self.assertEqual(
                win.next_tab.lbl_next_title.text(), f"{scen['headAfterSync']}.mp4"
            )
            win.close()

        conn = stories.database(self.db_path)
        try:
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM attempts").fetchone()[0], 0
            )
        finally:
            conn.close()

    def test_uncertain_upload_in_ui_blocks_across_reopen_and_requires_resolution(
        self,
    ) -> None:
        (self.vdir / "inc.mp4").write_bytes(b"uncertain-video")
        (self.vdir / "inc2.mp4").write_bytes(b"next-video")
        conn = stories.database(self.db_path)
        stories.sync_files(conn, self.vdir)
        with conn:
            stories.ensure_cycle(conn)
        conn.close()

        def timeout_uploader(staged: Path, thumb: Path, mode: str):
            self.upload_calls.append(staged.name)
            raise TimeoutError("timeout-after-call")

        backend = self._make_backend(uploader=timeout_uploader)
        fake_tray = _FakeTray()
        warnings: list[str] = []

        with (
            patch.object(stories, "media_probe", return_value=_probe_vertical_ok()),
            patch.object(
                stories, "make_thumbnail", side_effect=lambda p, output_path=None: p
            ),
            patch.object(
                QMessageBox,
                "warning",
                side_effect=lambda *args: warnings.append(str(args[2])),
            ),
            patch.object(QMessageBox, "information"),
        ):
            win = MainWindow(backend, tray_available=True)
            win.attach_tray(fake_tray)
            self.addCleanup(win.shutdown_workers)
            win.show()
            self._pump_until(lambda: bool(win.snapshot))

            with patch.object(
                ConfirmPublishDialog, "exec", return_value=QDialog.DialogCode.Accepted
            ):
                win.next_tab.btn_publish.click()
                self._pump_until(
                    lambda: (
                        not win._busy
                        and win.snapshot.get("tray_state") == "needs_attention"
                    )
                )

            self.assertEqual(len(self.upload_calls), 1)
            self.assertFalse(win.next_tab.btn_publish.isEnabled())
            self.assertTrue(win.banners.banner.isVisible())
            self.assertEqual(
                win.header.lbl_status_pill.text(), "Aguardando verificação"
            )
            self.assertEqual(
                fake_tray.tooltip, "Stories Pessoal — Aguardando verificação"
            )
            win.allow_quit = True
            win.close()

            # Avança relógio para outro dia e reabre janela — bloqueio persiste e não repete
            self.now[0] = datetime(2026, 12, 3, 9, 5, tzinfo=TZ)
            backend2 = self._make_backend()
            win2 = MainWindow(backend2, tray_available=True)
            win2.attach_tray(fake_tray)
            self.addCleanup(win2.shutdown_workers)
            win2.show()
            self._pump_until(lambda: bool(win2.snapshot))

            self.assertEqual(win2.snapshot["tray_state"], "needs_attention")
            self.assertFalse(win2.next_tab.btn_publish.isEnabled())
            self.assertEqual(len(self.upload_calls), 1)

            # Resolução explícita como não publicado libera o vídeo
            with (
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
                win2.banners.btn_banner_action.click()
                self._pump_until(
                    lambda: win2.snapshot.get("tray_state") != "needs_attention"
                )

            self.assertTrue(win2.next_tab.btn_publish.isEnabled())
            self.assertEqual(len(self.upload_calls), 1)
            win2.allow_quit = True
            win2.close()

    def test_publishing_state_in_tray_and_history_filters_pagination(self) -> None:
        (self.vdir / "v1.mp4").write_bytes(b"video-1")
        conn = stories.database(self.db_path)
        stories.sync_files(conn, self.vdir)
        with conn:
            cid = stories.ensure_cycle(conn)
            vid = conn.execute("SELECT id FROM videos LIMIT 1").fetchone()["id"]
            statuses = [
                "posted",
                "failed",
                "posted",
                "failed",
                "posted",
                "failed",
                "posted",
                "failed",
                "posted",
                "failed",
                "posted",
                "failed",
            ]
            for i, st in enumerate(statuses):
                day = f"2026-11-{i + 1:02d}"
                conn.execute(
                    """INSERT INTO attempts(local_day, observed_local_day, cycle_id, video_id, status, started_at, origin)
                       VALUES(?,?,?,?,?,?,?)""",
                    (
                        day,
                        day if st == "posted" else None,
                        cid,
                        vid,
                        st,
                        f"{day}T12:00:00+00:00",
                        "manual" if i % 2 == 0 else "scheduled",
                    ),
                )
        conn.close()

        gate = threading.Event()
        entered = threading.Event()

        def slow_uploader(staged: Path, thumb: Path, mode: str):
            entered.set()
            gate.wait(timeout=5)
            self.upload_calls.append(staged.name)
            return type("Story", (), {"pk": "pk-slow-1"})()

        backend = self._make_backend(uploader=slow_uploader)
        fake_tray = _FakeTray()

        with (
            patch.object(stories, "media_probe", return_value=_probe_vertical_ok()),
            patch.object(
                stories, "make_thumbnail", side_effect=lambda p, output_path=None: p
            ),
            patch.object(QMessageBox, "information"),
        ):
            win = MainWindow(backend, tray_available=True)
            win.attach_tray(fake_tray)
            self.addCleanup(win.shutdown_workers)
            win.show()
            self._pump_until(lambda: bool(win.snapshot))

            # Mais de 5 itens paginados (12 total -> 10 na página 1, 2 na página 2)
            self.assertEqual(win.snapshot["history"]["total"], 12)
            self.assertIn("Página 1 de 2 (12 itens)", win.history_tab.lbl_page.text())
            self.assertIn("Última atualização:", win.next_tab.lbl_next_sync.text())

            win.history_tab.btn_next_page.click()
            self._pump_until(lambda: win.snapshot["history"]["page"] == 2)
            self.assertEqual(len(win.snapshot["history"]["items"]), 2)

            # Filtro por situação ('posted' -> 6 itens)
            idx_posted = win.history_tab.cmb_status.findData("posted")
            win.history_tab.cmb_status.setCurrentIndex(idx_posted)
            self._pump_until(
                lambda: (
                    win.snapshot["history"]["status_filter"] == "posted"
                    and win.snapshot["history"]["total"] == 6
                )
            )

            # Filtro por data (dd/MM/yyyy -> YYYY-MM-DD no backend, aplicado automaticamente)
            win.history_tab.chk_date_filter.setChecked(True)
            win.history_tab.date_filter_edit.setDate(QDate(2026, 11, 3))
            self._pump_until(
                lambda: (
                    win.snapshot["history"]["date_filter"] == "2026-11-03"
                    and win.snapshot["history"]["total"] == 1
                    and win._history_worker is None
                )
            )

            # Estado 'Em envio' durante publicação
            with patch.object(
                ConfirmPublishDialog, "exec", return_value=QDialog.DialogCode.Accepted
            ):
                win.next_tab.btn_publish.click()
                self.assertTrue(entered.wait(timeout=3))
                self.app.processEvents()
                self.assertEqual(win.header.lbl_status_pill.text(), "Em envio")
                self.assertEqual(fake_tray.tooltip, "Stories Pessoal — Em envio")
                self.assertFalse(win.next_tab.btn_publish.isEnabled())
                gate.set()
                self._pump_until(
                    lambda: (
                        not win._busy and win.snapshot.get("today_status") == "posted"
                    )
                )

            win.allow_quit = True
            win.close()

    def test_midnight_crossing_in_manual_publish_confirmed_blocks_same_day_job(
        self,
    ) -> None:
        scen = self.scenarios["MEIA_NOITE"]
        (self.vdir / "m1.mp4").write_bytes(b"midnight-a")
        (self.vdir / "m2.mp4").write_bytes(b"midnight-b")
        conn = stories.database(self.db_path)
        stories.sync_files(conn, self.vdir)
        with conn:
            stories.ensure_cycle(conn)

        t_start = datetime.fromisoformat(scen["attemptLocal"])
        t_obs = datetime.fromisoformat(scen["observedPublicationLocal"])
        t_job = datetime.fromisoformat(scen["nextJobLocal"])
        self.now[0] = t_start

        with patch.object(stories, "media_probe", return_value=_probe_vertical_ok()):
            snap = get_dashboard_snapshot(
                conn,
                video_dir=self.vdir,
                clock=self.clock,
                schedule_inspector=lambda: {
                    "supported": True,
                    "exists": False,
                    "enabled": False,
                    "task_name": "T",
                },
                session_path=self.session_path,
            )
        identity = snap["next_candidate"]["identity"]

        def midnight_uploader(staged: Path, thumb: Path, mode: str):
            self.upload_calls.append(staged.name)
            self.now[0] = t_obs
            return type("Story", (), {"pk": "pk-v1-midnight"})()

        with (
            patch.object(stories, "media_probe", return_value=_probe_vertical_ok()),
            patch.object(
                stories, "make_thumbnail", side_effect=lambda p, output_path=None: p
            ),
        ):
            res = publish_confirmed(
                conn,
                identity,
                uploader=midnight_uploader,
                clock=self.clock,
                video_dir=self.vdir,
                work_dir=self.wdir,
                thumb_dir=self.tdir,
                lock_path=self.lock_path,
            )
        self.assertTrue(res["ok"])
        row = conn.execute(
            "SELECT local_day, observed_local_day, status FROM attempts WHERE id=?",
            (res["attempt_id"],),
        ).fetchone()
        self.assertEqual(row["local_day"], "2026-12-01")
        self.assertEqual(row["observed_local_day"], scen["expectedPublicationDate"])

        # Disparo agendado às 09:00 de 02/12 não deve publicar segundo Story
        outer_uploads = self.upload_calls
        with (
            patch.object(stories, "VIDEO_DIR", self.vdir),
            patch.object(stories, "WORK_DIR", self.wdir),
            patch.object(stories, "DRIVE_ENABLED", False),
            patch.object(stories, "POST_TIME", "09:00"),
            patch.object(stories, "local_now", return_value=t_job),
            patch.object(stories, "media_probe", return_value=_probe_vertical_ok()),
            patch.object(
                stories, "make_thumbnail", side_effect=lambda p, output_path=None: p
            ),
        ):

            class FakeCl:
                def video_upload_to_story(
                    self, staged, thumbnail=None, resize_mode=None
                ):
                    outer_uploads.append(staged.name)
                    return type("S", (), {"pk": "unexpected"})()

            stories.publish(conn, scheduled=True, cl_factory=lambda: FakeCl())

        self.assertEqual(len(self.upload_calls), 1 + scen["expectedJobUploadCalls"])
        conn.close()


if __name__ == "__main__":
    unittest.main()
