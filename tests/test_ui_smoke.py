import os
import sqlite3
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
from PySide6.QtCore import QDate
from PySide6.QtGui import QAction, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QLabel,
    QMessageBox,
    QSystemTrayIcon,
)

import stories
from stories_app import health, tools
from stories_app.engine import Clock, set_pause_until
from stories_app.ui.app import AppBackend, MainWindow
from stories_app.ui.config_tab import ConfigTab
from stories_app.ui.diagnostics_tab import DiagnosticsTab
from stories_app.ui.dialogs import (
    ConfirmPublishDialog,
    PauseDialog,
    ResolveAttemptDialog,
)
from stories_app.ui.framing_dialog import FramingDialog
from stories_app.ui.single_instance import SingleInstanceGuard
from stories_app.ui.theme import APP_QSS, PALETTE
from stories_app.ui.widgets import EmptyStateCard

TZ = ZoneInfo("America/Sao_Paulo")


def _gen_mp4(dest: Path, w: int = 1080, h: int = 1920, color: str = "#3a2d4c") -> None:
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "lavfi",
        "-i",
        f"color=c={color}:s={w}x{h}:d=2:r=30",
        "-f",
        "lavfi",
        "-i",
        "anullsrc=r=44100:cl=stereo",
        "-t",
        "2",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        str(dest),
    ]
    res = subprocess.run(cmd, check=False, capture_output=True, text=True, timeout=30)
    if res.returncode != 0:
        dest.write_bytes(b"fake-mp4")


class UiSmokeTests(unittest.TestCase):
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
        _gen_mp4(self.vdir / "fim_de_tarde.mp4", 1080, 1920, "#3a2d4c")
        _gen_mp4(self.vdir / "praia_horiz.mp4", 640, 360, "#26354a")

        conn = stories.database(self.db_path)
        stories.sync_files(conn, self.vdir)
        with conn:
            cid = stories.ensure_cycle(conn)
            vid = conn.execute("SELECT id FROM videos ORDER BY id LIMIT 1").fetchone()[
                "id"
            ]
            for i in range(6):
                conn.execute(
                    """INSERT INTO attempts(local_day, cycle_id, video_id, status, started_at, story_pk, origin)
                       VALUES(?,?,?,?,?,?,?)""",
                    (
                        f"2026-11-0{i + 1}",
                        cid,
                        vid,
                        "posted",
                        "2026-11-01T12:00:00+00:00",
                        f"pk-{i}",
                        "scheduled",
                    ),
                )
        conn.close()

        self.fixed_now = datetime(2026, 12, 2, 10, 0, tzinfo=TZ)
        self.backend = AppBackend(
            db_path=self.db_path,
            video_dir=self.vdir,
            work_dir=self.wdir,
            thumb_dir=self.tdir,
            lock_path=self.base / "process.lock",
            session_path=self.session_path,
            clock=Clock(lambda: self.fixed_now),
            drive_sync_fn=lambda: None,
            uploader=lambda s, t, m: type("S", (), {"pk": "smoke-pk-1"})(),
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

    def test_mainwindow_tabs_pagination_and_no_tray_fallback(self) -> None:
        win = MainWindow(self.backend, tray_available=False)
        self.addCleanup(win.shutdown_workers)
        win.show()
        self._pump_until(lambda: bool(win.snapshot))

        self.assertEqual(
            [win.tabs.tabText(i).split(" ")[0] for i in range(win.tabs.count())],
            ["Próximo", "Fila", "Histórico", "Configuração", "Diagnóstico"],
        )
        self.assertEqual(win.tabs.tabText(0), "Próximo")
        self.assertEqual(win.tabs.tabText(1), "Fila")
        self.assertEqual(win.tabs.tabText(2), "Histórico")

        # Histórico com mais de 5 itens
        self.assertEqual(win.snapshot["history"]["total"], 6)
        self.assertTrue(
            win.banners.banner.isVisible()
        )  # alerta de bandeja indisponível

        # Testa dois tamanhos de janela (responsividade/DPI)
        win.resize(760, 560)
        self.app.processEvents()
        self.assertGreaterEqual(win.width(), 760)
        win.resize(1120, 800)
        self.app.processEvents()
        self.assertGreaterEqual(win.width(), 1120)
        win.close()

    def test_dialogs_and_single_instance_guard(self) -> None:
        # SingleInstanceGuard evita duplicar instância para o mesmo perfil
        g1 = SingleInstanceGuard("smoke-profile-unique-test")
        self.addCleanup(g1.close)
        self.assertTrue(g1.try_acquire())
        g2 = SingleInstanceGuard("smoke-profile-unique-test")
        self.assertFalse(g2.try_acquire())

        # PauseDialog calcula próxima data corretamente
        pdlg = PauseDialog(self.fixed_now, "09:00")
        self.assertIn("09:00", pdlg.preview_lbl.text())

        # ConfirmPublishDialog exige checkbox durante pausa
        conn = stories.database(self.db_path)
        pstate = set_pause_until(
            conn, "2026-12-05", clock=Clock(lambda: self.fixed_now)
        )
        conn.close()
        cand = {
            "filename": "fim_de_tarde.mp4",
            "account": "demo_user",
            "position": 1,
            "total_in_cycle": 2,
            "cycle_id": 1,
            "sha256": "a" * 64,
        }
        cdlg = ConfirmPublishDialog(cand, QPixmap(90, 160), pause_state=pstate)
        self.assertIsNotNone(cdlg.pause_checkbox)
        self.assertFalse(cdlg.btn_confirm.isEnabled())
        cdlg.pause_checkbox.setChecked(True)
        self.assertTrue(cdlg.btn_confirm.isEnabled())

        # ResolveAttemptDialog fechar sem resolver mantém chosen_resolution=None
        rdlg = ResolveAttemptDialog(
            {
                "id": 9,
                "filename": "x.mp4",
                "local_day": "2026-12-01",
                "origin_label": "Agendada",
            }
        )
        rdlg.reject()
        self.assertIsNone(rdlg.chosen_resolution)

        # FramingDialog alterna Encaixar / Preencher e slider
        fdlg = FramingDialog(
            self.vdir / "praia_horiz.mp4",
            "praia_horiz.mp4",
            stories.sha256_file(self.vdir / "praia_horiz.mp4"),
            {"width": 640, "height": 360, "orientation": "horizontal"},
            QPixmap(160, 90),
            out_dir=self.wdir / "framed",
        )
        self.assertFalse(fdlg.offset_slider.isEnabled())
        fdlg.rb_fill.setChecked(True)
        self.assertTrue(fdlg.offset_slider.isEnabled())

    def test_v2_ui_framing_confirmation_reconfirmation_and_tray_menu(self) -> None:
        # Banco isolado com apenas um vídeo horizontal
        vdir = self.base / "horiz_only"
        vdir.mkdir()
        horiz_path = vdir / "praia_horiz.mp4"
        _gen_mp4(horiz_path, 640, 360, "#26354a")
        orig_sha = stories.sha256_file(horiz_path)
        orig_mtime = horiz_path.stat().st_mtime_ns
        db_path = self.base / "ui_v2.sqlite3"
        conn = stories.database(db_path)
        stories.sync_files(conn, vdir)
        with conn:
            stories.ensure_cycle(conn)
        conn.close()

        uploads: list[str] = []
        backend = AppBackend(
            db_path=db_path,
            video_dir=vdir,
            work_dir=self.base / "work_v2",
            thumb_dir=self.base / "thumbs_v2",
            lock_path=self.base / "v2.lock",
            session_path=self.session_path,
            clock=Clock(lambda: self.fixed_now),
            drive_sync_fn=lambda: None,
            uploader=lambda s, t, m: (
                uploads.append(str(s)) or type("S", (), {"pk": "v2-ui-pk"})()
            ),
            schedule_inspector=lambda: {
                "supported": True,
                "exists": False,
                "enabled": False,
                "task_name": "T",
            },
            startup_toggle_fn=lambda enabled: enabled,
            is_demo=True,
        )

        win = MainWindow(backend, tray_available=False)
        self.addCleanup(win.shutdown_workers)
        act_status = QAction("Pausado até …", win)
        act_status.setVisible(False)
        act_pause = QAction("Pausar até…", win)
        tray = QSystemTrayIcon(win)
        win.attach_tray(tray, pause_status_action=act_status, pause_action=act_pause)

        win.show()
        self._pump_until(lambda: bool(win.snapshot))

        # Menu da bandeja e botão refletem estado não pausado e depois pausado
        self.assertFalse(act_status.isVisible())
        self.assertEqual(act_pause.text(), "Pausar até…")
        backend.pause_until("2026-12-06")
        win.refresh_snapshot()
        self._pump_until(lambda: bool((win.snapshot.get("pause") or {}).get("active")))
        self.assertTrue(act_status.isVisible())
        self.assertEqual(act_status.text(), "Pausado até 06/12")
        self.assertEqual(act_pause.text(), "Retomar agendamento")
        backend.resume()
        win.refresh_snapshot()
        self._pump_until(
            lambda: not bool((win.snapshot.get("pause") or {}).get("active"))
        )
        self.assertEqual(act_pause.text(), "Pausar até…")

        # Vídeo horizontal exige enquadramento antes de liberar publicação
        self.assertFalse(win.next_tab.btn_publish.isEnabled())

        # Renderiza Encaixar no FramingDialog -> mudar para Preencher invalida cópia anterior -> mudar offset invalida de novo
        cand = win.snapshot["next_candidate"]
        fdlg = FramingDialog(
            Path(cand["path"]),
            cand["filename"],
            cand["sha256"],
            cand["media_check"],
            win.current_thumb,
            out_dir=backend.work_dir / "framed",
        )
        self.addCleanup(fdlg._stop_worker)
        fdlg.preview.resize(260, 384)
        fdlg.preview.repaint()
        fdlg._start_render()
        self._pump_until(lambda: fdlg.result_copy is not None, timeout_ms=15000)
        self.assertTrue(fdlg.btn_apply.isEnabled())
        self.assertEqual(uploads, [])

        # Mudar enquadramento depois de renderizar invalida a prévia e exige novo render
        fdlg.rb_fill.setChecked(True)
        self.assertIsNone(fdlg.result_copy)
        self.assertFalse(fdlg.btn_apply.isEnabled())
        fdlg.preview.repaint()
        fdlg._start_render()
        self._pump_until(lambda: fdlg.result_copy is not None, timeout_ms=15000)
        fdlg.offset_slider.setValue(30)
        self.assertIsNone(fdlg.result_copy)
        self.assertFalse(fdlg.btn_apply.isEnabled())
        fdlg._start_render()
        self._pump_until(lambda: fdlg.result_copy is not None, timeout_ms=15000)

        with (
            patch.object(
                FramingDialog, "exec", return_value=int(QDialog.DialogCode.Accepted)
            ),
            patch(
                "stories_app.ui.app.FramingDialog", return_value=fdlg
            ) as mock_fdlg_cls,
        ):
            mock_fdlg_cls.DialogCode = QDialog.DialogCode
            win._open_framing_dialog()

        self.assertIsNotNone(win.active_framed_copy)
        self._pump_until(
            lambda: not win._framing_busy and win.framed_thumb is not None,
            timeout_ms=10000,
        )
        self.assertFalse(win.framed_thumb.isNull())
        self.assertTrue(win.next_tab.btn_publish.isEnabled())
        self.assertEqual(uploads, [])  # Aplicar prévia nunca publica

        # Cancelar confirmação não envia nada
        with patch.object(
            ConfirmPublishDialog, "exec", return_value=int(QDialog.DialogCode.Rejected)
        ):
            win._open_publish_confirmation()
        self.assertEqual(uploads, [])

        # Diálogo de confirmação exibe modo, hash da cópia e conta de destino
        cdlg = ConfirmPublishDialog(
            cand,
            win.framed_thumb,
            framed_copy=win.active_framed_copy,
            pause_state=win.snapshot["pause"],
        )
        texts = " ".join(lbl.text() for lbl in cdlg.findChildren(QLabel))
        self.assertIn("Preencher", texts)
        self.assertIn(win.active_framed_copy.copy_sha256[:12], texts)
        self.assertIn(f"@{cand['account']}", texts)

        # Se o enquadramento mudar enquanto a confirmação estava aberta, bloqueia e exige nova confirmação
        def mutate_framing_on_confirm(self_dlg):
            win.active_framed_copy = None
            return int(QDialog.DialogCode.Accepted)

        with (
            patch.object(ConfirmPublishDialog, "exec", mutate_framing_on_confirm),
            patch("stories_app.ui.app.QMessageBox.warning") as warn_mock,
        ):
            win._open_publish_confirmation()
        self.assertEqual(uploads, [])
        self.assertTrue(warn_mock.called)

        # Reaplica cópia e confirma de fato -> publica 1 vez e original continua intacto
        win.active_framed_copy = fdlg.result_copy
        win.framed_thumb = QPixmap(backend.load_framed_thumb(fdlg.result_copy) or "")
        with (
            patch.object(
                ConfirmPublishDialog,
                "exec",
                return_value=int(QDialog.DialogCode.Accepted),
            ),
            patch("stories_app.ui.app.QMessageBox.information"),
            patch("stories_app.ui.app.QMessageBox.warning"),
        ):
            win._open_publish_confirmation()
            self._pump_until(lambda: len(uploads) == 1, timeout_ms=10000)
            self._pump_until(lambda: not win._busy, timeout_ms=5000)

        self.assertEqual(stories.sha256_file(horiz_path), orig_sha)
        self.assertEqual(horiz_path.stat().st_mtime_ns, orig_mtime)

        # Nova instância (reinício) não reutiliza cópia enquadrada automaticamente
        win2 = MainWindow(backend, tray_available=False)
        self.addCleanup(win2.shutdown_workers)
        self.assertIsNone(win2.active_framed_copy)
        win.close()

    def test_snapshot_failure_recovery_and_retry_banner(self) -> None:
        fail_flag = {"fail": True}
        orig_load = self.backend.load_snapshot

        def flaky_load(**kwargs):
            if fail_flag["fail"]:
                raise sqlite3.OperationalError("database is locked")
            return orig_load(**kwargs)

        with patch.object(self.backend, "load_snapshot", side_effect=flaky_load):
            win = MainWindow(self.backend, tray_available=True)
            self.addCleanup(win.shutdown_workers)
            win.show()
            self._pump_until(
                lambda: (
                    win.banners.banner.isVisible()
                    and win.banners.btn_banner_action.isVisible()
                )
            )

            self.assertEqual(win.header.lbl_status_pill.text(), "Erro ao atualizar")
            self.assertIn(PALETTE["attention"], win.header.lbl_status_pill.styleSheet())
            self.assertEqual(win.banners.btn_banner_action.text(), "Tentar novamente")
            self.assertIn("database is locked", win.banners.lbl_banner.text())

            # Ao recuperar o banco e clicar em Tentar novamente, o painel volta ao estado normal
            fail_flag["fail"] = False
            win.banners.btn_banner_action.click()
            self._pump_until(
                lambda: (
                    bool(win.snapshot)
                    and win.header.lbl_status_pill.text() != "Erro ao atualizar"
                )
            )
            self.assertFalse(win.banners.banner.isVisible())
            win.close()

    def test_busy_state_reset_after_failed_post_publish_refresh_and_sync_confirmation(
        self,
    ) -> None:
        # Banco com um vídeo vertical pronto para envio
        vdir = self.base / "vert_only"
        vdir.mkdir()
        _gen_mp4(vdir / "vert.mp4", 1080, 1920, "#2a3d4c")
        db_path = self.base / "busy_reset.sqlite3"
        conn = stories.database(db_path)
        stories.sync_files(conn, vdir)
        with conn:
            stories.ensure_cycle(conn)
        conn.close()

        sync_gate = threading.Event()
        sync_entered = threading.Event()

        def gated_sync() -> None:
            sync_entered.set()
            sync_gate.wait(timeout=5)

        backend = AppBackend(
            db_path=db_path,
            video_dir=vdir,
            work_dir=self.base / "work_busy",
            thumb_dir=self.base / "thumbs_busy",
            lock_path=self.base / "busy.lock",
            session_path=self.session_path,
            clock=Clock(lambda: self.fixed_now),
            drive_sync_fn=gated_sync,
            uploader=lambda s, t, m: type("S", (), {"pk": "pk-busy-1"})(),
            schedule_inspector=lambda: {
                "supported": True,
                "exists": False,
                "enabled": False,
                "task_name": "T",
            },
            startup_toggle_fn=lambda enabled: enabled,
            is_demo=True,
        )

        win = MainWindow(backend, tray_available=True)
        self.addCleanup(win.shutdown_workers)
        win.show()
        self._pump_until(lambda: bool(win.snapshot))

        # 1) Sincronização mostra barra de progresso indeterminada e confirmação ao concluir
        win.trigger_sync()
        self.assertTrue(sync_entered.wait(timeout=3))
        self.app.processEvents()
        self.assertTrue(win.banners.progress_bar.isVisible())
        self.assertEqual(win.banners.progress_bar.progress.maximum(), 0)
        sync_gate.set()
        self._pump_until(
            lambda: not win._busy and win.banners.feedback_banner.isVisible()
        )
        self._pump_until(lambda: not win._worker_pool.workers)
        self.assertFalse(win.banners.progress_bar.isVisible())
        self.assertIn("Fila atualizada", win.banners.feedback_banner.lbl_message.text())

        # 2) Publicação seguida de falha no refresh pós-envio não deixa pílula presa em "Em envio"
        orig_load = backend.load_snapshot
        fail_next = {"fail": False}

        def maybe_fail_load(**kwargs):
            if fail_next["fail"]:
                raise sqlite3.OperationalError("post-publish lock")
            return orig_load(**kwargs)

        with (
            patch.object(backend, "load_snapshot", side_effect=maybe_fail_load),
            patch.object(
                ConfirmPublishDialog,
                "exec",
                return_value=int(QDialog.DialogCode.Accepted),
            ),
            patch.object(QMessageBox, "information"),
        ):
            fail_next["fail"] = True
            win._open_publish_confirmation()
            self._pump_until(
                lambda: (
                    not win._busy
                    and win.banners.banner.isVisible()
                    and not win._worker_pool.workers
                )
            )
            self.assertNotEqual(win.header.lbl_status_pill.text(), "Em envio")
            self.assertEqual(win.header.lbl_status_pill.text(), "Erro ao atualizar")
            self.assertEqual(win.banners.btn_banner_action.text(), "Tentar novamente")
        win.close()

    def test_async_config_save_and_password_update_confirmation(self) -> None:
        vault: dict[tuple[str, str], str] = {}
        svc = health.HealthService(
            env_path=self.base / "cfg.env",
            video_dir=self.vdir,
            state_dir=self.base / "cfg_state",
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

        entered = threading.Event()
        gate = threading.Event()
        seen_times: list[str] = []

        def slow_task_time(hhmm: str) -> tuple[bool, str]:
            seen_times.append(hhmm)
            entered.set()
            gate.wait(timeout=5)
            return True, f"Tarefa agendada passou a rodar às {hhmm}."

        cfg = ConfigTab(svc, task_time_fn=slow_task_time)
        self.addCleanup(cfg.wait)
        cfg.show()
        self._pump_until(lambda: cfg.ed_user.text() == "conta_demo")
        cfg.ed_time.setText("11:30")

        with patch.object(QMessageBox, "information") as info_mock:
            cfg._save()
            # _save retorna imediatamente sem travar a thread principal enquanto task_time_fn roda
            self.assertTrue(entered.wait(timeout=3))
            self.app.processEvents()
            self.assertTrue(cfg.progress_bar.isVisible())
            self.assertFalse(cfg.btn_save.isEnabled())
            gate.set()
            self._pump_until(
                lambda: (
                    not cfg.progress_bar.isVisible() and cfg.lbl_feedback.isVisible()
                )
            )

        info_mock.assert_not_called()
        self.assertEqual(seen_times, ["11:30"])
        self.assertFalse(cfg.btn_save.isEnabled())
        self.assertIn("11:30", cfg.lbl_feedback.text())

        # Guardar senha pela primeira vez e depois atualizar usam o botão unificado Salvar configuração
        self.assertFalse(hasattr(cfg, "btn_pwd"))
        cfg.ed_pwd.setText("senha-inicial")
        self.assertTrue(cfg.btn_save.isEnabled())
        cfg._save()
        self._pump_until(lambda: not cfg._saving and cfg.lbl_feedback.isVisible())
        self.assertEqual(cfg.ed_pwd.text(), "")
        self.assertTrue(cfg.lbl_feedback.isVisible())
        self.assertIn("senha", cfg.lbl_feedback.text().lower())
        self.assertIn("Guardada no cofre do Windows", cfg.lbl_pwd.text())

        cfg.ed_pwd.setText("senha-nova")
        self.assertTrue(cfg.btn_save.isEnabled())
        cfg._save()
        self._pump_until(
            lambda: (
                not cfg._saving
                and cfg.ed_pwd.text() == ""
                and cfg.lbl_feedback.isVisible()
            )
        )
        self.assertEqual(cfg.ed_pwd.text(), "")
        self.assertTrue(cfg.lbl_feedback.isVisible())
        self.assertIn("senha", cfg.lbl_feedback.text().lower())
        self.assertEqual(vault[("InstagramStoriesPessoal", "conta_demo")], "senha-nova")
        cfg.close()

    def test_diagnostics_progress_bar_and_cooperative_cancellation(self) -> None:
        svc = health.HealthService(
            env_path=self.base / "diag.env",
            video_dir=self.vdir,
            state_dir=self.base / "diag_state",
            session_path=self.session_path,
            db_path=self.db_path,
            which=lambda t: f"/bin/{t}",
            schedule_inspector=lambda: {
                "supported": True,
                "exists": True,
                "enabled": True,
                "last_result": 0,
            },
        )
        diag = DiagnosticsTab(svc)
        self.addCleanup(diag.wait)
        diag.show()

        started = threading.Event()
        seen_cancel: list[bool] = []

        def slow_install(
            tool: str, *, cancel_event: threading.Event | None = None
        ) -> tuple[bool, str]:
            started.set()
            assert cancel_event is not None
            while not cancel_event.is_set():
                cancel_event.wait(0.05)
            seen_cancel.append(True)
            return False, "Instalação cancelada pelo usuário."

        with (
            patch.object(
                QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes
            ),
            patch.object(svc, "install_tool", side_effect=slow_install),
            patch.object(diag, "show_help") as help_mock,
        ):
            diag.install("rclone")
            self.assertTrue(started.wait(timeout=3))
            self.app.processEvents()
            self.assertTrue(diag.progress_bar.isVisible())
            self.assertTrue(diag.progress_bar.btn_cancel.isVisible())
            self.assertFalse(diag.btn_run.isEnabled())

            diag.progress_bar.btn_cancel.click()
            self._pump_until(
                lambda: not diag.progress_bar.isVisible() and diag.btn_run.isEnabled()
            )

        self.assertEqual(seen_cancel, [True])
        self.assertIn("cancelada", diag.summary.text().lower())
        self.assertFalse(help_mock.called)
        diag.close()

        # Verifica encerramento cooperativo real de processo filho via subprocess.Popen em tools.install e connect_drive
        cancel_ev = threading.Event()
        spawned: list[subprocess.Popen] = []

        def fake_popen(_cmd, **kwargs):
            p = subprocess.Popen(
                [sys.executable, "-c", "import time; time.sleep(30)"], **kwargs
            )
            spawned.append(p)
            return p

        timer = threading.Timer(0.25, cancel_ev.set)
        timer.start()
        try:
            ok, msg = tools.install(
                "rclone",
                popen=fake_popen,
                which=lambda t: "/bin/winget" if t == "winget" else None,
                cancel_event=cancel_ev,
            )
        finally:
            timer.cancel()
        self.assertFalse(ok)
        self.assertIn("cancelada", msg.lower())
        self.assertEqual(len(spawned), 1)
        self.assertIsNotNone(spawned[0].poll())

        cancel_ev2 = threading.Event()
        spawned2: list[subprocess.Popen] = []

        def fake_popen_drive(_cmd, **kwargs):
            p = subprocess.Popen(
                [sys.executable, "-c", "import time; time.sleep(30)"], **kwargs
            )
            spawned2.append(p)
            return p

        timer2 = threading.Timer(0.25, cancel_ev2.set)
        timer2.start()
        try:
            ok2, msg2 = tools.connect_drive(
                "gdrive:Pasta", popen=fake_popen_drive, cancel_event=cancel_ev2
            )
        finally:
            timer2.cancel()
        self.assertFalse(ok2)
        self.assertIn("cancelada", msg2.lower())
        self.assertEqual(len(spawned2), 1)
        self.assertIsNotNone(spawned2[0].poll())

    def test_startup_checkbox_reverts_on_error(self) -> None:
        calls: list[bool] = []

        def failing_toggle(enabled: bool) -> bool:
            calls.append(enabled)
            raise PermissionError("acesso negado ao registro")

        self.backend.startup_toggle_fn = failing_toggle
        with patch("stories_app.engine.get_start_with_windows", return_value=False):
            win = MainWindow(self.backend, tray_available=True)
            self.addCleanup(win.shutdown_workers)
            win.show()
            self._pump_until(lambda: bool(win.snapshot))

            self.assertFalse(win.footer.chk_startup.isChecked())
            warnings: list[str] = []
            with patch.object(
                QMessageBox,
                "warning",
                side_effect=lambda *args: warnings.append(str(args[2])),
            ):
                win.footer.chk_startup.setChecked(True)
                self.app.processEvents()

            self.assertEqual(calls, [True])
            self.assertFalse(win.footer.chk_startup.isChecked())
            self.assertEqual(warnings, [])
            self.assertTrue(win.banners.action_error_banner.isVisible())
            self.assertIn(
                "acesso negado",
                win.banners.action_error_banner.lbl_message.text(),
            )
            win.close()

    def test_async_pause_resume_and_resolve_sqlite_errors(self) -> None:
        win = MainWindow(self.backend, tray_available=True)
        self.addCleanup(win.shutdown_workers)
        win.show()
        self._pump_until(lambda: bool(win.snapshot))

        warnings: list[str] = []
        with (
            patch.object(
                QMessageBox,
                "warning",
                side_effect=lambda *args: warnings.append(str(args[2])),
            ),
            patch.object(
                self.backend,
                "pause_until",
                side_effect=sqlite3.OperationalError("db locked pause"),
            ),
            patch.object(
                PauseDialog, "exec", return_value=int(QDialog.DialogCode.Accepted)
            ),
        ):
            win.trigger_pause_or_resume()
            self._pump_until(
                lambda: not win._busy and win.banners.action_error_banner.isVisible()
            )
        self.assertEqual(warnings, [])
        self.assertIn(
            "db locked pause", win.banners.action_error_banner.lbl_message.text()
        )
        self.assertFalse(win.banners.progress_bar.isVisible())

        # Simula estado pausado e falha em resume()
        win.banners.clear_action_error()
        win.snapshot["pause"] = {"active": True, "pause_until_display": "06/12/2026"}
        with (
            patch.object(
                QMessageBox,
                "warning",
                side_effect=lambda *args: warnings.append(str(args[2])),
            ),
            patch.object(
                self.backend,
                "resume",
                side_effect=sqlite3.OperationalError("db locked resume"),
            ),
        ):
            win.trigger_pause_or_resume()
            self._pump_until(
                lambda: not win._busy and win.banners.action_error_banner.isVisible()
            )
        self.assertEqual(warnings, [])
        self.assertIn(
            "db locked resume", win.banners.action_error_banner.lbl_message.text()
        )

        # Falha em resolve()
        win.banners.clear_action_error()
        with (
            patch.object(
                QMessageBox,
                "warning",
                side_effect=lambda *args: warnings.append(str(args[2])),
            ),
            patch.object(
                self.backend,
                "resolve",
                side_effect=sqlite3.OperationalError("db locked resolve"),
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
            win._open_resolve_dialog(
                {
                    "id": 42,
                    "filename": "x.mp4",
                    "local_day": "2026-12-01",
                    "origin_label": "Manual",
                }
            )
            self._pump_until(
                lambda: not win._busy and win.banners.action_error_banner.isVisible()
            )
        self.assertEqual(warnings, [])
        self.assertTrue(win.banners.action_error_banner.isVisible())
        self.assertIsNotNone(win.banners.action_error_banner.details_disclosure)
        detail_texts = " ".join(
            lbl.text()
            for lbl in win.banners.action_error_banner.details_disclosure.findChildren(
                QLabel
            )
        )
        self.assertIn("db locked resolve", detail_texts)
        self.assertFalse(win._busy)
        win.close()

    def test_empty_disabled_session_warning_and_history_validation_states(self) -> None:
        empty_vdir = self.base / "empty_cache"
        empty_vdir.mkdir()
        empty_db = self.base / "empty.sqlite3"
        conn = stories.database(empty_db)
        conn.close()
        missing_session = self.base / "missing_session.json"
        opened_paths: list[Path] = []

        backend = AppBackend(
            db_path=empty_db,
            video_dir=empty_vdir,
            work_dir=self.base / "empty_work",
            thumb_dir=self.base / "empty_thumbs",
            lock_path=self.base / "empty.lock",
            session_path=missing_session,
            clock=Clock(lambda: self.fixed_now),
            drive_sync_fn=lambda: None,
            open_video_fn=lambda p: opened_paths.append(p),
            schedule_inspector=lambda: {
                "supported": True,
                "exists": False,
                "enabled": False,
                "task_name": "T",
            },
            startup_toggle_fn=lambda enabled: enabled,
            is_demo=True,
        )

        win = MainWindow(backend, tray_available=True)
        self.addCleanup(win.shutdown_workers)
        win.show()
        self._pump_until(lambda: bool(win.snapshot))

        # 1) Estado vazio em Próximo: página vazia dedicada no content_stack, prévia oculta e cartão vazio com ações
        self.assertIs(
            win.next_tab.content_stack.currentWidget(), win.next_tab.empty_page
        )
        self.assertFalse(win.next_tab.left_card.isVisible())
        self.assertFalse(win.next_tab.media_box.isVisible())
        self.assertFalse(win.next_tab.btn_watch.isVisible())
        self.assertFalse(win.next_tab.btn_frame.isVisible())
        self.assertFalse(win.next_tab.btn_publish.isVisible())
        self.assertFalse(win.next_tab.lbl_confirm_hint.isVisible())
        self.assertNotIn(PALETTE["success"], win.next_tab.lbl_media_status.styleSheet())
        self.assertIn(
            PALETTE["text_secondary"], win.next_tab.lbl_media_status.styleSheet()
        )
        self.assertTrue(win.next_tab.next_empty_card.isVisible())
        self.assertIsNotNone(win.next_tab.next_empty_card.lbl_badge)
        assert win.next_tab.next_empty_card.lbl_badge is not None
        self.assertEqual(win.next_tab.next_empty_card.lbl_badge.text(), "FILA")
        self.assertIsNotNone(win.next_tab.next_empty_card.lbl_meta)
        assert win.next_tab.next_empty_card.lbl_meta is not None
        self.assertIn(
            "Última atualização:", win.next_tab.next_empty_card.lbl_meta.text()
        )
        next_btn_texts = [b.text() for b in win.next_tab.next_empty_card.buttons]
        self.assertEqual(next_btn_texts, ["Atualizar fila", "Abrir pasta de vídeos"])
        self.assertTrue(win.next_tab.next_empty_card.buttons[0].isVisible())
        self.assertEqual(
            win.next_tab.next_empty_card.buttons[0].objectName(), "PrimaryButton"
        )
        self.assertTrue(win.next_tab.next_empty_card.buttons[1].isVisible())
        win.next_tab.next_empty_card.buttons[1].click()
        self.assertEqual(opened_paths, [empty_vdir])
        self.assertFalse(win.next_tab.btn_watch.isEnabled())
        self.assertFalse(win.next_tab.btn_frame.isEnabled())
        self.assertFalse(win.next_tab.btn_publish.isEnabled())
        self.assertIn("não há vídeo", win.next_tab.lbl_confirm_hint.text().lower())

        # 2) Estado vazio em Fila renderiza EmptyStateCard com ações inline
        queue_cards = [
            win.queue_tab.queue_list_container.itemAt(i).widget()
            for i in range(win.queue_tab.queue_list_container.count())
            if isinstance(
                win.queue_tab.queue_list_container.itemAt(i).widget(), EmptyStateCard
            )
        ]
        self.assertEqual(len(queue_cards), 1)
        self.assertEqual(
            [b.text() for b in queue_cards[0].buttons],
            ["Atualizar fila", "Abrir pasta de vídeos"],
        )

        # 3) Aviso de sessão mostra botão "Entrar no Instagram" e aciona o fluxo de login no app
        session_snap = dict(win.snapshot)
        session_snap["blocking_reason"] = None
        session_snap["session_warning"] = (
            "Sessão do Instagram ainda não validada neste computador."
        )
        win._update_banner(session_snap)
        self.assertTrue(win.banners.banner.isVisible())
        self.assertEqual(win.banners.btn_banner_action.text(), "Entrar no Instagram")
        with patch.object(win, "trigger_login") as login_mock:
            win._update_banner(session_snap)
            win.banners.btn_banner_action.click()
        login_mock.assert_called_once()

        # 4) Filtro de data localizado (dd/MM/yyyy) com aplicação automática no Histórico e botão Limpar filtros
        win.tabs.setCurrentIndex(2)
        self.assertFalse(hasattr(win.history_tab, "btn_filter"))
        self.assertFalse(hasattr(win.history_tab, "lbl_history_filter_error"))
        self.assertEqual(win.history_tab.date_filter_edit.displayFormat(), "dd/MM/yyyy")
        self.assertTrue(win.history_tab.date_filter_edit.calendarPopup())
        self.assertFalse(win.history_tab.chk_date_filter.isChecked())
        self.assertFalse(win.history_tab.date_filter_edit.isEnabled())
        self.assertFalse(win.history_tab.btn_clear_filters.isEnabled())

        win.history_tab.chk_date_filter.setChecked(True)
        self._pump_until(
            lambda: win._history_worker is None and not win.history_tab.is_loading()
        )
        self.assertTrue(win.history_tab.date_filter_edit.isEnabled())
        self.assertTrue(win.history_tab.btn_clear_filters.isEnabled())
        win.history_tab.date_filter_edit.setDate(QDate(2026, 12, 2))
        self.assertEqual(win.history_tab.date_filter(), "2026-12-02")
        self._pump_until(
            lambda: (
                win.snapshot["history"]["date_filter"] == "2026-12-02"
                and win._history_worker is None
                and not win.history_tab.is_loading()
            )
        )

        win.history_tab.btn_clear_filters.click()
        self._pump_until(
            lambda: (
                win.snapshot["history"]["date_filter"] is None
                and win._history_worker is None
                and not win.history_tab.is_loading()
            )
        )
        self.assertFalse(win.history_tab.chk_date_filter.isChecked())
        self.assertFalse(win.history_tab.date_filter_edit.isEnabled())
        self.assertFalse(win.history_tab.btn_clear_filters.isEnabled())
        self.assertEqual(win.history_tab.date_filter(), "")

        # 5) Motivo exato de btn_publish desabilitado quando vídeo horizontal precisa de enquadramento
        horiz_snap = dict(win.snapshot)
        horiz_path = self.vdir / "praia_horiz.mp4"
        horiz_snap["next_candidate"] = {
            "filename": "praia_horiz.mp4",
            "path": str(horiz_path),
            "sha256": "b" * 64,
            "account": "demo_user",
            "position": 1,
            "total_in_cycle": 1,
            "cycle_id": 1,
            "media_check": {
                "ok": False,
                "status": "warning",
                "duration": 2.0,
                "summary": "Proporção fora de 9:16.",
            },
        }
        horiz_snap["today_status"] = None
        horiz_snap["blocking_reason"] = None
        win.tabs.setCurrentIndex(0)
        win._update_next_tab(horiz_snap)
        self.assertIs(
            win.next_tab.content_stack.currentWidget(), win.next_tab.preview_page
        )
        self.assertFalse(win.next_tab.next_empty_card.isVisible())
        self.assertTrue(win.next_tab.left_card.isVisible())
        self.assertTrue(win.next_tab.media_box.isVisible())
        self.assertTrue(win.next_tab.btn_publish.isVisible())
        self.assertTrue(win.next_tab.lbl_confirm_hint.isVisible())
        self.assertFalse(win.next_tab.btn_publish.isEnabled())
        self.assertIn("Enquadrar 9:16", win.next_tab.lbl_confirm_hint.text())

        # 6) Motivo exato quando já existe Story publicado hoje
        posted_snap = dict(horiz_snap)
        posted_snap["next_candidate"] = dict(
            horiz_snap["next_candidate"],
            media_check={"ok": True, "status": "ok", "duration": 2.0, "summary": "OK"},
        )
        posted_snap["today_status"] = "posted"
        win._update_next_tab(posted_snap)
        self.assertFalse(win.next_tab.btn_publish.isEnabled())
        self.assertIn("publicado hoje", win.next_tab.lbl_confirm_hint.text().lower())
        win.close()

    def test_framing_dialog_finishes_worker_before_immediate_rerender(self) -> None:
        from stories_app.framing import FramedCopyResult

        class _FinishingWorker:
            def __init__(self) -> None:
                self._running = True
                self.wait_calls = 0

            def isRunning(self) -> bool:
                return self._running

            def wait(self, _timeout: int = 0) -> bool:
                self.wait_calls += 1
                self._running = False
                return True

        fake_started = []

        class _NextWorker:
            def __init__(self, *_args, **_kwargs) -> None:
                self.progress_changed = type(
                    "S", (), {"connect": lambda *a, **k: None}
                )()
                self.render_done = type("S", (), {"connect": lambda *a, **k: None})()
                self.render_failed = type("S", (), {"connect": lambda *a, **k: None})()

            def isRunning(self) -> bool:
                return False

            def start(self) -> None:
                fake_started.append(self)

        horiz_path = self.vdir / "praia_horiz.mp4"
        fdlg = FramingDialog(
            horiz_path,
            "praia_horiz.mp4",
            "b" * 64,
            {"width": 640, "height": 360, "orientation": "horizontal"},
            None,
            out_dir=self.base / "framed_race",
        )
        self.addCleanup(fdlg._stop_worker)

        finishing = _FinishingWorker()
        fdlg._worker = finishing  # type: ignore[assignment]
        dummy_res = FramedCopyResult(
            copy_path=self.base / "framed_race" / "out.mp4",
            original_sha256="b" * 64,
            copy_sha256="c" * 64,
            mode="fit",
            offset=0.0,
            width=1080,
            height=1920,
            duration=2.0,
            has_audio=False,
        )
        fdlg._on_render_done(dummy_res)
        self.assertEqual(finishing.wait_calls, 1)
        self.assertIsNone(fdlg._worker)

        fdlg.rb_fill.setChecked(True)
        with patch("stories_app.ui.framing_dialog._RenderWorker", _NextWorker):
            fdlg._start_render()
        self.assertEqual(len(fake_started), 1)


if __name__ == "__main__":
    unittest.main()
