"""Testes da checklist inline de configuração inicial, 2FA no app e registro de tarefa no Windows."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import types
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QThread
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox, QPushButton

import stories
from stories_app import health, scheduler_info
from stories_app.engine import Clock
from stories_app.ui.app import AppBackend, MainWindow
from stories_app.ui.settings_tabs import ConfigTab
from stories_app.ui.theme import APP_QSS
from stories_app.ui.widgets import TwoFactorBridge, TwoFactorDialog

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


class AuthClientTwoFactorTests(unittest.TestCase):
    def _run_with_fake_instagrapi(
        self, tmp: Path, *, code_provider=None, interactive: bool = False
    ):
        class FakeTwoFactorRequired(Exception):
            pass

        calls: list[tuple[str, str, str | None]] = []

        class FakeClient:
            def load_settings(self, path):
                pass

            def login(self, username, password, verification_code=None):
                calls.append((username, password, verification_code))
                if not verification_code:
                    raise FakeTwoFactorRequired("2fa required")
                return True

            def dump_settings(self, path: Path):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('{"sessionid": "ok"}', encoding="utf-8")

        fake_instagrapi = types.ModuleType("instagrapi")
        fake_instagrapi.Client = FakeClient  # type: ignore[attr-defined]
        fake_exc = types.ModuleType("instagrapi.exceptions")
        fake_exc.TwoFactorRequired = FakeTwoFactorRequired  # type: ignore[attr-defined]
        fake_keyring = types.ModuleType("keyring")
        fake_keyring.get_password = lambda svc, usr: "segredo-teste"  # type: ignore[attr-defined]

        session_path = tmp / "session.json"
        with (
            patch.dict(
                sys.modules,
                {
                    "instagrapi": fake_instagrapi,
                    "instagrapi.exceptions": fake_exc,
                    "keyring": fake_keyring,
                },
            ),
            patch.dict(os.environ, {"IG_USERNAME": "minha_conta"}),
            patch.object(stories, "SESSION_PATH", session_path),
        ):
            cl = stories.auth_client(
                interactive=interactive, code_provider=code_provider
            )
        return cl, calls, session_path

    def test_auth_client_uses_code_provider_for_2fa_and_saves_session(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            _cl, calls, sess = self._run_with_fake_instagrapi(
                Path(d), code_provider=lambda: " 123456 "
            )
            self.assertEqual(len(calls), 2)
            self.assertIsNone(calls[0][2])
            self.assertEqual(calls[1][2], "123456")
            self.assertTrue(sess.is_file())

    def test_auth_client_raises_when_code_provider_returns_empty(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(RuntimeError) as ctx:
                self._run_with_fake_instagrapi(Path(d), code_provider=lambda: "")
            self.assertIn("2FA", str(ctx.exception))

    def test_auth_client_without_code_provider_preserves_non_interactive_raise(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(Exception) as ctx:
                self._run_with_fake_instagrapi(
                    Path(d), code_provider=None, interactive=False
                )
            self.assertIn("2fa", str(ctx.exception).lower())


class RegisterWindowsTaskTests(unittest.TestCase):
    def test_non_windows_returns_clear_portuguese_message(self) -> None:
        with patch.object(scheduler_info.os, "name", "posix"):
            ok, msg = scheduler_info.register_windows_task("09:00", Path("/tmp"))
        self.assertFalse(ok)
        self.assertIn("Windows", msg)

    def test_invalid_time_is_rejected(self) -> None:
        root = Path("/tmp")
        with patch.object(scheduler_info.os, "name", "nt"):
            ok, msg = scheduler_info.register_windows_task("25:99", root)
        self.assertFalse(ok)
        self.assertIn("Horário inválido", msg)

    def test_builds_limited_interactive_task_matching_register_script(self) -> None:
        captured: list[list[str]] = []

        def fake_run(cmd, **kw):
            captured.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            with patch.object(scheduler_info.os, "name", "nt"):
                ok, msg = scheduler_info.register_windows_task(
                    "09:30", root, runner=fake_run
                )
        self.assertTrue(ok, msg)
        self.assertIn("09:30", msg)
        self.assertEqual(len(captured), 1)
        ps_cmd = captured[0][-1]
        self.assertIn("InstagramStoriesPessoal", ps_cmd)
        self.assertIn("-LogonType Interactive", ps_cmd)
        self.assertIn("-RunLevel Limited", ps_cmd)
        self.assertIn("-At '09:30'", ps_cmd)

    def test_register_windows_task_error_messages_and_exception_handling(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            with patch.object(scheduler_info, "_is_windows", return_value=False):
                ok, msg = scheduler_info.register_windows_task("09:00", root)
            self.assertEqual(
                (ok, msg), (False, "O agendamento automático só existe no Windows.")
            )

            with patch.object(scheduler_info, "_is_windows", return_value=True):
                ok, msg = scheduler_info.register_windows_task("bad", root)
            self.assertEqual(
                (ok, msg), (False, "Horário inválido. Use o formato HH:MM.")
            )

            with patch.object(scheduler_info, "_is_windows", return_value=True):
                ok, msg = scheduler_info.register_windows_task(
                    "09:30",
                    root,
                    runner=lambda cmd, **kw: subprocess.CompletedProcess(
                        cmd, 1, "", ""
                    ),
                )
            self.assertEqual(
                (ok, msg),
                (False, "Não foi possível registrar a tarefa no Agendador do Windows."),
            )

            def boom(*_a, **_kw):
                raise RuntimeError("erro genérico")

            with patch.object(scheduler_info, "_is_windows", return_value=True):
                ok, msg = scheduler_info.register_windows_task(
                    "09:30", root, runner=boom
                )
            self.assertFalse(ok)
            self.assertIn("erro genérico", msg)

            # Without explicit runner, patched scheduler_info.subprocess.run is resolved at call time
            with (
                patch.object(scheduler_info, "_is_windows", return_value=True),
                patch.object(
                    scheduler_info.subprocess,
                    "run",
                    return_value=subprocess.CompletedProcess(
                        ["powershell.exe"], 0, "", ""
                    ),
                ) as mock_run,
            ):
                ok, msg = scheduler_info.register_windows_task("08:15", root)
            self.assertEqual((ok, msg), (True, "Agendamento diário ativado às 08:15."))
            self.assertEqual(mock_run.call_count, 1)

    def test_update_task_time_portuguese_messages_and_exception_semantics(self) -> None:
        with patch.object(scheduler_info, "_is_windows", return_value=False):
            ok, msg = scheduler_info.update_task_time("09:00")
        self.assertEqual((ok, msg), (False, "Só existe no Windows."))

        with patch.object(scheduler_info, "_is_windows", return_value=True):
            ok, msg = scheduler_info.update_task_time("99:00")
        self.assertEqual((ok, msg), (False, "Horário inválido."))

        with (
            patch.object(scheduler_info, "_is_windows", return_value=True),
            patch.object(
                scheduler_info.subprocess,
                "run",
                return_value=subprocess.CompletedProcess(["powershell.exe"], 1, "", ""),
            ),
        ):
            ok, msg = scheduler_info.update_task_time("10:15")
        self.assertEqual((ok, msg), (False, "O Agendador recusou a alteração."))

        with (
            patch.object(scheduler_info, "_is_windows", return_value=True),
            patch.object(
                scheduler_info.subprocess,
                "run",
                return_value=subprocess.CompletedProcess(["powershell.exe"], 0, "", ""),
            ),
        ):
            ok, msg = scheduler_info.update_task_time("10:15")
        self.assertEqual((ok, msg), (True, "Tarefa agendada passou a rodar às 10:15."))

        with (
            patch.object(scheduler_info, "_is_windows", return_value=True),
            patch.object(
                scheduler_info.subprocess,
                "run",
                side_effect=subprocess.TimeoutExpired(["powershell.exe"], 30),
            ),
        ):
            ok, msg = scheduler_info.update_task_time("10:15")
        self.assertFalse(ok)
        self.assertIn("timed out", msg)

        # update_task_time only catches (OSError, subprocess.SubprocessError), not generic RuntimeError
        with (
            patch.object(scheduler_info, "_is_windows", return_value=True),
            patch.object(
                scheduler_info.subprocess, "run", side_effect=RuntimeError("unexpected")
            ),
            self.assertRaises(RuntimeError),
        ):
            scheduler_info.update_task_time("10:15")


class SetupChecklistAndUiFlowTests(unittest.TestCase):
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
            QTest.qWait(25)
            elapsed += 25
        self.fail("Timeout aguardando atualização assíncrona da UI")

    def test_config_tab_saves_username_and_password_together_without_modal(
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
                password_get=lambda s, u: vault.get((s, u)),
                password_set=lambda s, u, p: vault.__setitem__((s, u), p),
                schedule_inspector=lambda: {
                    "supported": True,
                    "exists": False,
                    "enabled": False,
                },
            )
            cfg = ConfigTab(svc)
            self.addCleanup(cfg.wait)
            cfg.wait()
            self.app.processEvents()
            # Campo de senha já está habilitado desde o início
            self.assertTrue(cfg.ed_pwd.isEnabled())
            cfg.ed_user.setText("minha_conta")
            cfg.ed_pwd.setText("senha-super-secreta")
            cfg.chk_drive.setChecked(False)
            self.assertFalse(hasattr(cfg, "btn_pwd"))
            self.assertTrue(cfg.btn_save.isEnabled())

            with patch.object(QMessageBox, "information") as info_mock:
                cfg._save()
                self._pump_until(
                    lambda: not cfg._saving and not cfg.lbl_feedback.isHidden()
                )

            info_mock.assert_not_called()
            self.assertEqual(svc.settings()["IG_USERNAME"], "minha_conta")
            self.assertTrue(svc.has_password())
            self.assertEqual(
                vault[("InstagramStoriesPessoal", "minha_conta")], "senha-super-secreta"
            )
            self.assertNotIn(
                "senha-super-secreta", (tmp / ".env").read_text(encoding="utf-8")
            )
            self.assertEqual(cfg.ed_pwd.text(), "")
            self.assertFalse(cfg.lbl_feedback.isHidden())
            self.assertIn("salvas", cfg.lbl_feedback.text().lower())

    def test_two_factor_bridge_marshals_from_worker_thread_to_main_thread(self) -> None:
        dialog_threads: list[object] = []

        class FakeTwoFactorDialog(TwoFactorDialog):
            def exec(self):
                dialog_threads.append(QThread.currentThread())
                self.ed_code.setText("654321")
                return int(QDialog.DialogCode.Accepted)

        bridge = TwoFactorBridge(dialog_factory=lambda p: FakeTwoFactorDialog(parent=p))
        results: list[str | None] = []

        class Worker(QThread):
            def run(self):
                results.append(bridge.request_code())

        w = Worker()
        w.start()
        self._pump_until(lambda: len(results) == 1)
        w.wait()

        self.assertEqual(results, ["654321"])
        self.assertEqual(dialog_threads, [self.app.thread()])

    def test_fresh_install_checklist_banner_footer_diag_and_auto_transition(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            vdir = tmp / "cache"
            vdir.mkdir()
            state_dir = tmp / "state"
            state_dir.mkdir()
            db_path = state_dir / "stories.sqlite3"
            session_path = state_dir / "session.json"
            env_path = tmp / ".env"
            vault: dict[tuple[str, str], str] = {}
            task_state = {"exists": False, "enabled": False}

            def schedule_inspector():
                return {
                    "supported": True,
                    "task_name": "InstagramStoriesPessoal",
                    "exists": task_state["exists"],
                    "enabled": task_state["enabled"],
                    "state": "Ready" if task_state["exists"] else "not_registered",
                    "last_run_at": None,
                    "next_run_at": "09:00" if task_state["exists"] else None,
                    "last_result": 0 if task_state["exists"] else None,
                    "timezone_mismatch": False,
                    "stale": False,
                    "error": None,
                }

            def fake_login():
                session_path.write_text('{"ok": true}', encoding="utf-8")
                return object()

            def fake_register_task(hhmm: str):
                task_state["exists"] = True
                task_state["enabled"] = True
                return True, f"Agendamento diário ativado às {hhmm}."

            def fake_sync():
                (vdir / "video_boas_vindas.mp4").write_bytes(b"fake-mp4-video")

            svc = health.HealthService(
                env_path=env_path,
                video_dir=vdir,
                state_dir=state_dir,
                session_path=session_path,
                db_path=db_path,
                which=lambda t: f"/bin/{t}",
                password_get=lambda s, u: vault.get((s, u)),
                password_set=lambda s, u, p: vault.__setitem__((s, u), p),
                schedule_inspector=schedule_inspector,
                register_task_fn=fake_register_task,
                login_fn=fake_login,
                enable_active=True,
                app_root=tmp,
            )
            opened_folders: list[Path] = []
            backend = AppBackend(
                db_path=db_path,
                video_dir=vdir,
                work_dir=tmp / "work",
                thumb_dir=tmp / "thumbs",
                lock_path=state_dir / "process.lock",
                session_path=session_path,
                clock=Clock(lambda: datetime(2026, 12, 2, 10, 0, tzinfo=TZ)),
                drive_sync_fn=fake_sync,
                open_video_fn=lambda p: opened_folders.append(p),
                schedule_inspector=schedule_inspector,
                health_service=svc,
                is_demo=False,
            )

            with (
                patch.object(stories, "media_probe", return_value=_probe_vertical_ok()),
                patch.object(
                    stories, "make_thumbnail", side_effect=lambda p, output_path=None: p
                ),
            ):
                win = MainWindow(backend, tray_available=True)
                self.addCleanup(win.shutdown_workers)
                win.show()
                self._pump_until(lambda: bool(win.snapshot))

                # 1. Fresh install mostra faixa recolhível expandida acima do Próximo, sem esconder EmptyStateCard
                self.assertTrue(win.next_tab.onboarding.setup_card.isVisible())
                self.assertTrue(win.next_tab.onboarding.setup_body.isVisible())
                self.assertFalse(win.next_tab.onboarding.btn_setup_toggle.isVisible())
                self.assertIn("0 de 4", win.header.lbl_subtitle.text())

                # Apenas o passo 1 "Configurar conta" é PrimaryButton visível; passo 2 fica desabilitado até salvar credenciais
                visible_primary = [
                    b
                    for b in win.findChildren(QPushButton)
                    if b.objectName() == "PrimaryButton" and b.isVisible()
                ]
                self.assertEqual(
                    [b.text() for b in visible_primary], ["Configurar conta"]
                )
                self.assertFalse(
                    win.next_tab.onboarding.rows["session"]["button"].isEnabled()
                )

                # Banner de sessão e botão do rodapé ficam ocultos enquanto a faixa já exibe esses passos
                self.assertFalse(win.banners.banner.isVisible())
                self.assertFalse(win.footer.btn_register_task.isVisible())
                self.assertNotIn("leitura apenas", win.footer.lbl_schedule.text())

                # EmptyStateCard ocupa a página vazia dedicada sem exibir prévia nem duplicar "Atualizar fila"
                self.assertIs(
                    win.next_tab.content_stack.currentWidget(), win.next_tab.empty_page
                )
                self.assertFalse(win.next_tab.left_card.isVisible())
                self.assertFalse(win.next_tab.media_box.isVisible())
                self.assertFalse(win.next_tab.btn_watch.isVisible())
                self.assertFalse(win.next_tab.btn_frame.isVisible())
                self.assertFalse(win.next_tab.btn_publish.isVisible())
                self.assertFalse(win.next_tab.lbl_confirm_hint.isVisible())
                self.assertTrue(win.next_tab.next_empty_card.isVisible())
                empty_btns = {b.text(): b for b in win.next_tab.next_empty_card.buttons}
                self.assertIn("Atualizar fila", empty_btns)
                self.assertFalse(empty_btns["Atualizar fila"].isVisible())
                self.assertIn("Abrir pasta de vídeos", empty_btns)
                self.assertTrue(empty_btns["Abrir pasta de vídeos"].isVisible())
                visible_next_sync_btns = [
                    b
                    for b in win.next_tab.findChildren(QPushButton)
                    if b.text() == "Atualizar fila" and b.isVisible()
                ]
                self.assertEqual(len(visible_next_sync_btns), 1)
                empty_btns["Abrir pasta de vídeos"].click()
                self.assertEqual(opened_folders, [vdir])

                # DiagnosticsTab mostra botão 'Ativar agendamento' para tarefa ausente
                win.diag_tab._show_results(svc.offline(include_schedule=True))
                diag_btns = [
                    b.text() for b in win.diag_tab.body.findChildren(QPushButton)
                ]
                self.assertIn("Ativar agendamento", diag_btns)

                # 2. Passo 1: salvar usuário + senha juntos na ConfigTab libera passo 2 como único PrimaryButton
                win.config_tab.ed_user.setText("minha_conta")
                win.config_tab.ed_pwd.setText("senha123")
                win.config_tab.chk_drive.setChecked(False)
                win.config_tab._save()
                self._pump_until(lambda: "1 de 4" in win.header.lbl_subtitle.text())
                self.assertTrue(
                    win.next_tab.onboarding.rows["account"]["badge"].isVisible()
                )
                self.assertTrue(
                    win.next_tab.onboarding.rows["session"]["button"].isEnabled()
                )
                self.assertFalse(win.banners.banner.isVisible())
                visible_primary = [
                    b
                    for b in win.findChildren(QPushButton)
                    if b.objectName() == "PrimaryButton" and b.isVisible()
                ]
                self.assertEqual(
                    [b.text() for b in visible_primary], ["Entrar no Instagram"]
                )

                # 3. Passo 2: login pelo botão do passo 2 na faixa (confirmação compartilhada)
                with patch.object(
                    QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes
                ) as q_mock:
                    win.next_tab.onboarding.rows["session"]["button"].click()
                    self._pump_until(
                        lambda: (
                            bool(win.snapshot.get("session_ready")) and not win._busy
                        )
                    )
                q_mock.assert_called_once()
                self.assertFalse(win.banners.banner.isVisible())
                self.assertTrue(
                    win.next_tab.onboarding.rows["session"]["badge"].isVisible()
                )

                # 4. Passo 3: sincronizar vídeos pelo botão do passo 3
                win.next_tab.onboarding.rows["videos"]["button"].click()
                self._pump_until(
                    lambda: "3 de 4" in win.header.lbl_subtitle.text() and not win._busy
                )
                self.assertTrue(
                    win.next_tab.onboarding.rows["videos"]["badge"].isVisible()
                )

                # Cria rodada para haver candidato elegível na prévia mesmo sem agendamento Windows
                conn = stories.database(db_path)
                with conn:
                    stories.ensure_cycle(conn)
                conn.close()
                win.refresh_snapshot()
                self._pump_until(
                    lambda: (
                        win.next_tab.lbl_next_title.text() == "video_boas_vindas.mp4"
                    )
                )
                self.assertIs(
                    win.next_tab.content_stack.currentWidget(),
                    win.next_tab.preview_page,
                )
                self.assertFalse(win.next_tab.next_empty_card.isVisible())
                self.assertTrue(win.next_tab.left_card.isVisible())
                self.assertTrue(win.next_tab.media_box.isVisible())
                self.assertTrue(win.next_tab.btn_watch.isVisible())
                self.assertTrue(win.next_tab.btn_frame.isVisible())
                self.assertTrue(win.next_tab.btn_publish.isVisible())
                self.assertTrue(win.next_tab.lbl_confirm_hint.isVisible())
                self.assertTrue(win.next_tab.btn_watch.isEnabled())
                self.assertTrue(win.next_tab.btn_frame.isEnabled())
                self.assertTrue(win.next_tab.btn_publish.isEnabled())

                # Como só resta o passo opcional de agendamento, a faixa pode ser recolhida
                self.assertTrue(win.next_tab.onboarding.btn_setup_toggle.isVisible())
                self.assertFalse(win.footer.btn_register_task.isVisible())
                win.next_tab.onboarding.btn_setup_toggle.click()
                self.app.processEvents()
                self.assertTrue(win.next_tab.onboarding.setup_card.isVisible())
                self.assertFalse(win.next_tab.onboarding.setup_body.isVisible())
                self.assertTrue(win.footer.btn_register_task.isVisible())
                self.assertEqual(win.next_tab.btn_publish.objectName(), "PrimaryButton")

                # 5. Passo 4: ativar agendamento pelo rodapé -> faixa se oculta automaticamente
                win.footer.btn_register_task.click()
                self._pump_until(
                    lambda: (
                        not win.next_tab.onboarding.setup_card.isVisible()
                        and not win._busy
                    )
                )
                self.assertFalse(win.footer.btn_register_task.isVisible())
                self.assertIn("Ativo", win.footer.lbl_schedule.text())
                self.assertEqual(
                    win.next_tab.lbl_next_title.text(), "video_boas_vindas.mp4"
                )
                self.assertTrue(win.next_tab.btn_publish.isEnabled())
                self.assertEqual(win.next_tab.btn_publish.objectName(), "PrimaryButton")
                win.close()

    def test_expired_session_keeps_preview_watch_frame_enabled_and_gates_publish(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            vdir = tmp / "cache"
            vdir.mkdir()
            state_dir = tmp / "state"
            state_dir.mkdir()
            db_path = state_dir / "stories.sqlite3"
            session_path = (
                state_dir / "session.json"
            )  # ausente -> sessão expirada/não validada
            env_path = tmp / ".env"
            env_path.write_text(
                "IG_USERNAME=minha_conta\nDRIVE_ENABLED=false\nPOST_TIME=09:00\n",
                encoding="utf-8",
            )
            vault = {("InstagramStoriesPessoal", "minha_conta"): "senha123"}

            (vdir / "video_local.mp4").write_bytes(b"fake-mp4-video")
            conn = stories.database(db_path)
            stories.sync_files(conn, vdir)
            with conn:
                stories.ensure_cycle(conn)
            conn.close()

            schedule_inspector = lambda: {  # noqa: E731
                "supported": True,
                "task_name": "InstagramStoriesPessoal",
                "exists": False,
                "enabled": False,
                "state": "not_registered",
                "last_run_at": None,
                "next_run_at": None,
                "last_result": None,
                "timezone_mismatch": False,
                "stale": False,
                "error": None,
            }
            svc = health.HealthService(
                env_path=env_path,
                video_dir=vdir,
                state_dir=state_dir,
                session_path=session_path,
                db_path=db_path,
                which=lambda t: f"/bin/{t}",
                password_get=lambda s, u: vault.get((s, u)),
                password_set=lambda s, u, p: vault.__setitem__((s, u), p),
                schedule_inspector=schedule_inspector,
                app_root=tmp,
            )
            backend = AppBackend(
                db_path=db_path,
                video_dir=vdir,
                work_dir=tmp / "work",
                thumb_dir=tmp / "thumbs",
                lock_path=state_dir / "process.lock",
                session_path=session_path,
                clock=Clock(lambda: datetime(2026, 12, 2, 10, 0, tzinfo=TZ)),
                drive_sync_fn=lambda: None,
                schedule_inspector=schedule_inspector,
                health_service=svc,
                is_demo=False,
            )

            with (
                patch.object(stories, "media_probe", return_value=_probe_vertical_ok()),
                patch.object(
                    stories, "make_thumbnail", side_effect=lambda p, output_path=None: p
                ),
            ):
                win = MainWindow(backend, tray_available=True)
                self.addCleanup(win.shutdown_workers)
                win.show()
                self._pump_until(lambda: bool(win.snapshot))

                self.assertTrue(win.next_tab.onboarding.setup_card.isVisible())
                self.assertEqual(win.next_tab.lbl_next_title.text(), "video_local.mp4")
                self.assertTrue(win.next_tab.btn_watch.isEnabled())
                self.assertTrue(win.next_tab.btn_frame.isEnabled())
                self.assertFalse(win.next_tab.btn_publish.isEnabled())
                self.assertIn("sessão", win.next_tab.lbl_confirm_hint.text().lower())
                win.close()

    def test_busy_subtitle_preserved_and_uncertain_banner_visible_with_setup_strip(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            vdir = tmp / "cache"
            vdir.mkdir()
            state_dir = tmp / "state"
            state_dir.mkdir()
            db_path = state_dir / "stories.sqlite3"
            session_path = state_dir / "session.json"
            env_path = tmp / ".env"
            vault: dict[tuple[str, str], str] = {}

            schedule_inspector = lambda: {  # noqa: E731
                "supported": True,
                "task_name": "InstagramStoriesPessoal",
                "exists": False,
                "enabled": False,
                "state": "not_registered",
                "last_run_at": None,
                "next_run_at": None,
                "last_result": None,
                "timezone_mismatch": False,
                "stale": False,
                "error": None,
            }
            svc = health.HealthService(
                env_path=env_path,
                video_dir=vdir,
                state_dir=state_dir,
                session_path=session_path,
                db_path=db_path,
                which=lambda t: f"/bin/{t}",
                password_get=lambda s, u: vault.get((s, u)),
                password_set=lambda s, u, p: vault.__setitem__((s, u), p),
                schedule_inspector=schedule_inspector,
                app_root=tmp,
            )
            backend = AppBackend(
                db_path=db_path,
                video_dir=vdir,
                work_dir=tmp / "work",
                thumb_dir=tmp / "thumbs",
                lock_path=state_dir / "process.lock",
                session_path=session_path,
                clock=Clock(lambda: datetime(2026, 12, 2, 10, 0, tzinfo=TZ)),
                drive_sync_fn=lambda: None,
                schedule_inspector=schedule_inspector,
                health_service=svc,
                is_demo=False,
            )

            win = MainWindow(backend, tray_available=True)
            self.addCleanup(win.shutdown_workers)
            win.show()
            self._pump_until(lambda: bool(win.snapshot))

            # Enquanto _busy está ativo, atualizações de snapshot não sobrescrevem lbl_subtitle
            win._set_busy(True, "Sincronizando fila em segundo plano…", syncing=True)
            win._apply_snapshot(dict(win.snapshot), None, None)
            self.assertEqual(
                win.header.lbl_subtitle.text(), "Sincronizando fila em segundo plano…"
            )

            # Ao sair de _busy sem credenciais salvas, passo 2 permanece desabilitado
            win._set_busy(False)
            self.assertFalse(
                win.next_tab.onboarding.rows["session"]["button"].isEnabled()
            )

            # Incidente uncertain_attempt mantém ActionBanner visível mesmo com faixa de setup expandida
            uncertain_snap = dict(win.snapshot)
            uncertain_snap["blocking_reason"] = {
                "code": "uncertain_attempt",
                "filename": "video_incerto.mp4",
                "started_hhmm": "09:00",
                "message": "Confirme se o Story foi publicado.",
            }
            win._apply_snapshot(uncertain_snap, None, None)
            self.assertTrue(win.next_tab.onboarding.setup_card.isVisible())
            self.assertTrue(win.banners.banner.isVisible())
            self.assertEqual(
                win.banners.btn_banner_action.text(), "Registrar verificação →"
            )
            win.close()

    def test_empty_card_sync_button_reevaluates_on_onboarding_toggle_and_post_setup(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            vdir = tmp / "videos"
            vdir.mkdir()
            state_dir = tmp / "state"
            state_dir.mkdir()
            db_path = state_dir / "stories.sqlite3"
            stories.database(db_path).close()
            session_path = state_dir / "session.json"
            session_path.write_text('{"session": true}', encoding="utf-8")
            env_path = tmp / ".env"
            env_path.write_text(
                "IG_USERNAME=conta_ok\nDRIVE_ENABLE=false\n", encoding="utf-8"
            )
            vault: dict[tuple[str, str], str] = {
                ("instagram_stories_pessoal", "conta_ok"): "segredo"
            }

            def schedule_inspector() -> dict:
                return {
                    "supported": True,
                    "exists": False,
                    "enabled": False,
                    "task_name": "StoriesPessoalDaily",
                }

            svc = health.HealthService(
                env_path=env_path,
                video_dir=vdir,
                state_dir=state_dir,
                session_path=session_path,
                db_path=db_path,
                which=lambda t: f"/bin/{t}",
                password_get=lambda s, u: vault.get((s, u)),
                password_set=lambda s, u, p: vault.__setitem__((s, u), p),
                schedule_inspector=schedule_inspector,
                enable_active=True,
                app_root=tmp,
            )
            backend = AppBackend(
                db_path=db_path,
                video_dir=vdir,
                work_dir=tmp / "work",
                thumb_dir=tmp / "thumbs",
                lock_path=state_dir / "process.lock",
                session_path=session_path,
                clock=Clock(lambda: datetime(2026, 12, 2, 10, 0, tzinfo=TZ)),
                drive_sync_fn=lambda: None,
                schedule_inspector=schedule_inspector,
                health_service=svc,
                is_demo=False,
            )

            win = MainWindow(backend, tray_available=True)
            self.addCleanup(win.shutdown_workers)
            win.show()
            self._pump_until(lambda: bool(win.snapshot))

            # Sem vídeos: passo 3 ('videos') visível suprime "Atualizar fila" no cartão vazio
            self.assertTrue(win.next_tab.onboarding.step_visible("videos"))
            btn_sync, btn_folder = win.next_tab.next_empty_card.buttons
            self.assertFalse(btn_sync.isVisible())
            self.assertTrue(btn_folder.isVisible())

            # Com conta, sessão e vídeo no cache (mp4_count=1) mas sem candidato na rodada,
            # passo 3 conclui e apenas o passo 4 opcional fica pendente -> faixa recolhível
            snap_no_cycle = dict(win.snapshot)
            snap_no_cycle["next_candidate"] = None
            snap_no_cycle["session_ready"] = True
            snap_no_cycle["setup_state"] = dict(
                snap_no_cycle.get("setup_state") or {},
                username="conta_ok",
                user_valid=True,
                has_password=True,
                mp4_count=1,
            )
            win._update_next_tab(snap_no_cycle)

            self.assertFalse(win.next_tab.onboarding.step_visible("videos"))
            self.assertTrue(win.next_tab.onboarding.collapsible)
            self.assertTrue(btn_sync.isVisible())
            self.assertEqual(
                btn_sync.objectName(), ""
            )  # passo 4 ainda é o PrimaryButton enquanto expandido

            # Ao recolher a faixa de onboarding, "Atualizar fila" passa a ser PrimaryButton
            win.next_tab.onboarding.toggle()
            self.assertTrue(btn_sync.isVisible())
            self.assertEqual(btn_sync.objectName(), "PrimaryButton")
            self.assertTrue(btn_folder.isVisible())

            # Ao expandir novamente, "Atualizar fila" volta a ser secundário
            win.next_tab.onboarding.toggle()
            self.assertTrue(btn_sync.isVisible())
            self.assertEqual(btn_sync.objectName(), "")
            win.close()


if __name__ == "__main__":
    unittest.main()
