"""Atualização automática: consulta, download verificado, instalador e painel."""

from __future__ import annotations

import hashlib
import io
import json
import os
import tempfile
import unittest
import urllib.error
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from _ui_helpers import make_test_backend, pump_until
from filelock import FileLock
from PySide6.QtWidgets import QApplication

from stories_app import updater
from stories_app.ui.app import MainWindow
from stories_app.updater import UpdateError, UpdateInfo, UpdatePreferences

PAYLOAD = b"instalador" * 1000
DIGEST = hashlib.sha256(PAYLOAD).hexdigest()
NAME = "StoriesPessoal-Setup-v9.0.0.exe"
BASE = updater.DOWNLOAD_PREFIX + "v9.0.0/"
INFO = UpdateInfo("v9.0.0", NAME, BASE + NAME, len(PAYLOAD), DIGEST)


def _release(**changes: object) -> dict:
    data = {
        "tag_name": "v9.0.0",
        "draft": False,
        "prerelease": False,
        "assets": [
            {
                "name": NAME,
                "browser_download_url": BASE + NAME,
                "size": len(PAYLOAD),
                "digest": f"sha256:{DIGEST}",
            },
            {
                "name": "SHA256SUMS.txt",
                "browser_download_url": BASE + "SHA256SUMS.txt",
                "size": 90,
            },
        ],
    }
    data.update(changes)
    return data


def _opener(release: dict, sums: str = f"{DIGEST}  {NAME}\n", payload: bytes = PAYLOAD):
    def open_(request, timeout):
        url = request.full_url
        if url == updater.LATEST_API_URL:
            return io.BytesIO(json.dumps(release).encode())
        return io.BytesIO(sums.encode() if url.endswith(".txt") else payload)

    return open_


class CheckTests(unittest.TestCase):
    def test_versions(self) -> None:
        self.assertEqual(updater.parse_version("v2.10.0"), (2, 10, 0))
        for bad in ("dev", "v2.2.2-3-gabc", "v2.3.0-rc1", "v2.3", ""):
            self.assertIsNone(updater.parse_version(bad))

    def test_source_run_reports_dev_and_never_updates(self) -> None:
        self.assertEqual(updater.current_version(), "dev")
        self.assertFalse(updater.can_self_update())

    def test_finds_newer_release(self) -> None:
        self.assertEqual(
            updater.check_for_update("v2.10.0", opener=_opener(_release())), INFO
        )

    def test_ignores_same_older_prerelease_and_incomplete(self) -> None:
        cases = [
            ("v9.0.0", _release()),
            ("v10.0.0", _release()),
            ("dev", _release()),
            ("v1.0.0", _release(prerelease=True)),
            ("v1.0.0", _release(draft=True)),
            ("v1.0.0", _release(assets=[])),
            ("v1.0.0", _release(assets=_release()["assets"][:1])),
        ]
        for installed, release in cases:
            with self.subTest(installed=installed, release=release):
                self.assertIsNone(
                    updater.check_for_update(installed, opener=_opener(release))
                )

    def test_rejects_foreign_url_and_bad_checksums(self) -> None:
        foreign = _release()
        foreign["assets"][0]["browser_download_url"] = "https://example.com/" + NAME
        cases = [
            _opener(foreign),
            _opener(_release(), sums=""),
            _opener(_release(), sums=f"xyz  {NAME}\n"),
            _opener(_release(), sums=f"{'0' * 64}  {NAME}\n"),
            _opener({"message": "sem release"}),
        ]
        for opener in cases:
            with self.subTest(), self.assertRaises(UpdateError):
                updater.check_for_update("v1.0.0", opener=opener)

    def test_network_errors_become_friendly(self) -> None:
        def fail(exc):
            def open_(request, timeout):
                raise exc

            return open_

        limited = urllib.error.HTTPError("u", 403, "x", None, None)  # type: ignore[arg-type]
        with self.assertRaisesRegex(UpdateError, "limitou"):
            updater.check_for_update("v1.0.0", opener=fail(limited))
        with self.assertRaisesRegex(UpdateError, "internet"):
            updater.check_for_update("v1.0.0", opener=fail(TimeoutError()))


class InstallTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def test_download_verifies_and_reuses(self) -> None:
        path = updater.download_installer(INFO, self.dir, opener=_opener(_release()))
        self.assertEqual(path.read_bytes(), PAYLOAD)

        def no_network(request, timeout):
            raise AssertionError("não deveria baixar de novo")

        self.assertEqual(
            updater.download_installer(INFO, self.dir, opener=no_network), path
        )

    def test_download_discards_tampered_truncated_and_oversized(self) -> None:
        for payload in (b"x" * len(PAYLOAD), PAYLOAD[:-1], PAYLOAD + b"x"):
            with self.subTest(size=len(payload)), self.assertRaises(UpdateError):
                updater.download_installer(
                    INFO, self.dir, opener=_opener(_release(), payload=payload)
                )
            self.assertEqual(list(self.dir.iterdir()), [])

    def test_download_cancelled_leaves_nothing(self) -> None:
        with self.assertRaisesRegex(UpdateError, "cancelada"):
            updater.download_installer(
                INFO, self.dir, opener=_opener(_release()), cancelled=lambda: True
            )
        self.assertEqual(list(self.dir.iterdir()), [])

    def test_launch_checks_hash_and_cleans_environment(self) -> None:
        installer = self.dir / NAME
        installer.write_bytes(PAYLOAD)
        calls: list = []
        with patch.dict(os.environ, {"_PYI_ARCHIVE_FILE": "x", "_MEIPASS2": "y"}):
            updater.launch_installer(
                installer,
                INFO,
                Path("C:/Meus Apps/Stories"),
                popen=lambda cmd, **kw: calls.append((cmd, kw)),
            )
        cmd, kwargs = calls[0]
        self.assertEqual(cmd[0], str(installer))
        self.assertIn(f"/DIR={Path('C:/Meus Apps/Stories')}", cmd)
        self.assertIn("/RELAUNCH=1", cmd)
        self.assertEqual(kwargs["env"]["PYINSTALLER_RESET_ENVIRONMENT"], "1")
        self.assertFalse([k for k in kwargs["env"] if k.startswith(("_PYI", "_MEI"))])

        installer.write_bytes(b"trocado")
        with self.assertRaisesRegex(UpdateError, "alterado"):
            updater.launch_installer(
                installer, INFO, self.dir, popen=lambda *a, **k: self.fail("executou")
            )

    def test_engine_lock_is_respected(self) -> None:
        lock = self.dir / "process.lock"
        self.assertTrue(updater.engine_is_idle(lock))
        with FileLock(str(lock)):
            self.assertFalse(updater.engine_is_idle(lock))
        self.assertTrue(updater.engine_is_idle(lock))

    def test_preferences(self) -> None:
        path = self.dir / "state" / "update.json"
        now = datetime(2026, 12, 27, tzinfo=UTC)
        prefs = UpdatePreferences(path)
        self.assertTrue(prefs.is_due(now))
        prefs.mark_checked(now)
        again = UpdatePreferences(path)
        self.assertFalse(again.is_due(now + timedelta(hours=23)))
        self.assertTrue(again.is_due(now + timedelta(hours=24)))
        self.assertTrue(again.is_due(now - timedelta(days=1)), "relógio voltou")
        again.auto_check = False
        again.save()
        self.assertFalse(UpdatePreferences(path).is_due(now + timedelta(days=9)))
        path.write_text("[]", encoding="utf-8")
        self.assertTrue(UpdatePreferences(path).auto_check)


class UpdateUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.win = MainWindow(
            make_test_backend(base_dir=self.dir), tray_available=False
        )
        self.addCleanup(self._close)
        self.win.show()
        pump_until(lambda: bool(self.win.snapshot))
        self.updates = self.win.updates
        patcher = patch.object(updater, "can_self_update", return_value=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _close(self) -> None:
        self.win.shutdown_workers(wait_for_completion=True)
        self.win.close()
        self.app.processEvents()

    def _find(self) -> None:
        with patch.object(updater, "check_for_update", return_value=INFO):
            self.updates.check_if_due()
            pump_until(lambda: self.updates.available is not None)

    def test_automatic_check_shows_bar_once_a_day(self) -> None:
        self.assertFalse(self.updates.bar.isVisible())
        self._find()
        self.assertTrue(self.updates.bar.isVisible())
        self.assertIn("v9.0.0", self.updates.bar.label.text())
        self.assertFalse(self.updates.prefs.is_due())

    def test_automatic_failure_is_silent_and_manual_is_not(self) -> None:
        with (
            patch.object(
                updater, "check_for_update", side_effect=UpdateError("falhou")
            ),
            patch.object(self.updates, "_feedback") as feedback,
        ):
            self.updates.check()
            pump_until(lambda: not self.updates._checking)
            feedback.assert_not_called()
            self.updates.check(manual=True)
            pump_until(lambda: not self.updates._checking)
            feedback.assert_called_with("falhou", "attention")
        self.assertTrue(
            self.updates.prefs.is_due(), "falha não adia a próxima consulta"
        )

    def test_install_downloads_launches_and_quits(self) -> None:
        self._find()
        target = self.dir / NAME
        with (
            patch.object(updater, "download_installer", return_value=target),
            patch.object(updater, "launch_installer") as launch,
            patch.object(self.win, "request_quit") as quit_,
        ):
            self.updates.bar.btn_install.click()
            pump_until(lambda: quit_.called)
        launch.assert_called_once_with(target, INFO, self.updates.app_dir)

    def test_install_blocked_by_running_engine_or_unsaved_config(self) -> None:
        self._find()
        with patch.object(updater, "download_installer") as download:
            with FileLock(str(self.updates.lock_path)):
                self.updates.install()
            with patch.object(
                self.win.config_tab, "has_unsaved_changes", return_value=True
            ):
                self.updates.install()
            download.assert_not_called()

    def test_failed_launch_keeps_app_open(self) -> None:
        self._find()
        with (
            patch.object(updater, "download_installer", return_value=self.dir / NAME),
            patch.object(
                updater, "launch_installer", side_effect=UpdateError("bloqueado")
            ) as launch,
            patch.object(self.win, "request_quit") as quit_,
        ):
            self.updates.install()
            pump_until(lambda: launch.called)
            self.app.processEvents()
            quit_.assert_not_called()
        self.assertTrue(self.updates.bar.btn_install.isEnabled())


if __name__ == "__main__":
    unittest.main()
