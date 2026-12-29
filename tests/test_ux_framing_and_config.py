"""Regression tests for unified framing UX, playback/preview recovery, ConfigTab, and close guards."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

import stories
from stories_app import health
from stories_app.engine import Clock
from stories_app.framing import FramedCopyResult
from stories_app.ui.app import MainWindow
from stories_app.ui.config_tab import ConfigTab
from stories_app.ui.framing_dialog import FramingDialog
from stories_app.ui.next_tab import NextTab
from tests._ui_helpers import make_test_backend, pump_until


def _probe_horiz() -> dict:
    return {
        "width": 1280,
        "height": 720,
        "display_width": 1280,
        "display_height": 720,
        "rotation": 0,
        "duration": 8.0,
        "video_codec": "h264",
        "audio_codec": "aac",
        "has_audio": True,
    }


def _probe_tall() -> dict:
    return {
        "width": 720,
        "height": 1920,
        "display_width": 720,
        "display_height": 1920,
        "rotation": 0,
        "duration": 8.0,
        "video_codec": "h264",
        "audio_codec": "aac",
        "has_audio": True,
    }


def _make_jpg(path: Path) -> Path:
    img = QImage(90, 160, QImage.Format.Format_RGB32)
    img.fill(0xFF335577)
    img.save(str(path), "JPG")
    return path


class UxFramingAndConfigTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.vdir = self.base / "cache"
        self.wdir = self.base / "work"
        self.tdir = self.base / "thumbs"
        self.vdir.mkdir(parents=True)
        self.wdir.mkdir(parents=True)
        self.tdir.mkdir(parents=True)
        self.db_path = self.base / "state.sqlite3"
        self.session_path = self.base / "session.json"
        self.session_path.write_text('{"ok": true}', encoding="utf-8")
        self.video = self.vdir / "clip.mp4"
        self.video.write_bytes(b"fake-mp4-bytes")
        conn = stories.database(self.db_path)
        stories.sync_files(conn, self.vdir)
        with conn:
            stories.ensure_cycle(conn)
        conn.close()
        self.clock = Clock(
            lambda: datetime(2026, 12, 5, 9, 0, tzinfo=ZoneInfo("America/Sao_Paulo"))
        )

    def tearDown(self) -> None:
        self.app.processEvents()
        self.tmp.cleanup()

    def _make_health_service(self) -> health.HealthService:
        vault: dict[tuple[str, str], str] = {
            ("InstagramStoriesPessoal", "conta_demo"): "segredo"
        }
        svc = health.HealthService(
            env_path=self.base / ".env",
            video_dir=self.vdir,
            state_dir=self.base / "state",
            session_path=self.session_path,
            db_path=self.db_path,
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

    def test_framing_dialog_hydration_labels_close_guard_and_missing_preview(
        self,
    ) -> None:
        initial = FramedCopyResult(
            copy_path=self.wdir / "framed" / "copy.mp4",
            copy_sha256="c" * 64,
            original_sha256="a" * 64,
            mode="fill",
            offset=0.35,
            width=1080,
            height=1920,
            duration=8.0,
            has_audio=True,
        )
        # 1) Initial fit mode immediately shows fit-mode explanation
        dlg_fit = FramingDialog(
            self.video,
            "clip.mp4",
            "a" * 64,
            _probe_horiz(),
            QPixmap(160, 90),
            out_dir=self.wdir / "framed",
        )
        self.addCleanup(dlg_fit.close)
        self.assertIn("Encaixar mantém o vídeo inteiro", dlg_fit.offset_label.text())

        # Fill mode shows horizontal axis and 'centralizado' at 0%
        dlg_fit.rb_fill.setChecked(True)
        self.assertIn("horizontal", dlg_fit.offset_label.text())
        self.assertIn("centralizado", dlg_fit.offset_label.text())
        dlg_fit.offset_slider.setValue(25)
        self.assertIn("+25%", dlg_fit.offset_label.text())

        # Tall video shows vertical axis
        dlg_tall = FramingDialog(
            self.video,
            "tall.mp4",
            "a" * 64,
            _probe_tall(),
            QPixmap(90, 240),
            out_dir=self.wdir / "framed",
        )
        self.addCleanup(dlg_tall.close)
        dlg_tall.rb_fill.setChecked(True)
        self.assertIn("vertical", dlg_tall.offset_label.text())

        # 2) Reopening with initial_copy hydrates mode and offset
        dlg_reopen = FramingDialog(
            self.video,
            "clip.mp4",
            "a" * 64,
            _probe_horiz(),
            QPixmap(160, 90),
            out_dir=self.wdir / "framed",
            initial_copy=initial,
        )
        self.addCleanup(dlg_reopen.close)
        self.assertTrue(dlg_reopen.rb_fill.isChecked())
        self.assertEqual(dlg_reopen.offset_slider.value(), 35)
        self.assertIn("+35%", dlg_reopen.offset_label.text())

        # 3) Unapplied render prompts before rejecting; keep leaves open, discard closes
        dlg_reopen._on_render_done(initial)
        prompt_calls: list[str] = []

        def _make_fake_box(choose_discard: bool):
            class _FakeBox(QMessageBox):
                def exec(self) -> int:
                    prompt_calls.append("exec")
                    self._chosen = (
                        self.buttons()[1] if choose_discard else self.defaultButton()
                    )
                    return 0

                def clickedButton(self):
                    return self._chosen

            return _FakeBox

        with patch("stories_app.ui.framing_dialog.QMessageBox", _make_fake_box(False)):
            dlg_reopen.reject()
            self.assertEqual(len(prompt_calls), 1)
            self.assertTrue(dlg_reopen._unapplied_render)
            self.assertFalse(dlg_reopen._closing_confirmed)
        with patch("stories_app.ui.framing_dialog.QMessageBox", _make_fake_box(True)):
            dlg_reopen.reject()
            self.assertEqual(len(prompt_calls), 2)
            self.assertTrue(dlg_reopen._closing_confirmed)

        # 4) Missing preview disables offset_slider even in fill mode and reload re-enables it
        reloaded = QPixmap(160, 90)
        dlg_err = FramingDialog(
            self.video,
            "clip.mp4",
            "a" * 64,
            _probe_horiz(),
            None,
            out_dir=self.wdir / "framed",
            preview_error="Falha no FFmpeg",
            reload_preview_fn=lambda: (reloaded, ""),
        )
        self.addCleanup(dlg_err.close)
        dlg_err.show()
        self.app.processEvents()
        self.assertTrue(dlg_err.btn_reload_preview.isVisible())
        dlg_err.rb_fill.setChecked(True)
        self.assertFalse(dlg_err.offset_slider.isEnabled())
        dlg_err.btn_reload_preview.click()
        pump_until(lambda: dlg_err.offset_slider.isEnabled())
        self.assertTrue(dlg_err.offset_slider.isEnabled())
        self.assertFalse(dlg_err.btn_reload_preview.isVisible())

    def test_playback_error_handling_and_revert_framed_copy_with_cleanup(self) -> None:
        # _default_open_video raises RuntimeError when openUrl returns False
        probe_backend = make_test_backend(
            db_path=self.db_path,
            video_dir=self.vdir,
            work_dir=self.wdir,
            thumb_dir=self.tdir,
            session_path=self.session_path,
            health_service=self._make_health_service(),
            clock=self.clock,
            uploader=None,
            startup_toggle_fn=None,
            is_demo=False,
            schedule_inspector=lambda: {
                "supported": True,
                "exists": True,
                "enabled": True,
                "last_result": 0,
            },
        )
        with (
            patch("stories_app.ui.backend.os.name", "posix"),
            patch(
                "stories_app.ui.backend.QDesktopServices.openUrl", return_value=False
            ),
            self.assertRaises(RuntimeError),
        ):
            probe_backend._default_open_video(self.video)

        # FramingDialog._open_copy warns on missing file and launcher error
        missing_copy = FramedCopyResult(
            copy_path=self.wdir / "framed" / "missing.mp4",
            copy_sha256="d" * 64,
            original_sha256="a" * 64,
            mode="fit",
            offset=0.0,
            width=1080,
            height=1920,
            duration=8.0,
            has_audio=True,
        )
        dlg = FramingDialog(
            self.video,
            "clip.mp4",
            "a" * 64,
            _probe_horiz(),
            QPixmap(160, 90),
            out_dir=self.wdir / "framed",
            open_video_fn=lambda _p: (_ for _ in ()).throw(RuntimeError("sem player")),
        )
        self.addCleanup(lambda: (setattr(dlg, "_unapplied_render", False), dlg.close()))
        dlg._on_render_done(missing_copy)
        with patch.object(QMessageBox, "warning") as warn_mock:
            dlg._open_copy()
            warn_mock.assert_called_once()
        missing_copy.copy_path.parent.mkdir(parents=True, exist_ok=True)
        missing_copy.copy_path.write_bytes(b"x")
        with patch.object(QMessageBox, "warning") as warn_mock:
            dlg._open_copy()
            warn_mock.assert_called_once()
            self.assertIn("sem player", dlg.status_label.text())

        # NextTab discard framed copy + cleanup + _open_local_video error handling
        thumb = _make_jpg(self.tdir / "t.jpg")
        backend = make_test_backend(
            db_path=self.db_path,
            video_dir=self.vdir,
            work_dir=self.wdir,
            thumb_dir=self.tdir,
            session_path=self.session_path,
            health_service=self._make_health_service(),
            clock=self.clock,
            uploader=None,
            startup_toggle_fn=None,
            is_demo=False,
            schedule_inspector=lambda: {
                "supported": True,
                "exists": True,
                "enabled": True,
                "last_result": 0,
            },
            open_video_fn=lambda _p: (_ for _ in ()).throw(
                RuntimeError("player falhou")
            ),
        )
        with (
            patch.object(stories, "media_probe", return_value=_probe_horiz()),
            patch.object(stories, "make_thumbnail", return_value=thumb),
            patch(
                "stories_app.ui.actions.cleanup_abandoned_copies", return_value=1
            ) as cleanup_mock,
        ):
            win = MainWindow(backend, tray_available=False)
            self.addCleanup(win.shutdown_workers)
            self.addCleanup(win.close)
            win.show()
            pump_until(lambda: bool(win.snapshot))

            # Launcher error shows inline action_error_banner
            with patch.object(QMessageBox, "warning") as warn_mock:
                win._open_local_video()
                warn_mock.assert_not_called()
            self.assertTrue(win.banners.action_error_banner.isVisible())
            self.assertIn(
                "player falhou", win.banners.action_error_banner.lbl_message.text()
            )

            # Apply framed copy -> btn_discard_framed visible -> cancel keeps copy, confirm reverts and runs cleanup
            win.active_framed_copy = missing_copy
            win.framed_thumb = QPixmap(thumb)
            win._update_next_tab(win.snapshot)
            self.assertTrue(win.next_tab.btn_discard_framed.isVisible())
            # Cancelar ("Manter cópia 9:16") preserva a cópia enquadrada
            with patch.object(QMessageBox, "exec", return_value=0):
                win.next_tab.btn_discard_framed.click()
            self.assertIs(win.active_framed_copy, missing_copy)
            self.assertTrue(win.next_tab.btn_discard_framed.isVisible())
            cleanup_mock.assert_not_called()

            # Confirmar ("Descartar e usar original") descarta e executa limpeza
            def _click_discard(box_self: QMessageBox) -> int:
                for btn in box_self.buttons():
                    if "Descartar" in btn.text():
                        btn.click()
                        break
                return 0

            with patch.object(QMessageBox, "exec", _click_discard):
                win.next_tab.btn_discard_framed.click()
            pump_until(lambda: not win._framing_busy and cleanup_mock.called)
            self.assertIsNone(win.active_framed_copy)
            self.assertFalse(win.next_tab.btn_discard_framed.isVisible())

            # Rejecting FramingDialog also triggers cleanup_abandoned_copies
            cleanup_mock.reset_mock()
            with patch.object(
                FramingDialog, "exec", return_value=int(QDialog.DialogCode.Rejected)
            ):
                win._open_framing_dialog()
            pump_until(lambda: not win._framing_busy and cleanup_mock.called)

    def test_thumbnail_failure_recovery_and_no_unframed_fallback_when_framed_active(
        self,
    ) -> None:
        # Corrupt pixmap returns structured error
        nt = NextTab()
        self.addCleanup(nt.close)
        nt.show()
        bad_jpg = self.tdir / "corrupt.jpg"
        bad_jpg.write_bytes(b"not-an-image")
        pm, _key, err = nt.load_cached_pixmap_with_error(bad_jpg)
        self.assertIsNone(pm)
        self.assertTrue(err)

        # NextTab with failed framed preview never falls back to original pixmap
        orig_pm = QPixmap(90, 160)
        framed = FramedCopyResult(
            copy_path=self.wdir / "framed" / "f.mp4",
            copy_sha256="e" * 64,
            original_sha256="a" * 64,
            mode="fit",
            offset=0.0,
            width=1080,
            height=1920,
            duration=8.0,
            has_audio=True,
        )
        snap = {
            "next_candidate": {
                "filename": "clip.mp4",
                "position": 1,
                "total_in_cycle": 1,
                "cycle_id": 1,
                "account": "conta_demo",
                "path": str(self.video),
                "sha256": "a" * 64,
                "file_exists": True,
                "media_check": {"ok": False, "summary": "Horizontal"},
            },
            "next_badge": {"label": "Ajuste", "tone": "warning"},
            "pause": {"active": False},
        }
        backend = make_test_backend(
            db_path=self.db_path,
            video_dir=self.vdir,
            work_dir=self.wdir,
            thumb_dir=self.tdir,
            session_path=self.session_path,
            health_service=self._make_health_service(),
            clock=self.clock,
            uploader=None,
            startup_toggle_fn=None,
            is_demo=False,
            schedule_inspector=lambda: {
                "supported": True,
                "exists": True,
                "enabled": True,
                "last_result": 0,
            },
        )
        nt.update_view(
            snap,
            backend=backend,
            current_thumb=orig_pm,
            active_framed_copy=framed,
            framed_thumb=None,
            framed_thumb_error="Erro ao extrair quadro",
            busy=False,
            framing_busy=False,
        )
        self.app.processEvents()
        self.assertFalse(nt.preview_error_box.isHidden())
        self.assertEqual(nt.btn_retry_preview.text(), "Regerar prévia 9:16")
        self.assertIn("prévia não verificada", nt.lbl_media_status.text())
        self.assertTrue(nt.lbl_thumb.pixmap().isNull())

        # Backend load_snapshot records sanitized thumb_error when make_thumbnail fails
        with (
            patch.object(stories, "media_probe", return_value=_probe_horiz()),
            patch.object(
                stories, "make_thumbnail", side_effect=RuntimeError("ffmpeg falhou")
            ),
        ):
            s, thumb, _notif = backend.load_snapshot()
        self.assertIsNone(thumb)
        self.assertIn("ffmpeg falhou", s.get("thumb_error") or "")

    def test_config_dirty_tab_badge_initial_load_error_and_mainwindow_close_guard(
        self,
    ) -> None:
        # Initial load failure keeps inputs locked, shows error banner + retry, and unlocks on retry
        backend = make_test_backend(
            db_path=self.db_path,
            video_dir=self.vdir,
            work_dir=self.wdir,
            thumb_dir=self.tdir,
            session_path=self.session_path,
            health_service=self._make_health_service(),
            clock=self.clock,
            uploader=None,
            startup_toggle_fn=None,
            is_demo=False,
            schedule_inspector=lambda: {
                "supported": True,
                "exists": True,
                "enabled": True,
                "last_result": 0,
            },
        )
        with patch.object(
            backend.health_service,
            "settings",
            side_effect=RuntimeError("disco bloqueado"),
        ):
            cfg = ConfigTab(backend.health_service)
            self.addCleanup(cfg.wait)
            self.addCleanup(cfg.close)
            cfg.show()
            cfg.wait()
            self.app.processEvents()
            self.assertFalse(cfg.ed_user.isEnabled())
            self.assertFalse(cfg.btn_save.isEnabled())
            self.assertTrue(cfg.progress_bar.isHidden())
            self.assertFalse(cfg.error_banner.isHidden())
            self.assertTrue(cfg.btn_retry_load.isVisible())
            self.assertIn("disco bloqueado", cfg.lbl_error.text())

        # Retry succeeds once settings() works again
        cfg.btn_retry_load.click()
        cfg.wait()
        self.app.processEvents()
        self.assertTrue(cfg.ed_user.isEnabled())
        self.assertTrue(cfg.error_banner.isHidden())

        thumb = _make_jpg(self.tdir / "ok.jpg")
        with (
            patch.object(stories, "media_probe", return_value=_probe_horiz()),
            patch.object(stories, "make_thumbnail", return_value=thumb),
        ):
            win = MainWindow(backend, tray_available=False)
            self.addCleanup(win.shutdown_workers)
            win.show()
            pump_until(
                lambda: bool(win.snapshot) and win.config_tab.ed_user.isEnabled()
            )

            cfg_idx = win.tabs.indexOf(win.config_tab)
            self.assertEqual(win.tabs.tabText(cfg_idx), "Configuração")

            # Editing marks tab with bullet indicator
            win.config_tab.ed_user.setText("conta_editada")
            self.app.processEvents()
            self.assertEqual(win.tabs.tabText(cfg_idx), "Configuração •")
            self.assertTrue(win.config_tab.has_unsaved_changes())

            # Close -> Cancelar keeps window open
            def _click_button(label: str):
                def _fake_exec(box: QMessageBox) -> int:
                    for btn in box.buttons():
                        if btn.text() == label:
                            btn.click()
                            break
                    return 0

                return _fake_exec

            with patch.object(QMessageBox, "exec", new=_click_button("Cancelar")):
                win.close()
                self.assertTrue(win.isVisible())

            # Close -> Salvar e sair saves settings and closes
            with patch.object(QMessageBox, "exec", new=_click_button("Salvar e sair")):
                win.close()
                self.assertFalse(win.isVisible())
            self.assertEqual(
                backend.health_service.settings()["IG_USERNAME"], "conta_editada"
            )

            # Reopen, edit again, Close -> Descartar e sair closes without saving
            win.show()
            win.config_tab.ed_user.setText("conta_descartada")
            self.app.processEvents()
            with patch.object(
                QMessageBox, "exec", new=_click_button("Descartar e sair")
            ):
                win.close()
                self.assertFalse(win.isVisible())
            self.assertEqual(
                backend.health_service.settings()["IG_USERNAME"], "conta_editada"
            )

    def test_config_tab_sticky_status_and_error_banner_outside_scroll_at_min_size(
        self,
    ) -> None:
        backend = make_test_backend(
            db_path=self.db_path,
            video_dir=self.vdir,
            work_dir=self.wdir,
            thumb_dir=self.tdir,
            session_path=self.session_path,
            health_service=self._make_health_service(),
            clock=self.clock,
            uploader=None,
            startup_toggle_fn=None,
            is_demo=False,
            schedule_inspector=lambda: {
                "supported": True,
                "exists": True,
                "enabled": True,
                "last_result": 0,
            },
        )
        with patch.object(
            backend.health_service,
            "settings",
            side_effect=RuntimeError("falha de leitura"),
        ):
            cfg = ConfigTab(backend.health_service)
            self.addCleanup(cfg.wait)
            self.addCleanup(cfg.close)
            cfg.resize(760, 560)
            cfg.show()
            cfg.wait()
            self.app.processEvents()

            from PySide6.QtCore import QPoint

            self.assertFalse(cfg.scroll_area.isAncestorOf(cfg.error_banner))
            self.assertFalse(cfg.scroll_area.isAncestorOf(cfg.progress_bar))
            self.assertFalse(cfg.scroll_area.isAncestorOf(cfg.lbl_feedback))
            self.assertFalse(cfg.scroll_area.isAncestorOf(cfg.btn_save))
            self.assertTrue(cfg.error_banner.isVisible())
            banner_top = cfg.error_banner.mapTo(cfg, QPoint(0, 0)).y()
            self.assertGreaterEqual(banner_top, cfg.scroll_area.geometry().bottom())

    def test_tray_quit_respects_dirty_config_guard(self) -> None:
        backend = make_test_backend(
            db_path=self.db_path,
            video_dir=self.vdir,
            work_dir=self.wdir,
            thumb_dir=self.tdir,
            session_path=self.session_path,
            health_service=self._make_health_service(),
            clock=self.clock,
            uploader=None,
            startup_toggle_fn=None,
            is_demo=False,
            schedule_inspector=lambda: {
                "supported": True,
                "exists": True,
                "enabled": True,
                "last_result": 0,
            },
        )
        thumb = _make_jpg(self.tdir / "tray_ok.jpg")

        def _click_button(label: str):
            def _fake_exec(box: QMessageBox) -> int:
                for btn in box.buttons():
                    if btn.text() == label:
                        btn.click()
                        break
                return 0

            return _fake_exec

        with (
            patch.object(stories, "media_probe", return_value=_probe_horiz()),
            patch.object(stories, "make_thumbnail", return_value=thumb),
        ):
            win = MainWindow(backend, tray_available=True)
            self.addCleanup(win.shutdown_workers)
            self.addCleanup(win.close)
            win.show()
            pump_until(
                lambda: bool(win.snapshot) and win.config_tab.ed_user.isEnabled()
            )

            win.config_tab.ed_user.setText("editado_tray")
            self.app.processEvents()
            self.assertTrue(win.config_tab.has_unsaved_changes())

            # Hide to tray, then request_quit -> Cancelar restores config tab, keeps app alive & resets allow_quit
            win.hide()
            self.app.processEvents()
            with (
                patch.object(QMessageBox, "exec", new=_click_button("Cancelar")),
                patch.object(self.app, "quit") as quit_mock,
            ):
                closed = win.request_quit(self.app)
            self.assertFalse(closed)
            self.assertFalse(win.allow_quit)
            self.assertTrue(win.isVisible())
            self.assertIs(win.tabs.currentWidget(), win.config_tab)
            self.assertTrue(win.poll_timer.isActive())
            quit_mock.assert_not_called()

            # Invalid input + Salvar e sair -> stays open on config tab, does not quit
            win.config_tab.ed_time.setText("99:99")
            self.app.processEvents()
            with (
                patch.object(QMessageBox, "exec", new=_click_button("Salvar e sair")),
                patch.object(self.app, "quit") as quit_mock,
            ):
                closed = win.request_quit(self.app)
            self.assertFalse(closed)
            self.assertFalse(win.allow_quit)
            self.assertTrue(win.isVisible())
            quit_mock.assert_not_called()

            # Fix input + Salvar e sair -> saves and quits
            win.config_tab.ed_time.setText("09:00")
            self.app.processEvents()
            with (
                patch.object(QMessageBox, "exec", new=_click_button("Salvar e sair")),
                patch.object(self.app, "quit") as quit_mock,
            ):
                closed = win.request_quit(self.app)
            self.assertTrue(closed)
            quit_mock.assert_called_once()
            self.assertEqual(
                backend.health_service.settings()["IG_USERNAME"], "editado_tray"
            )

            # Reopen, dirty again, Descartar e sair -> quits without saving
            win.allow_quit = False
            win.show()
            win.config_tab.ed_user.setText("descartar_tray")
            self.app.processEvents()
            with (
                patch.object(
                    QMessageBox, "exec", new=_click_button("Descartar e sair")
                ),
                patch.object(self.app, "quit") as quit_mock,
            ):
                closed = win.request_quit(self.app)
            self.assertTrue(closed)
            quit_mock.assert_called_once()
            self.assertEqual(
                backend.health_service.settings()["IG_USERNAME"], "editado_tray"
            )


if __name__ == "__main__":
    unittest.main()
