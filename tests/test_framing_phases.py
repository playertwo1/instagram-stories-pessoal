"""Testes unitários diretos para as 6 fases privadas de stories_app.framing."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from stories_app import framing
from stories_app.core.queries import sha256_file


class FramingPhasesTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.source = self.base / "orig.mp4"
        self.source.write_bytes(b"video-bytes")
        self.sha = sha256_file(self.source)
        self.out_dir = self.base / "framed"
        self.out_dir.mkdir()
        self.out_path = self.out_dir / "copy.mp4"
        self.out_path.write_bytes(b"framed-bytes")

    def test_preflight_source_success_and_errors(self) -> None:
        meta_ok = {"duration": 10.0, "width": 1280, "height": 720, "has_audio": True}
        with patch.object(framing, "inspect_media_file", return_value=meta_ok):
            fp, sha, meta, target = framing._preflight_source(
                self.source,
                self.out_dir,
                None,
                lambda _p: SimpleNamespace(free=200 * 1024 * 1024),
            )
        self.assertEqual(sha, self.sha)
        self.assertEqual(meta, meta_ok)
        self.assertEqual(target, self.out_dir)
        self.assertEqual(fp[0], len(b"video-bytes"))

        with self.assertRaisesRegex(RuntimeError, "não encontrado no cache"):
            framing._preflight_source(
                self.base / "missing.mp4", self.out_dir, None, None
            )

        with (
            patch.object(
                framing,
                "inspect_media_file",
                return_value={
                    "duration": 0,
                    "width": 0,
                    "height": 0,
                    "has_audio": False,
                },
            ),
            self.assertRaisesRegex(RuntimeError, "Não foi possível ler metadados"),
        ):
            framing._preflight_source(self.source, self.out_dir, self.sha, None)

        with (
            patch.object(
                framing,
                "inspect_media_file",
                return_value={
                    "duration": 75.0,
                    "width": 1080,
                    "height": 1920,
                    "has_audio": True,
                },
            ),
            self.assertRaisesRegex(RuntimeError, "Duração fora da faixa"),
        ):
            framing._preflight_source(self.source, self.out_dir, self.sha, None)

        with (
            patch.object(framing, "inspect_media_file", return_value=meta_ok),
            self.assertRaisesRegex(RuntimeError, "Espaço insuficiente"),
        ):
            framing._preflight_source(
                self.source,
                self.out_dir,
                self.sha,
                lambda _p: SimpleNamespace(free=1024),
            )

    def test_build_ffmpeg_command_audio_and_silent(self) -> None:
        cmd_audio = framing._build_ffmpeg_command(
            self.source, self.out_path, "fit", 0.0, has_audio=True
        )
        self.assertIn("-c:a", cmd_audio)
        self.assertIn("aac", cmd_audio)
        self.assertNotIn("-an", cmd_audio)
        self.assertEqual(cmd_audio[-1], str(self.out_path))

        cmd_silent = framing._build_ffmpeg_command(
            self.source, self.out_path, "fill", 0.5, has_audio=False
        )
        self.assertIn("-an", cmd_silent)
        self.assertNotIn("-c:a", cmd_silent)
        self.assertIn("crop=1080:1920", " ".join(cmd_silent))

    def test_run_ffmpeg_process_missing_binary(self) -> None:
        with (
            patch.object(framing.subprocess, "Popen", side_effect=FileNotFoundError),
            self.assertRaisesRegex(RuntimeError, "FFmpeg não encontrado"),
        ):
            framing._run_ffmpeg_process(
                ["ffmpeg"],
                self.out_path,
                duration_s=5.0,
                progress_cb=None,
                cancel_event=None,
                timeout=5.0,
            )

    def test_check_render_outcome_success_and_discards_on_errors(self) -> None:
        # Success leaves file intact
        framing._check_render_outcome(self.out_path, 0, False, False, "")
        self.assertTrue(self.out_path.is_file())

        # Cancelled discards file
        with self.assertRaisesRegex(RuntimeError, "cancelada pelo usuário"):
            framing._check_render_outcome(self.out_path, 0, True, False, "")
        self.assertFalse(self.out_path.exists())

        # Timed out discards file and includes stderr tail
        self.out_path.write_bytes(b"partial")
        with self.assertRaisesRegex(RuntimeError, "tempo limite.*ERR_TAIL"):
            framing._check_render_outcome(self.out_path, 1, False, True, "ERR_TAIL")
        self.assertFalse(self.out_path.exists())

        # Non-zero rc or empty output discards file
        self.out_path.write_bytes(b"")
        with self.assertRaisesRegex(
            RuntimeError, "Falha ao gerar cópia local: código 0"
        ):
            framing._check_render_outcome(self.out_path, 0, False, False, "")
        self.assertFalse(self.out_path.exists())

    def test_verify_source_unchanged_detects_missing_or_modified_source(self) -> None:
        st = self.source.stat()
        fp = (st.st_size, st.st_mtime_ns)
        # Unchanged passes
        framing._verify_source_unchanged(self.source, self.out_path, fp, self.sha)
        self.assertTrue(self.out_path.is_file())

        # Modified content discards output
        self.source.write_bytes(b"completely-different-video-bytes")
        with self.assertRaisesRegex(RuntimeError, "original mudou"):
            framing._verify_source_unchanged(self.source, self.out_path, fp, self.sha)
        self.assertFalse(self.out_path.exists())

        # Deleted source discards output
        self.out_path.write_bytes(b"framed")
        self.source.unlink()
        with self.assertRaisesRegex(RuntimeError, "original mudou"):
            framing._verify_source_unchanged(self.source, self.out_path, fp, self.sha)
        self.assertFalse(self.out_path.exists())

    def test_validate_framed_output_checks_issues_dimensions_and_audio(self) -> None:
        valid = {
            "width": 1080,
            "height": 1920,
            "duration": 5.0,
            "has_audio": True,
            "issues": [],
        }
        with patch.object(framing, "inspect_media_file", return_value=valid):
            res = framing._validate_framed_output(self.out_path, expected_audio=True)
        self.assertEqual(res, valid)
        self.assertTrue(self.out_path.is_file())

        # Issues present
        with (
            patch.object(
                framing,
                "inspect_media_file",
                return_value={**valid, "issues": ["codec inválido"]},
            ),
            self.assertRaisesRegex(
                RuntimeError, "reprovada na validação: codec inválido"
            ),
        ):
            framing._validate_framed_output(self.out_path, expected_audio=True)
        self.assertFalse(self.out_path.exists())

        # Wrong dimensions
        self.out_path.write_bytes(b"framed")
        with (
            patch.object(
                framing,
                "inspect_media_file",
                return_value={**valid, "width": 720, "height": 1280},
            ),
            self.assertRaisesRegex(
                RuntimeError, "Dimensões inesperadas na cópia: 720x1280"
            ),
        ):
            framing._validate_framed_output(self.out_path, expected_audio=True)
        self.assertFalse(self.out_path.exists())

        # Lost audio
        self.out_path.write_bytes(b"framed")
        with (
            patch.object(
                framing,
                "inspect_media_file",
                return_value={**valid, "has_audio": False},
            ),
            self.assertRaisesRegex(RuntimeError, "perdeu a faixa de áudio"),
        ):
            framing._validate_framed_output(self.out_path, expected_audio=True)
        self.assertFalse(self.out_path.exists())


if __name__ == "__main__":
    unittest.main()
