"""Testes de fronteiras de módulos, extração de CLI/queries e ausência de imports reversos."""

from __future__ import annotations

import ast
import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import stories
from stories_app import cli
from stories_app.core.queries import (
    count_active_videos,
    database,
    ensure_cycle,
    list_cycle_items,
    list_recent_attempts,
)
from stories_app.core.sync import sync_files

REPO_ROOT = Path(__file__).resolve().parents[1]


class CliAndModuleBoundaryTests(unittest.TestCase):
    def test_zero_top_level_import_stories_inside_stories_app(self) -> None:
        offenders: list[str] = []
        for py_file in sorted((REPO_ROOT / "stories_app").rglob("*.py")):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in tree.body:
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name == "stories":
                            offenders.append(
                                f"{py_file.relative_to(REPO_ROOT)}:{node.lineno}"
                            )
                elif isinstance(node, ast.ImportFrom) and node.module == "stories":
                    offenders.append(f"{py_file.relative_to(REPO_ROOT)}:{node.lineno}")
        self.assertEqual(offenders, [], f"Imports reversos encontrados: {offenders}")

    def test_stories_py_is_thin_facade_under_260_lines(self) -> None:
        lines = (REPO_ROOT / "stories.py").read_text(encoding="utf-8").splitlines()
        self.assertLess(len(lines), 260, f"stories.py tem {len(lines)} linhas")
        for sym in (
            "ROOT",
            "VIDEO_DIR",
            "STATE_DIR",
            "WORK_DIR",
            "DRIVE_ENABLED",
            "DRIVE_REMOTE",
            "DB_PATH",
            "SESSION_PATH",
            "THUMB_PATH",
            "TIMEZONE",
            "POST_TIME",
            "_DEFAULT_SHA256_FILE",
            "_DEFAULT_MEDIA_PROBE",
            "current_runtime_config",
            "publish",
            "status",
            "resolve",
            "media_check",
            "doctor",
            "main",
        ):
            self.assertTrue(
                hasattr(stories, sym), f"Símbolo ausente em stories.py: {sym}"
            )

    def test_status_queries_and_cli_status_respect_stories_monkeypatches(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            vdir = tmp / "cache"
            vdir.mkdir()
            (vdir / "a.mp4").write_bytes(b"video-a")
            (vdir / "b.mp4").write_bytes(b"video-b")
            conn = database(tmp / "test.sqlite3")
            try:
                sync_files(conn, vdir)
                with conn:
                    cid = ensure_cycle(conn)
                self.assertIsNotNone(cid)
                assert cid is not None
                self.assertEqual(count_active_videos(conn), 2)
                items = list_cycle_items(conn, cid)
                self.assertEqual(len(items), 2)
                self.assertEqual({r["filename"] for r in items}, {"a.mp4", "b.mp4"})

                vid = conn.execute(
                    "SELECT id FROM videos WHERE filename='a.mp4'"
                ).fetchone()["id"]
                with conn:
                    conn.execute(
                        "INSERT INTO attempts(local_day, cycle_id, video_id, status, started_at, story_pk) "
                        "VALUES('2026-12-01', ?, ?, 'posted', '2026-12-01T12:00:00+00:00', 'pk-1')",
                        (cid, vid),
                    )
                recent = list_recent_attempts(conn, limit=5)
                self.assertEqual(len(recent), 1)
                self.assertEqual(recent[0]["story_pk"], "pk-1")

                buf = io.StringIO()
                with (
                    patch.object(stories, "VIDEO_DIR", vdir),
                    patch.object(stories, "POST_TIME", "11:30"),
                    redirect_stdout(buf),
                ):
                    cli.status(conn)
                out = buf.getvalue()
                self.assertIn(str(vdir), out)
                self.assertIn("Vídeos únicos ativos: 2", out)
                self.assertIn("Horário: 11:30", out)
                self.assertIn("pk-1", out)
            finally:
                conn.close()

    def test_cli_main_frozen_defaults_to_gui(self) -> None:
        called: list[tuple[bool, bool]] = []

        def fake_run_gui(*, minimized: bool = False, demo: bool = False) -> int:
            called.append((minimized, demo))
            return 0

        with (
            patch.object(sys, "frozen", True, create=True),
            patch.object(sys, "argv", ["StoriesPessoal.exe", "--demo"]),
            patch("stories_app.ui.app.run_gui", side_effect=fake_run_gui),
            self.assertRaises(SystemExit) as ctx,
        ):
            cli.main()
        self.assertEqual(ctx.exception.code, 0)
        self.assertEqual(called, [(False, True)])


if __name__ == "__main__":
    unittest.main()
