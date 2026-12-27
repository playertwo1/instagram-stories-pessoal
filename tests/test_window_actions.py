"""Testes unitários dedicados para os mixins de ações do MainWindow."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtWidgets import QApplication, QMessageBox

from stories_app.framing import FramedCopyResult
from stories_app.ui import actions as actions_mod
from stories_app.ui.actions import WindowActionsMixin


class _FakeBanners:
    def __init__(self) -> None:
        self.feedback: list[tuple[str, str]] = []
        self.errors: list[tuple[str, dict]] = []
        self.action_error_banner = MagicMock()

    def show_feedback(self, message: str, tone: str = "success") -> None:
        self.feedback.append((message, tone))

    def show_action_error(self, message: str, **kwargs: object) -> None:
        self.errors.append((message, dict(kwargs)))


class _FakeHost(WindowActionsMixin):
    def __init__(self, work_dir: Path, thumb_dir: Path) -> None:
        self.backend = SimpleNamespace(
            is_demo=False,
            work_dir=work_dir,
            thumb_dir=thumb_dir,
            video_dir=work_dir / "videos",
            open_video_fn=MagicMock(),
            load_framed_thumb=MagicMock(return_value=str(thumb_dir / "framed.jpg")),
            last_framed_thumb_error=None,
            protected_framed_hashes=MagicMock(return_value=set()),
        )
        self.snapshot: dict = {}
        self.current_thumb = None
        self.framed_thumb = None
        self._current_thumb_key = None
        self._framed_thumb_key = None
        self._current_thumb_error = None
        self._framed_thumb_error = None
        self.active_framed_copy: FramedCopyResult | None = None
        self._framing_busy = False
        self._busy_flag = False
        self.banners = _FakeBanners()
        self.next_tab = MagicMock()
        self.next_tab.load_cached_pixmap_with_error.return_value = (None, None, None)
        self.config_tab = MagicMock()
        self.diag_tab = MagicMock()
        self.footer = MagicMock()
        self.ui_controller = MagicMock()
        self._worker_pool = MagicMock()
        self.refresh_calls = 0
        self.framed_thumb_loads: list[FramedCopyResult] = []
        self.next_tab_updates = 0
        self._worker_pool.start.side_effect = lambda w: w.run()

    @property
    def _busy(self) -> bool:
        return self._busy_flag

    def refresh_snapshot(self) -> int:
        self.refresh_calls += 1
        return self.refresh_calls

    def show_tab(self, _name: str) -> None:
        return None

    def _update_next_tab(self, _snap: dict) -> None:
        self.next_tab_updates += 1

    def _set_busy(
        self, busy: bool, _status_text: str | None = None, **_kwargs: object
    ) -> bool:
        self._busy_flag = busy
        return True

    def _start_framed_thumb_load(self, result: FramedCopyResult) -> None:
        self.framed_thumb_loads.append(result)


class WindowActionsMixinTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.work_dir = root / "work"
        self.thumb_dir = root / "thumbs"
        self.work_dir.mkdir()
        self.thumb_dir.mkdir()
        self.host = _FakeHost(self.work_dir, self.thumb_dir)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_empty_candidate_actions_emit_defensive_attention_feedback(self) -> None:
        self.host._open_local_video()
        self.host._open_framing_dialog()
        self.host._open_publish_confirmation()
        self.assertEqual(len(self.host.banners.feedback), 3)
        for msg, tone in self.host.banners.feedback:
            self.assertEqual(tone, "attention")
            self.assertTrue(msg)

    def test_open_local_video_opens_candidate_path(self) -> None:
        video = self.work_dir / "clip.mp4"
        video.write_bytes(b"mp4")
        self.host.snapshot = {"next_candidate": {"path": str(video)}}
        self.host._open_local_video()
        self.host.backend.open_video_fn.assert_called_once_with(video)

    def test_retry_preview_unlinks_corrupt_original_thumb_before_refresh(self) -> None:
        sha = "a" * 64
        corrupt = self.thumb_dir / f"{sha[:16]}.jpg"
        corrupt.write_bytes(b"")
        self.host.snapshot = {
            "next_candidate": {"sha256": sha, "path": str(self.work_dir / "v.mp4")}
        }
        self.host._retry_preview()
        self.assertFalse(corrupt.exists())
        self.assertEqual(self.host.refresh_calls, 1)

    def test_retry_preview_unlinks_corrupt_framed_thumb_before_reload(self) -> None:
        copy_sha = "b" * 64
        copy_path = self.work_dir / "framed.mp4"
        copy_path.write_bytes(b"mp4")
        corrupt = self.thumb_dir / f"framed_{copy_sha[:16]}.jpg"
        corrupt.write_bytes(b"bad-jpeg")
        self.host.active_framed_copy = FramedCopyResult(
            original_sha256="a" * 64,
            copy_path=copy_path,
            copy_sha256=copy_sha,
            mode="fit",
            offset=0.0,
            width=1080,
            height=1920,
            duration=10.0,
            has_audio=True,
        )
        self.host._retry_preview()
        self.assertFalse(corrupt.exists())
        self.host.backend.load_framed_thumb.assert_called_once_with(
            self.host.active_framed_copy
        )

    def test_discard_framed_copy_clears_state_and_invokes_cleanup(self) -> None:
        copy_path = self.work_dir / "framed.mp4"
        copy_path.write_bytes(b"mp4")
        self.host.snapshot = {"next_candidate": {"sha256": "a" * 64}}
        self.host.active_framed_copy = FramedCopyResult(
            original_sha256="a" * 64,
            copy_path=copy_path,
            copy_sha256="b" * 64,
            mode="fit",
            offset=0.0,
            width=1080,
            height=1920,
            duration=10.0,
            has_audio=True,
        )

        class _FakeMsgBox:
            Icon = QMessageBox.Icon
            ButtonRole = QMessageBox.ButtonRole

            def __init__(self, _parent=None) -> None:
                self._buttons: list[object] = []

            def setWindowTitle(self, _t: str) -> None:
                return None

            def setIcon(self, _i: object) -> None:
                return None

            def setText(self, _t: str) -> None:
                return None

            def setInformativeText(self, _t: str) -> None:
                return None

            def addButton(self, text: str, _role: object) -> object:
                btn = object()
                self._buttons.append((text, btn))
                return btn

            def setDefaultButton(self, _b: object) -> None:
                return None

            def setEscapeButton(self, _b: object) -> None:
                return None

            def exec(self) -> int:
                return 0

            def clickedButton(self) -> object:
                return self._buttons[-1][1]

        with (
            patch("stories_app.ui.app.QMessageBox", _FakeMsgBox),
            patch.object(actions_mod, "cleanup_abandoned_copies") as cleanup_mock,
        ):
            self.host._discard_framed_copy()
        self.assertIsNone(self.host.active_framed_copy)
        self.assertIsNone(self.host.framed_thumb)
        self.assertEqual(self.host.next_tab_updates, 1)
        self.assertEqual(cleanup_mock.call_count, 1)
        self.host.ui_controller.notify_feedback.assert_called_once()


if __name__ == "__main__":
    unittest.main()
