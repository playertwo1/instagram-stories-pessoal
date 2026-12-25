import os
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from stories_app import health
from stories_app import settings_store as ss


def _svc(
    tmp: Path,
    *,
    which=None,
    runner=None,
    vault=None,
    schedule=None,
    login=None,
    stories_module=None,
):
    vault = {} if vault is None else vault
    return health.HealthService(
        env_path=tmp / ".env",
        video_dir=tmp / "cache",
        state_dir=tmp / "state",
        session_path=tmp / "state" / "session.json",
        db_path=tmp / "state" / "db.sqlite3",
        stories_module=stories_module,
        which=which or (lambda t: f"/bin/{t}"),
        runner=runner
        or (
            lambda *a, **k: subprocess.CompletedProcess(a, 0, "ffmpeg version 9\n", "")
        ),
        password_get=lambda s, u: vault.get((s, u)),
        password_set=lambda s, u, p: vault.__setitem__((s, u), p),
        schedule_inspector=schedule
        or (
            lambda: {
                "supported": True,
                "exists": True,
                "enabled": True,
                "last_result": 0,
            }
        ),
        login_fn=login,
    )


class SettingsStoreTests(unittest.TestCase):
    def test_validate_rejects_bad_values(self):
        err = ss.validate(
            {
                "IG_USERNAME": "SEU_USUARIO",
                "POST_TIME": "25:00",
                "TIMEZONE": "Marte/Olimpo",
                "DRIVE_ENABLED": "true",
                "DRIVE_REMOTE": "gdrive:",
            }
        )
        self.assertEqual(
            set(err), {"IG_USERNAME", "POST_TIME", "TIMEZONE", "DRIVE_REMOTE"}
        )

    def test_drive_remote_ignored_when_drive_off(self):
        ok = {
            "IG_USERNAME": "@conta.demo",
            "POST_TIME": "09:00",
            "TIMEZONE": "America/Sao_Paulo",
            "DRIVE_ENABLED": "false",
            "DRIVE_REMOTE": "",
        }
        self.assertEqual(ss.validate(ok), {})
        self.assertEqual(ss.normalize(ok)["IG_USERNAME"], "conta.demo")

    def test_save_preserves_comments_and_unknown_keys(self):
        with tempfile.TemporaryDirectory() as d:
            env = Path(d) / ".env"
            env.write_text(
                "# meu comentário\nOUTRA=1\nPOST_TIME=08:00\n", encoding="utf-8"
            )
            ss.save_settings(
                env,
                {
                    "IG_USERNAME": "conta_demo",
                    "POST_TIME": "10:30",
                    "TIMEZONE": "America/Sao_Paulo",
                    "DRIVE_ENABLED": "true",
                    "DRIVE_REMOTE": "gdrive:Pasta/X",
                },
            )
            text = env.read_text(encoding="utf-8")
            self.assertIn("# meu comentário", text)
            self.assertIn("OUTRA=1", text)
            self.assertIn("POST_TIME=10:30", text)
            self.assertNotIn("08:00", text)
            self.assertEqual(ss.read_settings(env)["IG_USERNAME"], "conta_demo")
            self.assertEqual(
                [p.name for p in Path(d).iterdir() if p.name != ".env"], []
            )

    def test_save_invalid_does_not_touch_file(self):
        with tempfile.TemporaryDirectory() as d:
            env = Path(d) / ".env"
            env.write_text("POST_TIME=08:00\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                ss.save_settings(env, {"IG_USERNAME": "", "POST_TIME": "08:00"})
            self.assertEqual(env.read_text(encoding="utf-8"), "POST_TIME=08:00\n")

    def test_password_goes_to_vault_never_env(self):
        with tempfile.TemporaryDirectory() as d:
            vault = {}
            svc = _svc(Path(d), vault=vault)
            svc.save(
                {
                    "IG_USERNAME": "conta_demo",
                    "POST_TIME": "09:00",
                    "TIMEZONE": "America/Sao_Paulo",
                    "DRIVE_ENABLED": "false",
                    "DRIVE_REMOTE": "",
                }
            )
            self.assertFalse(svc.has_password())
            svc.save_password("senha-ficticia-123")
            self.assertTrue(svc.has_password())
            self.assertNotIn(
                "senha-ficticia-123", (Path(d) / ".env").read_text(encoding="utf-8")
            )
            with self.assertRaises(ValueError):
                svc.save_password("")


class HealthTests(unittest.TestCase):
    def _configured(self, tmp: Path, **kw):
        svc = _svc(tmp, **kw)
        svc.save(
            {
                "IG_USERNAME": "conta_demo",
                "POST_TIME": "09:00",
                "TIMEZONE": "America/Sao_Paulo",
                "DRIVE_ENABLED": "true",
                "DRIVE_REMOTE": "gdrive:Pasta/Entrada",
            }
        )
        return svc

    def test_empty_install_says_what_to_redo(self):
        with tempfile.TemporaryDirectory() as d:
            res = {r.id: r for r in _svc(Path(d)).offline()}
            self.assertEqual(res["env"].status, health.FAIL)
            self.assertEqual(res["ig_username"].status, health.FAIL)
            self.assertEqual(res["ig_username"].tab, "config")
            level, text = health.summarize(list(res.values()))
            self.assertEqual(level, health.FAIL)
            self.assertIn("Precisa refazer", text)

    def test_fully_configured_is_ok_or_warn_only(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            svc = self._configured(
                tmp, vault={("InstagramStoriesPessoal", "conta_demo"): "x"}
            )
            (tmp / "cache").mkdir()
            (tmp / "cache" / "a.mp4").write_bytes(b"x")
            (tmp / "state").mkdir(exist_ok=True)
            (tmp / "state" / "session.json").write_text("{}", encoding="utf-8")
            res = svc.offline()
            fails = [r for r in res if r.status == health.FAIL]
            self.assertEqual(fails, [], fails)

    def test_missing_binary_and_task_are_failures_with_fix(self):
        with tempfile.TemporaryDirectory() as d:
            svc = self._configured(
                Path(d),
                which=lambda t: None if t == "rclone" else f"/bin/{t}",
                schedule=lambda: {"supported": True, "exists": False},
            )
            res = {r.id: r for r in svc.offline()}
            self.assertEqual(res["bin_rclone"].status, health.FAIL)
            self.assertIn("Instalar", res["bin_rclone"].fix)
            self.assertEqual(res["bin_rclone"].action, "install:rclone")
            self.assertEqual(res["schedule"].status, health.FAIL)
            self.assertEqual(res["schedule"].action, "register_task")
            self.assertIn("Ativar agendamento", res["schedule"].fix)
            self.assertNotIn("register_task.ps1", res["schedule"].fix)

    def test_drive_off_makes_rclone_optional(self):
        with tempfile.TemporaryDirectory() as d:
            svc = _svc(Path(d), which=lambda t: None if t == "rclone" else f"/bin/{t}")
            svc.save({"IG_USERNAME": "conta_demo", "DRIVE_ENABLED": "false"})
            self.assertEqual(
                {r.id: r for r in svc.offline()}["bin_rclone"].status, health.SKIP
            )

    def test_active_drive_listing_success_empty_and_error(self):
        with tempfile.TemporaryDirectory() as d:

            def runner_factory(stdout, code=0, stderr=""):
                return lambda cmd, **k: subprocess.CompletedProcess(
                    cmd, code, stdout if cmd[0] == "rclone" else "ok\n", stderr
                )

            for out, code, err, expected in (
                ("a.mp4\nb.mp4\n", 0, "", health.OK),
                ("", 0, "", health.WARN),
                ("", 3, "directory not found", health.FAIL),
            ):
                svc = self._configured(Path(d), runner=runner_factory(out, code, err))
                r = {x.id: x for x in svc.active()}["drive_list"]
                self.assertEqual(r.status, expected, (out, code))
            self.assertIn("Conectar Drive", r.fix)
            self.assertEqual(r.action, "drive_auth")

    def test_active_never_runs_anything_but_read_commands(self):
        with tempfile.TemporaryDirectory() as d:
            seen = []

            def runner(cmd, **k):
                seen.append(cmd[:2])
                return subprocess.CompletedProcess(cmd, 0, "x\n", "")

            self._configured(Path(d), runner=runner).active()
            self.assertTrue(seen)
            for cmd in seen:
                self.assertIn(
                    cmd[0] if cmd[1] in ("-version", "-v") else tuple(cmd),
                    [*("ffmpeg", "ffprobe"), ("rclone", "lsf")],
                )

    def test_login_check_classifies_without_leaking_secrets(self):
        r = health.check_instagram_login(
            lambda: (_ for _ in ()).throw(
                RuntimeError("challenge_required password=abc123")
            )
        )
        self.assertEqual(r.status, health.FAIL)
        self.assertEqual(r.action, "login")
        self.assertEqual(r.tab, "")
        self.assertNotIn("abc123", r.detail + r.fix)
        self.assertIn("app oficial", r.fix)

        r_2fa = health.check_instagram_login(
            lambda: (_ for _ in ()).throw(RuntimeError("TwoFactorRequired"))
        )
        self.assertEqual(r_2fa.status, health.FAIL)
        self.assertEqual(r_2fa.action, "login")
        self.assertEqual(r_2fa.tab, "")

        r_cred = health.check_instagram_login(
            lambda: (_ for _ in ()).throw(RuntimeError("bad_password"))
        )
        self.assertEqual(r_cred.status, health.FAIL)
        self.assertEqual(r_cred.action, "login")
        self.assertEqual(r_cred.tab, "config")

        self.assertEqual(
            health.check_instagram_login(lambda: object()).status, health.OK
        )

    def test_corrupt_db_is_reported(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            (tmp / "state").mkdir()
            (tmp / "state" / "db.sqlite3").write_bytes(b"not a database" * 50)
            r = {x.id: x for x in _svc(tmp).offline()}["db"]
            self.assertEqual(r.status, health.FAIL)

    def test_deps_check_requires_dotenv_and_tzdata(self):
        import importlib.util
        from unittest.mock import patch

        real_find_spec = importlib.util.find_spec
        for missing in ("dotenv", "tzdata", "instagrapi"):
            with self.subTest(missing=missing), tempfile.TemporaryDirectory() as d:
                tmp = Path(d)

                def missing_spec(name, *args, _missing=missing, **kwargs):
                    if name == _missing:
                        return None
                    return real_find_spec(name, *args, **kwargs)

                with patch.object(
                    importlib.util, "find_spec", side_effect=missing_spec
                ):
                    res = {r.id: r for r in _svc(tmp).offline()}
                self.assertEqual(res["deps"].status, health.FAIL)
                self.assertIn(missing, res["deps"].technical_detail)
                self.assertIn(
                    "Comando técnico: pip install -r requirements.txt",
                    res["deps"].technical_detail,
                )

    def test_deps_check_handles_import_error_and_stub_modules(self):
        import importlib.util
        import types
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            with patch.dict(sys.modules, {"instagrapi": None}):
                res_missing = {r.id: r for r in _svc(tmp).offline()}
            self.assertEqual(res_missing["deps"].status, health.FAIL)
            self.assertIn("instagrapi", res_missing["deps"].technical_detail)

            stub = types.ModuleType("instagrapi")
            stub.__spec__ = None
            with patch.dict(sys.modules, {"instagrapi": stub}):
                res_stub = {r.id: r for r in _svc(tmp).offline()}
            self.assertEqual(res_stub["deps"].status, health.OK)

        real_find_spec = importlib.util.find_spec
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)

            def raising_spec(name, *args, **kwargs):
                if name == "instagrapi":
                    raise ImportError("blocked")
                return real_find_spec(name, *args, **kwargs)

            with patch.object(importlib.util, "find_spec", side_effect=raising_spec):
                res_err = {r.id: r for r in _svc(tmp).offline()}
            self.assertEqual(res_err["deps"].status, health.FAIL)
            self.assertIn("instagrapi", res_err["deps"].technical_detail)

    def test_offline_checks_do_not_import_instagrapi(self):
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            with patch.dict(sys.modules):
                for key in list(sys.modules):
                    if key == "instagrapi" or key.startswith("instagrapi."):
                        del sys.modules[key]
                self.assertNotIn("instagrapi", sys.modules)
                res = {r.id: r for r in _svc(tmp).offline()}
                self.assertEqual(res["deps"].status, health.OK)
                self.assertNotIn("instagrapi", sys.modules)


class DoctorCliTests(unittest.TestCase):
    def _setup_env(
        self,
        tmp: Path,
        settings: dict[str, str] | None = None,
        *,
        create_env: bool = True,
    ):
        if create_env:
            base = {
                "IG_USERNAME": "conta_demo",
                "POST_TIME": "09:00",
                "TIMEZONE": "America/Sao_Paulo",
                "DRIVE_ENABLED": "true",
                "DRIVE_REMOTE": "gdrive:Pasta/Entrada",
            }
            if settings:
                base.update(settings)
            ss.save_settings(tmp / ".env", base)
        (tmp / "cache").mkdir(exist_ok=True)
        (tmp / "cache" / "a.mp4").write_bytes(b"x")
        (tmp / "state").mkdir(exist_ok=True)
        (tmp / "state" / "session.json").write_text("{}", encoding="utf-8")

    def _run_doctor(
        self,
        tmp: Path,
        *,
        os_name: str = "nt",
        which=None,
        password: str | None = "segredo",
    ) -> tuple[bool, str]:
        import contextlib
        import io
        from unittest.mock import patch

        import keyring

        import stories

        which_fn = which or (lambda t: f"/bin/{t}")
        buf = io.StringIO()
        with (
            patch.object(stories, "ROOT", tmp),
            patch.object(stories, "VIDEO_DIR", tmp / "cache"),
            patch.object(stories, "STATE_DIR", tmp / "state"),
            patch.object(stories, "SESSION_PATH", tmp / "state" / "session.json"),
            patch.object(stories, "DB_PATH", tmp / "state" / "stories.sqlite3"),
            patch.object(stories.os, "name", os_name),
            patch.object(stories.shutil, "which", which_fn),
            patch.object(keyring, "get_password", return_value=password),
            contextlib.redirect_stdout(buf),
        ):
            ok = stories.doctor()
        return ok, buf.getvalue()

    def test_healthy_setup_returns_true_and_skips_task_scheduler(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            self._setup_env(tmp)
            ok, out = self._run_doctor(tmp)
            self.assertTrue(ok, out)
            self.assertIn(
                "DIAGNÓSTICO LOCAL (não realiza publicações nem autenticação):", out
            )
            self.assertIn(
                "Conta Google e Instagram exigem autorização humana; doctor NÃO as verifica.",
                out,
            )
            self.assertIn("[OK]", out)
            self.assertNotIn("[FALTA]", out)
            self.assertNotIn("Tarefa agendada do Windows", out)

    def test_drive_off_without_rclone_skips_drive_and_returns_true(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            self._setup_env(tmp, {"DRIVE_ENABLED": "false", "DRIVE_REMOTE": ""})
            ok, out = self._run_doctor(
                tmp, which=lambda t: None if t == "rclone" else f"/bin/{t}"
            )
            self.assertTrue(ok, out)
            self.assertIn("[PULADO] Pasta do Google Drive", out)
            self.assertIn("[PULADO] Conector do Google Drive", out)
            self.assertNotIn("[FALTA]", out)

    def test_non_brasilia_iana_timezone_passes_without_warning(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            self._setup_env(tmp, {"TIMEZONE": "America/Manaus"})
            ok, out = self._run_doctor(tmp)
            self.assertTrue(ok, out)
            self.assertIn("[OK]     Fuso horário: Manaus", out)
            self.assertNotIn("Fuso horário diferente de Brasília", out)
            self.assertNotIn("[FALTA]", out)

    def test_all_supported_brazil_timezones_and_custom_iana_emit_no_tz_contract_warning(
        self,
    ):
        import stories
        from stories_app import health
        from stories_app import settings_store as ss

        zones = [iana for _, iana in ss.BRAZIL_TIMEZONES] + ["Europe/Lisbon"]
        for iana in zones:
            with self.subTest(timezone=iana), tempfile.TemporaryDirectory() as d:
                tmp = Path(d)
                self._setup_env(tmp, {"TIMEZONE": iana})
                db_path = tmp / "state" / "stories.sqlite3"
                conn = stories.database(db_path)
                conn.close()
                results = health.run_offline_checks(
                    env_path=tmp / ".env",
                    video_dir=tmp / "cache",
                    state_dir=tmp / "state",
                    session_path=tmp / "state" / "session.json",
                    db_path=db_path,
                    which=lambda t: f"/bin/{t}",
                    password_get=lambda _s, _u: "segredo",
                    check_windows=False,
                )
                by_id = {r.id: r for r in results}
                self.assertNotIn("tz_contract", by_id)
                self.assertEqual(by_id["timezone"].status, health.OK)
                self.assertEqual(by_id["timezone"].detail, ss.timezone_label(iana))
                self.assertFalse(any(r.status == health.WARN for r in results))

    def test_invalid_iana_timezone_fails_offline_checks(self):
        from stories_app import health

        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            self._setup_env(tmp)
            (tmp / ".env").write_text(
                "IG_USERNAME=conta_demo\n"
                "POST_TIME=09:00\n"
                "TIMEZONE=Invalid/Nowhere\n"
                "DRIVE_ENABLED=true\n"
                "DRIVE_REMOTE=gdrive:Pasta/Entrada\n",
                encoding="utf-8",
            )
            results = health.run_offline_checks(
                env_path=tmp / ".env",
                video_dir=tmp / "cache",
                state_dir=tmp / "state",
                session_path=tmp / "state" / "session.json",
                db_path=tmp / "state" / "stories.sqlite3",
                which=lambda t: f"/bin/{t}",
                password_get=lambda _s, _u: "segredo",
                check_windows=False,
            )
            by_id = {r.id: r for r in results}
            self.assertEqual(by_id["timezone"].status, health.FAIL)
            self.assertNotIn("tz_contract", by_id)

    def test_missing_env_returns_false_and_cli_exits_2(self):
        import contextlib
        import io
        from unittest.mock import patch

        import keyring

        import stories

        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            self._setup_env(tmp, create_env=False)
            ok, out = self._run_doctor(tmp)
            self.assertFalse(ok)
            self.assertIn("[FALTA]  Configuração salva", out)

            buf = io.StringIO()
            with (
                patch.object(stories, "ROOT", tmp),
                patch.object(stories, "VIDEO_DIR", tmp / "cache"),
                patch.object(stories, "STATE_DIR", tmp / "state"),
                patch.object(stories, "SESSION_PATH", tmp / "state" / "session.json"),
                patch.object(stories, "DB_PATH", tmp / "state" / "stories.sqlite3"),
                patch.object(stories.os, "name", "nt"),
                patch.object(stories.shutil, "which", lambda t: f"/bin/{t}"),
                patch.object(keyring, "get_password", return_value="segredo"),
                patch.object(sys, "argv", ["stories.py", "doctor"]),
                contextlib.redirect_stdout(buf),
                self.assertRaises(SystemExit) as ctx,
            ):
                stories.main()
            self.assertEqual(ctx.exception.code, 2)

    def test_missing_ffmpeg_returns_false_and_cli_exits_2(self):
        import contextlib
        import io
        from unittest.mock import patch

        import keyring

        import stories

        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            self._setup_env(tmp)
            which_no_ffmpeg = lambda t: None if t == "ffmpeg" else f"/bin/{t}"  # noqa: E731
            ok, out = self._run_doctor(tmp, which=which_no_ffmpeg)
            self.assertFalse(ok)
            self.assertIn("[FALTA]  Processador de vídeo", out)

            buf = io.StringIO()
            with (
                patch.object(stories, "ROOT", tmp),
                patch.object(stories, "VIDEO_DIR", tmp / "cache"),
                patch.object(stories, "STATE_DIR", tmp / "state"),
                patch.object(stories, "SESSION_PATH", tmp / "state" / "session.json"),
                patch.object(stories, "DB_PATH", tmp / "state" / "stories.sqlite3"),
                patch.object(stories.os, "name", "nt"),
                patch.object(stories.shutil, "which", which_no_ffmpeg),
                patch.object(keyring, "get_password", return_value="segredo"),
                patch.object(sys, "argv", ["stories.py", "doctor"]),
                contextlib.redirect_stdout(buf),
                self.assertRaises(SystemExit) as ctx,
            ):
                stories.main()
            self.assertEqual(ctx.exception.code, 2)

    def test_non_windows_fails_doctor_without_changing_health_service(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            self._setup_env(tmp)
            ok, out = self._run_doctor(tmp, os_name="posix")
            self.assertFalse(ok)
            self.assertIn(
                "[FALTA]  Windows (necessário para o ambiente de produção)", out
            )
            svc_ids = {
                r.id
                for r in _svc(
                    tmp, vault={("InstagramStoriesPessoal", "conta_demo"): "x"}
                ).offline()
            }
            self.assertNotIn("os_windows", svc_ids)

    def test_stories_and_health_import_without_pyside6(self):
        repo_root = str(Path(__file__).resolve().parents[1])
        code = (
            "import sys; "
            f"sys.path.insert(0, {repo_root!r}); "
            "import stories, stories_app.health; "
            "assert not any(m == 'PySide6' or m.startswith('PySide6.') for m in sys.modules)"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True, check=False
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)


class SettingsUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def test_tabs_save_validate_and_diagnose(self):
        from unittest.mock import patch

        from PySide6.QtWidgets import QMessageBox

        from stories_app.ui.config_tab import ConfigTab
        from stories_app.ui.diagnostics_tab import DiagnosticsTab

        with tempfile.TemporaryDirectory() as d:
            svc = _svc(Path(d))
            cfg, diag = ConfigTab(svc), DiagnosticsTab(svc)
            self.addCleanup(cfg.wait)
            self.addCleanup(diag.wait)
            cfg.wait()
            self.app.processEvents()
            cfg.ed_user.setText("conta_demo")
            cfg.ed_time.setText("99:99")
            cfg._save()
            self.assertIn("HH:MM", cfg.lbl_time_error.text())
            self.assertFalse(cfg.lbl_time_error.isHidden())
            self.assertEqual(cfg.ed_time.property("invalid"), "true")
            self.assertEqual(cfg.lbl_error.text(), "")
            self.assertFalse((Path(d) / ".env").exists())
            cfg.ed_time.setText("07:45")
            cfg.chk_drive.setChecked(False)
            with patch.object(QMessageBox, "information"):
                cfg._save()
                cfg.wait()
                self.app.processEvents()
            self.assertEqual(svc.settings()["POST_TIME"], "07:45")
            cfg.ed_pwd.setText("senha-ficticia")
            cfg._save()
            cfg.wait()
            self.app.processEvents()
            self.assertTrue(svc.has_password())
            self.assertEqual(cfg.ed_pwd.text(), "")
            levels = []
            diag.finished.connect(levels.append)
            diag.run_all()
            diag.wait()
            self.app.processEvents()
            self.assertEqual(len(levels), 1)
            self.assertTrue(diag.results)
            self.assertIn(levels[0], ("ok", "warn", "fail"))

    def test_dir_cache_check_includes_resolved_video_dir_and_health_package_caps(self):
        with tempfile.TemporaryDirectory() as d:
            svc = _svc(Path(d))
            results = {r.id: r for r in svc.offline(include_schedule=False)}
            self.assertIn("dir_cache", results)
            self.assertIn(str(svc.video_dir), results["dir_cache"].detail)
        health_dir = Path(health.__file__).resolve().parent
        for py in health_dir.glob("*.py"):
            src = py.read_text(encoding="utf-8")
            self.assertNotIn("PySide6", src)
            self.assertLessEqual(len(src.splitlines()), 350, f"{py.name} > 350 lines")


if __name__ == "__main__":
    unittest.main()


class FrozenDefaultCommandTests(unittest.TestCase):
    def _run(self, argv):
        from unittest.mock import patch

        import stories

        calls = []
        with (
            patch.object(sys, "argv", argv),
            patch.object(sys, "frozen", True, create=True),
            patch("stories_app.ui.app.run_gui", lambda **kw: calls.append(kw) or 0),
            self.assertRaises(SystemExit) as ctx,
        ):
            stories.main()
        return ctx.exception.code, calls

    def test_demo_and_minimized_open_gui_without_subcommand(self):
        self.assertEqual(
            self._run(["StoriesPessoal.exe", "--demo"]),
            (0, [{"minimized": False, "demo": True}]),
        )
        self.assertEqual(
            self._run(["StoriesPessoal.exe", "--minimized"]),
            (0, [{"minimized": True, "demo": False}]),
        )
        self.assertEqual(
            self._run(["StoriesPessoal.exe"]),
            (0, [{"minimized": False, "demo": False}]),
        )


class ToolsTests(unittest.TestCase):
    def test_install_uses_winget_and_reports_found(self):
        from stories_app import tools

        calls = []
        state = {"installed": False}

        def run(cmd, **k):
            calls.append(cmd)
            state["installed"] = True
            return subprocess.CompletedProcess(cmd, 0, "ok", "")

        which = lambda t: "/bin/" + t if t == "winget" or state["installed"] else None  # noqa: E731
        ok, msg = tools.install("ffprobe", run=run, which=which)
        self.assertTrue(ok, msg)
        self.assertEqual(calls[0][:4], ["winget", "install", "--id", "Gyan.FFmpeg"])

    def test_install_without_winget_fails_with_reason(self):
        from stories_app import tools

        ok, msg = tools.install(
            "rclone",
            run=lambda *a, **k: self.fail("não deveria rodar"),
            which=lambda t: None,
        )
        self.assertFalse(ok)
        self.assertIn("winget", msg)

    def test_install_ran_but_tool_still_missing(self):
        from stories_app import tools

        which = lambda t: "/bin/winget" if t == "winget" else None  # noqa: E731
        ok, msg = tools.install(
            "rclone",
            run=lambda cmd, **k: subprocess.CompletedProcess(cmd, 1, "", "erro"),
            which=which,
        )
        self.assertFalse(ok)
        self.assertIn("código 1", msg)

    def test_remote_name_and_connect_creates_readonly_remote(self):
        from stories_app import tools

        self.assertEqual(tools.remote_name("gdrive,root_folder_id=abc:/"), "gdrive")
        self.assertEqual(tools.remote_name("meudrive:Pasta/X"), "meudrive")
        calls = []

        def run(cmd, **k):
            calls.append(cmd)
            return subprocess.CompletedProcess(
                cmd, 0, "" if cmd[1] == "listremotes" else "ok", ""
            )

        ok, _ = tools.connect_drive("gdrive:Pasta", run=run)
        self.assertTrue(ok)
        self.assertEqual(
            calls[1],
            ["rclone", "config", "create", "gdrive", "drive", "scope=drive.readonly"],
        )

    def test_connect_reconnects_existing_remote(self):
        from stories_app import tools

        calls = []

        def run(cmd, **k):
            calls.append(cmd)
            return subprocess.CompletedProcess(
                cmd, 0, "gdrive:\n" if cmd[1] == "listremotes" else "", ""
            )

        tools.connect_drive("gdrive:Pasta", run=run)
        self.assertEqual(calls[1][:4], ["rclone", "config", "reconnect", "gdrive:"])

    def test_refresh_path_adds_existing_dirs_once(self):
        from stories_app import tools

        with (
            tempfile.TemporaryDirectory() as d,
            unittest.mock.patch.dict(os.environ, {"PATH": ""}),
        ):
            (Path(d) / "tools").mkdir()
            added = tools.refresh_path(Path(d))
            self.assertIn(str(Path(d) / "tools"), added)
            self.assertNotIn(str(Path(d) / "tools"), tools.refresh_path(Path(d)))


class ScheduledResultNotificationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(
            tmp.cleanup
        )  # roda depois de fechar o banco (cleanups em ordem inversa)
        self.d = tmp.name

    def _tracker(self, d):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        import stories
        from stories_app.engine import Clock, IncidentTracker

        conn = stories.database(Path(d) / "db.sqlite3")
        self.addCleanup(conn.close)
        clock = Clock(
            now_fn=lambda: datetime(
                2026, 12, 6, 10, 31, tzinfo=ZoneInfo("America/Sao_Paulo")
            )
        )
        return IncidentTracker(conn, clock=clock)

    @staticmethod
    def _snap(status, origin="scheduled", day="2026-12-06", block=None):
        item = {
            "id": 7,
            "status": status,
            "origin": origin,
            "effective_day": day,
            "local_day": day,
            "observed_hhmm": "10:30",
            "filename": "segredo.mp4",
            "error_code": None,
        }
        return {
            "history": {"items": [item]},
            "blocking_reason": block,
            "cycle": {"id": 1},
        }

    def test_scheduled_success_notifies_once_without_filename(self):
        d = self.d
        t = self._tracker(d)
        n = t.pending_notification(self._snap("posted"))
        self.assertEqual(n["kind"], "scheduled_posted")
        self.assertIn("10:30", n["body"])
        self.assertNotIn("segredo", n["body"])
        self.assertIsNone(t.pending_notification(self._snap("posted")))

    def test_scheduled_failure_notifies(self):
        d = self.d
        self.assertEqual(
            self._tracker(d).pending_notification(self._snap("failed"))["kind"],
            "scheduled_failed",
        )

    def test_manual_or_old_posts_do_not_notify(self):
        d = self.d
        t = self._tracker(d)
        self.assertIsNone(t.pending_notification(self._snap("posted", origin="manual")))
        self.assertIsNone(
            t.pending_notification(self._snap("posted", day="2026-12-05"))
        )

    def test_success_still_shown_after_empty_queue_notice(self):
        d = self.d
        t = self._tracker(d)
        snap = self._snap("posted", block={"code": "empty_queue"})
        self.assertEqual(t.pending_notification(snap)["kind"], "empty_queue")
        self.assertEqual(t.pending_notification(snap)["kind"], "scheduled_posted")
        self.assertIsNone(t.pending_notification(snap))


class ParallelDiagnosticsTests(unittest.TestCase):
    def test_password_missing_fix_references_unified_save_button(self):
        with tempfile.TemporaryDirectory() as d:
            svc = _svc(Path(d))
            svc.save(
                {
                    "IG_USERNAME": "conta_demo",
                    "DRIVE_ENABLED": "false",
                    "DRIVE_REMOTE": "",
                    "POST_TIME": "09:00",
                    "TIMEZONE": "America/Sao_Paulo",
                }
            )
            by_id = {c.id: c for c in svc.offline()}
            self.assertEqual(by_id["password"].status, health.FAIL)
            self.assertIn("Salvar configuração", by_id["password"].fix)
            self.assertNotIn("Guardar senha no Windows", by_id["password"].fix)

    def test_run_all_executes_checks_concurrently_and_preserves_order(self):
        import threading
        import time

        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            vdir = tmp / "cache"
            vdir.mkdir(parents=True, exist_ok=True)
            (vdir / "a.mp4").write_bytes(b"00")
            svc = _svc(tmp)
            svc.save(
                {
                    "IG_USERNAME": "conta_demo",
                    "DRIVE_ENABLED": "true",
                    "DRIVE_REMOTE": "gdrive:stories",
                    "POST_TIME": "09:00",
                    "TIMEZONE": "America/Sao_Paulo",
                }
            )
            svc.save_password("segredo", username="conta_demo")

            delay = 0.08
            lock = threading.Lock()
            active_now = 0
            max_concurrent = 0

            def _track_work(fn):
                nonlocal active_now, max_concurrent
                with lock:
                    active_now += 1
                    max_concurrent = max(max_concurrent, active_now)
                try:
                    time.sleep(delay)
                    return fn()
                finally:
                    with lock:
                        active_now -= 1

            def fake_run(cmd, **_kw):
                import subprocess

                return _track_work(
                    lambda: subprocess.CompletedProcess(cmd, 0, "ok", "")
                )

            def fake_sched():
                return _track_work(
                    lambda: {
                        "supported": True,
                        "exists": True,
                        "enabled": True,
                        "last_result": 0,
                    }
                )

            def fake_db_check(db_path, *, deep=False):
                return _track_work(
                    lambda: health.CheckResult(
                        "db", "Histórico local", health.OK, "OK", ""
                    )
                )

            svc.runner = fake_run
            svc.schedule_inspector = fake_sched
            with unittest.mock.patch.object(
                health, "_db_check", side_effect=fake_db_check
            ):
                t0 = time.perf_counter()
                results = svc.run_all()
                elapsed = time.perf_counter() - t0

            ids = [c.id for c in results]
            # Deterministic order: offline checks followed by active checks + deep db
            self.assertEqual(
                ids,
                [
                    "env",
                    "ig_username",
                    "post_time",
                    "timezone",
                    "drive_remote",
                    "bin_ffmpeg",
                    "bin_ffprobe",
                    "bin_rclone",
                    "deps",
                    "dir_cache",
                    "dir_state",
                    "password",
                    "session",
                    "db",
                    "media",
                    "schedule",
                    "run_ffmpeg",
                    "run_ffprobe",
                    "probe_sample",
                    "drive_list",
                    "db",
                ],
            )
            # Concurrent overlap across the independent I/O checks
            self.assertGreaterEqual(max_concurrent, 3)
            # 6+ delayed checks serially would take >= 6 * delay (0.48s); parallel completes much faster
            self.assertLess(elapsed, delay * 5)
