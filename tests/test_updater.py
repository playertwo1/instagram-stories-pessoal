"""Atualização automática: consulta, download verificado, instalador e painel."""

from __future__ import annotations

import hashlib
import io
import json
import os
import tempfile
import unittest
import urllib.error
from dataclasses import replace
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
        with patch.object(
            updater, "check_for_update", side_effect=UpdateError("falhou")
        ):
            self.updates.check()
            pump_until(lambda: not self.updates._checking)
            self.assertFalse(self.updates.bar.isVisible())

            self.updates.check(manual=True)
            pump_until(lambda: not self.updates._checking)
            self.assertTrue(self.updates.bar.isVisible())
            self.assertEqual(self.updates.bar.state, "error")
            self.assertIn("falhou", self.updates.bar.label.text())
            self.assertTrue(self.updates.bar.btn_retry.isVisible())
            self.assertTrue(self.updates.bar.btn_manual.isVisible())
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

    def test_newer_release_discards_previously_downloaded_installer(self) -> None:
        self._find()
        old = self.dir / NAME
        old.write_bytes(PAYLOAD)
        self.updates._downloaded_path = old
        self.updates._on_checked(INFO)
        self.assertEqual(self.updates._downloaded_path, old)

        newer = replace(INFO, version="v9.1.0", sha256="0" * 64)
        self.updates._on_checked(newer)
        self.assertIsNone(self.updates._downloaded_path)
        self.assertEqual(self.updates.available, newer)

    def test_install_blocked_by_running_engine_or_unsaved_config(self) -> None:
        self._find()
        with patch.object(updater, "download_installer") as download:
            with FileLock(str(self.updates.lock_path)):
                self.updates.install()
                pump_until(lambda: self.updates._download_worker is None)
                self.assertEqual(self.updates.bar.state, "error")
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
            pump_until(lambda: launch.called and not self.updates._launching)
            self.app.processEvents()
            quit_.assert_not_called()
        self.assertEqual(self.updates.bar.state, "error")
        self.assertTrue(self.updates.bar.btn_retry.isVisible())
        self.assertTrue(self.updates.bar.btn_install.isEnabled())

    def test_lock_check_and_launch_run_off_gui_thread_and_tabs_stay_unlocked(
        self,
    ) -> None:
        import threading

        gui_tid = threading.get_ident()
        lock_tids: list[int] = []
        launch_tids: list[int] = []
        download_started = threading.Event()
        release_download = threading.Event()
        target = self.dir / NAME
        target.write_bytes(PAYLOAD)

        def spy_idle(path: Path) -> bool:
            lock_tids.append(threading.get_ident())
            return True

        def slow_download(info, *, cancelled=lambda: False, on_progress=None):
            if on_progress is not None:
                on_progress(len(PAYLOAD) // 2, len(PAYLOAD))
            download_started.set()
            release_download.wait(timeout=5)
            if on_progress is not None:
                on_progress(len(PAYLOAD), len(PAYLOAD))
            return target

        def spy_launch(path, info, app_dir):
            launch_tids.append(threading.get_ident())

        self._find()
        with (
            patch.object(updater, "engine_is_idle", side_effect=spy_idle),
            patch.object(updater, "download_installer", side_effect=slow_download),
            patch.object(updater, "launch_installer", side_effect=spy_launch),
            patch.object(self.win, "request_quit") as quit_,
        ):
            self.updates.install()
            self.assertTrue(download_started.wait(timeout=3))
            self.app.processEvents()
            # MainWindow tabs remain unlocked during download
            self.assertTrue(self.win.tabs.isEnabled())
            self.assertEqual(self.updates.bar.state, "downloading")
            self.assertGreaterEqual(self.updates.bar.progress.value(), 50)
            release_download.set()
            pump_until(lambda: quit_.called)

        self.assertGreaterEqual(len(lock_tids), 2)
        self.assertTrue(all(tid != gui_tid for tid in lock_tids))
        self.assertEqual(len(launch_tids), 1)
        self.assertNotEqual(launch_tids[0], gui_tid)

    def test_cancel_download_returns_to_available_state(self) -> None:
        import threading

        started = threading.Event()

        def cancellable_download(info, *, cancelled=lambda: False, on_progress=None):
            started.set()
            while not cancelled():
                threading.Event().wait(0.02)
            raise UpdateError("Atualização cancelada.")

        self._find()
        with patch.object(
            updater, "download_installer", side_effect=cancellable_download
        ):
            self.updates.install()
            self.assertTrue(started.wait(timeout=3))
            self.app.processEvents()
            self.updates.bar.btn_cancel.click()
            pump_until(lambda: self.updates._download_worker is None)
            self.app.processEvents()
        self.assertEqual(self.updates.bar.state, "available")
        self.assertTrue(self.updates.bar.isVisible())

    def test_ready_to_install_preserves_cached_installer_when_engine_busy_post_download(
        self,
    ) -> None:
        target = self.dir / NAME
        target.write_bytes(PAYLOAD)
        idle_results = iter([True, False, True])

        self._find()
        with (
            patch.object(
                updater, "engine_is_idle", side_effect=lambda _p: next(idle_results)
            ),
            patch.object(updater, "download_installer", return_value=target) as dl_mock,
            patch.object(updater, "launch_installer") as launch_mock,
            patch.object(self.win, "request_quit") as quit_,
        ):
            self.updates.install()
            pump_until(lambda: self.updates.bar.state == "ready_to_install")
            self.assertEqual(dl_mock.call_count, 1)
            launch_mock.assert_not_called()
            # Clicking "Instalar agora" reuses cached installer without re-downloading
            self.updates.bar.btn_install.click()
            pump_until(lambda: quit_.called)
            self.assertEqual(dl_mock.call_count, 1)
            launch_mock.assert_called_once_with(target, INFO, self.updates.app_dir)

    def test_handoff_failure_marker_shows_persistent_recovery_on_startup(self) -> None:
        state_dir = self.win.backend.lock_path.parent
        target = self.dir / NAME
        target.write_bytes(PAYLOAD)
        updater.write_handoff_state(state_dir, INFO, target)
        (state_dir / updater.HANDOFF_FAILED_MARKER).write_text(
            "failed", encoding="utf-8"
        )
        self.updates._check_handoff_failure()
        self.assertFalse((state_dir / updater.HANDOFF_FAILED_MARKER).exists())
        self.assertTrue(self.updates.bar.isVisible())
        self.assertEqual(self.updates.bar.state, "error")
        self.assertEqual(self.updates.bar.btn_retry.text(), "Tentar instalar agora")
        self.assertTrue(self.updates.bar.btn_manual.isVisible())

    def test_footer_version_pill_and_config_tab_bidirectional_sync(self) -> None:
        self.assertEqual(self.win.footer.lbl_version.text(), updater.current_version())
        self.assertFalse(self.win.footer.btn_update_pill.isVisible())

        # Demo mode hides update action controls in ConfigTab but keeps version label
        if self.win.backend.is_demo:
            self.assertTrue(
                self.win.config_tab.lbl_app_version.isVisibleTo(self.win.config_tab)
            )
            self.assertFalse(
                self.win.config_tab.btn_check_updates.isVisibleTo(self.win.config_tab)
            )
            self.assertFalse(
                self.win.config_tab.chk_auto_updates.isVisibleTo(self.win.config_tab)
            )

        # Dismissing UpdateBar surfaces clickable footer recovery pill
        self._find()
        self.assertTrue(self.updates.bar.isVisible())
        self.assertFalse(self.win.footer.btn_update_pill.isVisible())
        self.updates.bar.btn_later.click()
        self.assertFalse(self.updates.bar.isVisible())
        self.assertTrue(self.win.footer.btn_update_pill.isVisible())
        self.assertIn("v9.0.0", self.win.footer.btn_update_pill.text())

        # Clicking footer pill restores UpdateBar
        self.win.footer.btn_update_pill.click()
        self.assertTrue(self.updates.bar.isVisible())
        self.assertFalse(self.win.footer.btn_update_pill.isVisible())

        # Non-demo window: toggling chk_auto_updates persists immediately without dirtying ConfigTab
        non_demo_backend = make_test_backend(base_dir=self.dir / "prod")
        non_demo_backend.is_demo = False
        win2 = MainWindow(non_demo_backend, tray_available=False)
        self.addCleanup(win2.close)
        self.addCleanup(lambda: win2.shutdown_workers(wait_for_completion=True))
        win2.show()
        pump_until(lambda: bool(win2.snapshot))
        win2.config_tab.wait()
        self.app.processEvents()
        self.assertTrue(win2.config_tab.btn_check_updates.isVisibleTo(win2.config_tab))
        self.assertTrue(win2.config_tab.chk_auto_updates.isVisibleTo(win2.config_tab))
        self.assertFalse(win2.config_tab.has_unsaved_changes())
        win2.config_tab.chk_auto_updates.setChecked(False)
        self.assertFalse(win2.updates.prefs.auto_check)
        self.assertFalse(win2.config_tab.has_unsaved_changes())
        win2.updates.set_auto_check(True)
        self.assertTrue(win2.config_tab.chk_auto_updates.isChecked())


if __name__ == "__main__":
    unittest.main()
