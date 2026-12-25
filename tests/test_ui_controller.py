"""Testes do coordenador compartilhado UIStateController, feedback unificado e estilos."""

from __future__ import annotations

import os
import subprocess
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

from PySide6.QtGui import QAction, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox, QSystemTrayIcon

import stories
from stories_app import health
from stories_app.engine import Clock
from stories_app.framing import FramedCopyResult
from stories_app.ui.app import AppBackend, MainWindow
from stories_app.ui.dialogs import (
    ConfirmPublishDialog,
    PauseDialog,
    ResolveAttemptDialog,
)
from stories_app.ui.framing_dialog import FramingDialog
from stories_app.ui.theme import APP_QSS, PALETTE
from stories_app.ui.widgets import AsyncProgressBar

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


class UiControllerTests(unittest.TestCase):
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
        (self.vdir / "story_terca.mp4").write_bytes(b"video-bytes-1")

        conn = stories.database(self.db_path)
        stories.sync_files(conn, self.vdir)
        with conn:
            cid = stories.ensure_cycle(conn)
            vid = conn.execute("SELECT id FROM videos LIMIT 1").fetchone()["id"]
            conn.execute(
                """INSERT INTO attempts(local_day, cycle_id, video_id, status, started_at, origin)
                   VALUES(?,?,?,?,?,?)""",
                (
                    "2026-12-01",
                    cid,
                    vid,
                    "unknown",
                    "2026-12-01T12:00:00+00:00",
                    "manual",
                ),
            )
        conn.close()

        self.now = datetime(2026, 12, 2, 10, 0, tzinfo=TZ)
        self.clock = Clock(lambda: self.now)
        self.vault: dict[tuple[str, str], str] = {
            ("InstagramStoriesPessoal", "conta_demo"): "segredo"
        }

    def _pump_until(self, cond, timeout_ms: int = 5000) -> None:
        elapsed = 0
        while elapsed < timeout_ms:
            self.app.processEvents()
            if cond():
                return
            QTest.qWait(20)
            elapsed += 20
        self.fail("Timeout aguardando atualização assíncrona da UI")

    def _make_health_service(
        self, *, login_fn=None, register_task_fn=None, configured: bool = True
    ) -> health.HealthService:
        svc = health.HealthService(
            env_path=self.base / ".env",
            video_dir=self.vdir,
            state_dir=self.base / "state",
            session_path=self.session_path,
            db_path=self.db_path,
            stories_module=None,
            which=lambda t: f"/bin/{t}",
            runner=lambda *a, **k: subprocess.CompletedProcess(a, 0, "ok\n", ""),
            password_get=lambda s, u: self.vault.get((s, u)),
            password_set=lambda s, u, p: self.vault.__setitem__((s, u), p),
            schedule_inspector=lambda: {
                "supported": True,
                "exists": True,
                "enabled": True,
                "last_result": 0,
            },
            register_task_fn=register_task_fn
            or (lambda hhmm: (True, f"Tarefa ativada às {hhmm}.")),
            login_fn=login_fn or (lambda: object()),
            enable_active=True,
        )
        if configured:
            svc.save(
                {
                    "IG_USERNAME": "conta_demo",
                    "POST_TIME": "09:00",
                    "TIMEZONE": "America/Sao_Paulo",
                    "DRIVE_ENABLED": "false",
                    "DRIVE_REMOTE": "",
                }
            )
        return svc

    def _make_window(
        self,
        *,
        drive_sync_fn=None,
        uploader=None,
        health_service=None,
        is_demo: bool = True,
    ) -> tuple[MainWindow, dict[str, QAction]]:
        svc = health_service or self._make_health_service()
        backend = AppBackend(
            db_path=self.db_path,
            video_dir=self.vdir,
            work_dir=self.wdir,
            thumb_dir=self.tdir,
            lock_path=self.base / "process.lock",
            session_path=self.session_path,
            clock=self.clock,
            drive_sync_fn=drive_sync_fn or (lambda: None),
            uploader=uploader or (lambda s, t, m: type("S", (), {"pk": "pk-ok-1"})()),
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
            is_demo=is_demo,
        )
        win = MainWindow(backend, tray_available=True)
        win._startup_diag_timer.stop()
        self.addCleanup(win.shutdown_workers)
        self.addCleanup(win.close)

        tray = QSystemTrayIcon(win)
        actions = {
            "sync": QAction("Atualizar fila", win),
            "pause_status": QAction("Pausado até …", win),
            "pause": QAction("Pausar até…", win),
            "test": QAction("Testar se está tudo ok", win),
        }
        win.attach_tray(
            tray,
            sync_action=actions["sync"],
            pause_status_action=actions["pause_status"],
            pause_action=actions["pause"],
            test_action=actions["test"],
        )
        win.show()
        self._pump_until(lambda: bool(win.snapshot))
        return win, actions

    def test_cross_surface_busy_lock_from_mainwindow_diagnostics_and_config(
        self,
    ) -> None:
        sync_entered = threading.Event()
        sync_release = threading.Event()

        def gated_sync() -> None:
            sync_entered.set()
            sync_release.wait(timeout=5)

        with (
            patch.object(stories, "media_probe", return_value=_probe_vertical_ok()),
            patch.object(
                stories, "make_thumbnail", side_effect=lambda p, output_path=None: p
            ),
        ):
            win, tray_actions = self._make_window(drive_sync_fn=gated_sync)
            self.assertTrue(win.history_tab._history_resolve_buttons)

            # 1) Job iniciado na MainWindow bloqueia bandeja, Histórico, btn_watch, chk_startup, ConfigTab e DiagnosticsTab
            win.trigger_sync()
            self.assertTrue(sync_entered.wait(timeout=3))
            self.app.processEvents()

            self.assertTrue(
                win.tabs.isEnabled()
            )  # navegação somente leitura permanece disponível
            win.show_tab("history")
            self.assertIs(win.tabs.currentWidget(), win.history_tab)
            self.assertFalse(tray_actions["sync"].isEnabled())
            self.assertFalse(tray_actions["pause"].isEnabled())
            self.assertFalse(tray_actions["test"].isEnabled())
            self.assertFalse(win.next_tab.btn_watch.isEnabled())
            self.assertFalse(win.footer.chk_startup.isEnabled())
            self.assertTrue(
                all(not b.isEnabled() for b in win.history_tab._history_resolve_buttons)
            )
            for widget in (
                win.config_tab.ed_user,
                win.config_tab.chk_drive,
                win.config_tab.ed_remote,
                win.config_tab.ed_time,
                win.config_tab.cmb_tz,
                win.config_tab.ed_pwd,
                win.config_tab.btn_save,
                win.config_tab.btn_revert,
                win.diag_tab.btn_run,
                win.diag_tab.btn_login,
            ):
                self.assertFalse(
                    widget.isEnabled(),
                    f"{widget} deveria estar desabilitado durante sync",
                )

            sync_release.set()
            self._pump_until(lambda: not win._busy)
            self.assertTrue(tray_actions["sync"].isEnabled())
            self.assertTrue(tray_actions["pause"].isEnabled())
            self.assertTrue(tray_actions["test"].isEnabled())
            self.assertTrue(win.footer.chk_startup.isEnabled())
            self.assertTrue(
                all(b.isEnabled() for b in win.history_tab._history_resolve_buttons)
            )

            # 2) Job iniciado na DiagnosticsTab bloqueia MainWindow, bandeja e ConfigTab
            diag_entered = threading.Event()
            diag_release = threading.Event()
            orig_run_all = win.diag_tab.service.run_all

            def gated_run_all():
                diag_entered.set()
                diag_release.wait(timeout=5)
                return orig_run_all()

            with patch.object(
                win.diag_tab.service, "run_all", side_effect=gated_run_all
            ):
                win.diag_tab.run_all()
                self.assertTrue(diag_entered.wait(timeout=3))
                self.app.processEvents()
                self.assertTrue(win._busy)
                self.assertFalse(win.header.btn_sync.isEnabled())
                self.assertFalse(win.header.btn_pause.isEnabled())
                self.assertFalse(win.next_tab.btn_watch.isEnabled())
                self.assertFalse(win.footer.chk_startup.isEnabled())
                self.assertFalse(tray_actions["sync"].isEnabled())
                self.assertFalse(tray_actions["pause"].isEnabled())
                self.assertFalse(tray_actions["test"].isEnabled())
                self.assertFalse(win.config_tab.ed_user.isEnabled())
                diag_release.set()
                self._pump_until(lambda: not win._busy)

            # 3) Job de atualização de horário na ConfigTab bloqueia todos os campos da ConfigTab, MainWindow e bandeja
            sched_entered = threading.Event()
            sched_release = threading.Event()

            def gated_task_time(hhmm: str) -> tuple[bool, str]:
                sched_entered.set()
                sched_release.wait(timeout=5)
                return True, f"Horário atualizado para {hhmm}."

            win.config_tab.task_time_fn = gated_task_time
            win.config_tab.ed_time.setText("19:30")
            self.assertTrue(win.config_tab.btn_save.isEnabled())
            win.config_tab._save()
            self.assertTrue(sched_entered.wait(timeout=3))
            self.app.processEvents()
            self.assertTrue(win._busy)
            self.assertFalse(win.config_tab.ed_user.isEnabled())
            self.assertFalse(win.config_tab.cmb_tz.isEnabled())
            self.assertFalse(win.config_tab.chk_drive.isEnabled())
            self.assertFalse(win.header.btn_sync.isEnabled())
            self.assertFalse(tray_actions["sync"].isEnabled())
            self.assertFalse(win.diag_tab.btn_run.isEnabled())
            sched_release.set()
            self._pump_until(lambda: not win._busy)
            self.assertTrue(win.banners.feedback_banner.isVisible())
            self.assertIn("19:30", win.banners.feedback_banner.lbl_message.text())
            self.assertFalse(win.config_tab.lbl_feedback.isVisible())

    def test_snapshot_refresh_during_busy_does_not_overwrite_subtitle_on_incomplete_setup(
        self,
    ) -> None:
        self.session_path.unlink()
        sync_entered = threading.Event()
        sync_release = threading.Event()

        def gated_sync() -> None:
            sync_entered.set()
            sync_release.wait(timeout=5)

        svc = self._make_health_service(configured=False)
        with (
            patch.object(stories, "media_probe", return_value=_probe_vertical_ok()),
            patch.object(
                stories, "make_thumbnail", side_effect=lambda p, output_path=None: p
            ),
        ):
            win, _ = self._make_window(
                drive_sync_fn=gated_sync, health_service=svc, is_demo=False
            )
            self.assertFalse(
                win.next_tab.onboarding.setup_card.isHidden()
            )  # faixa de configuração inicial (substitui next_stack)
            self.assertIn(
                "Configuração inicial pendente", win.header.lbl_subtitle.text()
            )

            win.trigger_sync()
            self.assertTrue(sync_entered.wait(timeout=3))
            self.app.processEvents()
            self.assertEqual(win.header.lbl_subtitle.text(), "Atualizando fila…")

            # Simula snapshot polling chegando durante a operação ocupada
            win._apply_snapshot(dict(win.snapshot), None, None)
            self.assertEqual(win.header.lbl_subtitle.text(), "Atualizando fila…")

            sync_release.set()
            self._pump_until(lambda: not win._busy)
            self.assertIn(
                "Configuração inicial pendente", win.header.lbl_subtitle.text()
            )

    def test_routine_completions_route_to_action_banner_and_failures_to_warning(
        self,
    ) -> None:
        # Remove tentativa incerta para permitir publicação limpa
        conn = stories.database(self.db_path)
        with conn:
            conn.execute("DELETE FROM attempts")
        conn.close()

        with (
            patch.object(stories, "media_probe", return_value=_probe_vertical_ok()),
            patch.object(
                stories, "make_thumbnail", side_effect=lambda p, output_path=None: p
            ),
            patch.object(QMessageBox, "information") as info_mock,
            patch.object(QMessageBox, "warning") as warn_mock,
        ):
            win, _ = self._make_window()

            # Pause -> ActionBanner
            with (
                patch.object(
                    PauseDialog, "exec", return_value=int(QDialog.DialogCode.Accepted)
                ),
                patch.object(
                    PauseDialog, "selected_iso_day", return_value="2026-12-06"
                ),
            ):
                win.trigger_pause_or_resume()
                self._pump_until(
                    lambda: (
                        not win._busy
                        and bool((win.snapshot.get("pause") or {}).get("active"))
                    )
                )
            self.assertTrue(win.banners.feedback_banner.isVisible())
            self.assertIn(
                "pausado", win.banners.feedback_banner.lbl_message.text().lower()
            )

            # Resume -> ActionBanner
            win.trigger_pause_or_resume()
            self._pump_until(
                lambda: (
                    not win._busy
                    and not bool((win.snapshot.get("pause") or {}).get("active"))
                )
            )
            self.assertTrue(win.banners.feedback_banner.isVisible())
            self.assertIn(
                "retomado", win.banners.feedback_banner.lbl_message.text().lower()
            )

            # Dismiss button hides banner and stops timer
            win.banners.feedback_banner.btn_dismiss.click()
            self.assertFalse(win.banners.feedback_banner.isVisible())
            self.assertFalse(win.banners._feedback_timer.isActive())

            # Publish -> ActionBanner (sem QMessageBox.information)
            with patch.object(
                ConfirmPublishDialog,
                "exec",
                return_value=int(QDialog.DialogCode.Accepted),
            ):
                win._open_publish_confirmation()
                self._pump_until(
                    lambda: (
                        not win._busy and win.snapshot.get("today_status") == "posted"
                    )
                )
            self.assertTrue(win.banners.feedback_banner.isVisible())

            # Resolve -> ActionBanner
            with (
                patch.object(
                    win.backend,
                    "resolve",
                    return_value={"ok": True, "message": "Tentativa confirmada."},
                ),
                patch.object(
                    ResolveAttemptDialog,
                    "exec",
                    return_value=int(QDialog.DialogCode.Accepted),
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
                win._open_resolve_dialog({"id": 1, "filename": "story_terca.mp4"})
                self._pump_until(lambda: not win._busy)
            self.assertIn(
                "Tentativa confirmada", win.banners.feedback_banner.lbl_message.text()
            )

            # Login -> ActionBanner
            with patch.object(
                QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes
            ):
                win.trigger_login()
                self._pump_until(lambda: not win._busy)
            self.assertTrue(win.banners.feedback_banner.isVisible())

            # Register task -> ActionBanner
            win.trigger_register_task()
            self._pump_until(lambda: not win._busy)
            self.assertTrue(win.banners.feedback_banner.isVisible())
            self.assertIn(
                "Tarefa ativada", win.banners.feedback_banner.lbl_message.text()
            )

            # Settings save & password save -> ActionBanner sem duplicar labels inline na ConfigTab
            win.config_tab.ed_user.setText("nova_conta")
            win.config_tab._save()
            self.assertTrue(win.banners.feedback_banner.isVisible())
            self.assertFalse(win.config_tab.lbl_feedback.isVisible())

            win.config_tab.ed_pwd.setText("nova-senha")
            win.config_tab._save()
            self._pump_until(lambda: not win._busy)
            self.assertTrue(win.banners.feedback_banner.isVisible())
            self.assertFalse(win.config_tab.lbl_feedback.isVisible())

            info_mock.assert_not_called()
            warn_mock.assert_not_called()

            # Falha na atualização de horário exibe apenas QMessageBox.warning (sem inline duplicado)
            win.config_tab.task_time_fn = lambda _t: (False, "permissão negada")
            win.config_tab.ed_time.setText("20:00")
            win.config_tab._save()
            self._pump_until(lambda: not win._busy)
            warn_mock.assert_called_once()
            self.assertFalse(win.config_tab.lbl_feedback.isVisible())

    def test_config_tab_dirty_tracking_disables_save_and_revert_when_clean(
        self,
    ) -> None:
        with (
            patch.object(stories, "media_probe", return_value=_probe_vertical_ok()),
            patch.object(
                stories, "make_thumbnail", side_effect=lambda p, output_path=None: p
            ),
        ):
            win, _ = self._make_window()
            cfg = win.config_tab

            self.assertFalse(cfg.btn_save.isEnabled())
            self.assertFalse(cfg.btn_revert.isEnabled())

            cfg.ed_user.setText("outro_usuario")
            self.assertTrue(cfg.btn_save.isEnabled())
            self.assertTrue(cfg.btn_revert.isEnabled())

            # Cancelar confirmação mantém alterações não salvas
            with patch(
                "stories_app.ui.config_tab.confirm_revert_config", return_value=False
            ) as rev_mock:
                cfg.btn_revert.click()
            rev_mock.assert_called_once()
            self.assertEqual(cfg.ed_user.text(), "outro_usuario")
            self.assertTrue(cfg.btn_save.isEnabled())

            # Confirmar descarta alterações
            with patch(
                "stories_app.ui.config_tab.confirm_revert_config", return_value=True
            ) as rev_mock:
                cfg.btn_revert.click()
            rev_mock.assert_called_once()
            self.assertEqual(cfg.ed_user.text(), "conta_demo")
            self.assertFalse(cfg.btn_save.isEnabled())
            self.assertFalse(cfg.btn_revert.isEnabled())

            cfg.ed_pwd.setText("senha-temporaria")
            self.assertTrue(cfg.btn_save.isEnabled())
            self.assertTrue(cfg.btn_revert.isEnabled())

            with patch(
                "stories_app.ui.config_tab.confirm_revert_config", return_value=True
            ) as rev_mock:
                cfg.btn_revert.click()
            rev_mock.assert_called_once_with(cfg, has_password_input=True)
            self.assertEqual(cfg.ed_pwd.text(), "")
            self.assertFalse(cfg.btn_save.isEnabled())
            self.assertFalse(cfg.btn_revert.isEnabled())

    def test_shared_instagram_login_confirmation_across_entry_points(self) -> None:
        login_calls: list[bool] = []
        svc = self._make_health_service(
            login_fn=lambda: login_calls.append(True) or object()
        )

        with (
            patch.object(stories, "media_probe", return_value=_probe_vertical_ok()),
            patch.object(
                stories, "make_thumbnail", side_effect=lambda p, output_path=None: p
            ),
        ):
            win, _ = self._make_window(health_service=svc)

            # Cancelar confirmação impede login em ambos os pontos de entrada
            with patch.object(
                QMessageBox, "question", return_value=QMessageBox.StandardButton.No
            ) as q_mock:
                win.trigger_login()
                win.diag_tab._ask_login()
            self.assertEqual(q_mock.call_count, 2)
            self.assertEqual(
                q_mock.call_args_list[0].args[1:], q_mock.call_args_list[1].args[1:]
            )
            self.assertEqual(login_calls, [])

    def test_status_pill_uses_update_badge_and_framing_widgets_consistency(
        self,
    ) -> None:
        with (
            patch.object(stories, "media_probe", return_value=_probe_vertical_ok()),
            patch.object(
                stories, "make_thumbnail", side_effect=lambda p, output_path=None: p
            ),
        ):
            win, _ = self._make_window()

            # Next tab usa AsyncProgressBar compartilhado
            self.assertIsInstance(win.next_tab.framing_progress_box, AsyncProgressBar)

            # Status pill mantém mesma geometria/tipografia de update_badge em todos os estados
            expected_tokens = (
                "border-radius: 11px;",
                "padding: 4px 12px;",
                "font-weight: 600;",
                "font-size: 9pt;",
            )
            for token in expected_tokens:
                self.assertIn(token, win.header.lbl_status_pill.styleSheet())

            win._set_busy(True, "Sincronizando…", op_id="sync", syncing=True)
            for token in expected_tokens:
                self.assertIn(token, win.header.lbl_status_pill.styleSheet())
            win._set_busy(False)

            win._set_busy(True, "Enviando…", op_id="publish", publishing=True)
            for token in expected_tokens:
                self.assertIn(token, win.header.lbl_status_pill.styleSheet())
            win._set_busy(False)

            win._on_snapshot_failed(win._snapshot_seq, "erro de leitura")
            for token in expected_tokens:
                self.assertIn(token, win.header.lbl_status_pill.styleSheet())

            # FramingDialog.status_label limpa estilo de sucesso/erro ao editar controles ou iniciar novo render
            fdlg = FramingDialog(
                self.vdir / "story_terca.mp4",
                "story_terca.mp4",
                "a" * 64,
                {"width": 1280, "height": 720, "orientation": "horizontal"},
                QPixmap(160, 90),
                out_dir=self.wdir / "framed",
            )
            self.addCleanup(fdlg.close)
            fake_res = FramedCopyResult(
                original_sha256="a" * 64,
                copy_path=self.vdir / "story_terca.mp4",
                copy_sha256="b" * 64,
                mode="fit",
                offset=0.0,
                width=1080,
                height=1920,
                duration=10.0,
                has_audio=True,
            )
            fdlg._on_render_done(fake_res)
            self.assertIn(PALETTE["success"], fdlg.status_label.styleSheet())

            fdlg.rb_fill.setChecked(True)
            self.assertEqual(fdlg.status_label.styleSheet(), "")

            fdlg._on_render_failed("falha simulada")
            self.assertIn(PALETTE["danger"], fdlg.status_label.styleSheet())

            fdlg.offset_slider.setValue(25)
            self.assertEqual(fdlg.status_label.styleSheet(), "")

            fdlg._on_render_failed("falha simulada 2")
            self.assertIn(PALETTE["danger"], fdlg.status_label.styleSheet())
            with patch("stories_app.ui.framing_dialog._RenderWorker.start"):
                fdlg._start_render()
            self.assertEqual(fdlg.status_label.styleSheet(), "")

    def test_config_tab_normal_save_routes_to_shared_banner_and_hides_inline_feedback(
        self,
    ) -> None:
        with (
            patch.object(stories, "media_probe", return_value=_probe_vertical_ok()),
            patch.object(
                stories, "make_thumbnail", side_effect=lambda p, output_path=None: p
            ),
        ):
            win, _ = self._make_window()
            cfg = win.config_tab
            win.show_tab("config")
            self.app.processEvents()

            # Ensure feedback banner starts hidden
            win.banners.feedback_banner.btn_dismiss.click()
            self.assertFalse(win.banners.feedback_banner.isVisible())

            # Normal save (without changing schedule time) -> top feedback_banner, inline lbl_feedback hidden
            cfg.ed_user.setText("conta_atualizada")
            cfg._save()
            self._pump_until(lambda: not win._busy and not cfg._saving)
            self.assertTrue(win.banners.feedback_banner.isVisible())
            self.assertIn(
                "Configuração salva.", win.banners.feedback_banner.lbl_message.text()
            )
            self.assertFalse(cfg.lbl_feedback.isVisible())

            # Unsaved username + password save -> banner confirms and lbl_pwd shows saved status
            win.banners.feedback_banner.btn_dismiss.click()
            cfg.ed_user.setText("conta_pendente")
            cfg.ed_pwd.setText("senha-segura")
            self.assertTrue(cfg.btn_save.isEnabled())
            cfg._save()
            self._pump_until(lambda: not win._busy and not cfg._saving)
            self.assertTrue(win.banners.feedback_banner.isVisible())
            self.assertIn(
                "senha salvas", win.banners.feedback_banner.lbl_message.text().lower()
            )
            self.assertFalse(cfg.lbl_feedback.isVisible())
            self.assertNotEqual(
                cfg.lbl_pwd.text(), "Ainda não guardada no cofre do Windows."
            )
            self.assertIn("Guardada no cofre do Windows", cfg.lbl_pwd.text())
            self.assertFalse(cfg.btn_save.isEnabled())

    def test_config_saved_releases_busy_lock_and_runs_offline_diagnostics(self) -> None:
        with (
            patch.object(stories, "media_probe", return_value=_probe_vertical_ok()),
            patch.object(
                stories, "make_thumbnail", side_effect=lambda p, output_path=None: p
            ),
        ):
            win, _ = self._make_window()
            cfg = win.config_tab
            win.show_tab("config")
            self.app.processEvents()

            busy_on_saved: list[bool] = []
            events: list[str] = []

            def _on_saved() -> None:
                busy_on_saved.append(win._busy)
                events.append("saved")

            cfg.saved.connect(_on_saved)

            with patch.object(
                win.diag_tab, "run_offline", wraps=win.diag_tab.run_offline
            ) as run_offline_mock:
                # 1. Normal save
                cfg.ed_user.setText("conta_normal")
                cfg._save()
                self._pump_until(lambda: not win._busy and len(busy_on_saved) == 1)
                win.diag_tab.wait()
                self.assertEqual(busy_on_saved, [False])
                self.assertEqual(run_offline_mock.call_count, 1)

                # 2. Password-error save (no POST_TIME change)
                with patch.object(
                    cfg.service,
                    "save_password",
                    side_effect=RuntimeError("cofre indisponível"),
                ):
                    cfg.ed_pwd.setText("segredo-falho")
                    cfg._save()
                    self._pump_until(lambda: not win._busy and len(busy_on_saved) == 2)
                win.diag_tab.wait()
                self.assertEqual(busy_on_saved, [False, False])
                self.assertEqual(run_offline_mock.call_count, 2)
                self.assertTrue(cfg.lbl_pwd_error.isVisible())

                # 3. Task-time save (success)
                cfg.task_time_fn = lambda hhmm: (
                    True,
                    f"Horário atualizado para {hhmm}.",
                )
                cfg.ed_time.setText("18:15")
                cfg._save()
                self._pump_until(lambda: not win._busy and len(busy_on_saved) == 3)
                win.diag_tab.wait()
                self.assertEqual(busy_on_saved, [False, False, False])
                self.assertEqual(run_offline_mock.call_count, 3)

                # 4. Task-time save (returned failure) emits saved before modal warning
                events.clear()
                cfg.task_time_fn = lambda _hhmm: (False, "sem permissão")
                cfg.ed_time.setText("19:45")
                with patch.object(
                    QMessageBox,
                    "warning",
                    side_effect=lambda *_a: events.append("warning"),
                ):
                    cfg._save()
                    self._pump_until(lambda: not win._busy and len(events) == 2)
                win.diag_tab.wait()
                self.assertEqual(busy_on_saved[-1], False)
                self.assertEqual(run_offline_mock.call_count, 4)
                self.assertEqual(events, ["saved", "warning"])

                # 5. Task-time save (raised exception) emits saved before modal warning
                events.clear()
                cfg.task_time_fn = lambda _hhmm: (_ for _ in ()).throw(
                    RuntimeError("falha schtasks")
                )
                cfg.ed_time.setText("20:30")
                with patch.object(
                    QMessageBox,
                    "warning",
                    side_effect=lambda *_a: events.append("warning"),
                ):
                    cfg._save()
                    self._pump_until(lambda: not win._busy and len(events) == 2)
                win.diag_tab.wait()
                self.assertEqual(busy_on_saved[-1], False)
                self.assertEqual(run_offline_mock.call_count, 5)
                self.assertEqual(events, ["saved", "warning"])


if __name__ == "__main__":
    unittest.main()
