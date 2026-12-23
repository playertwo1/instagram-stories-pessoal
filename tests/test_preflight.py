import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import stories
from stories_app.engine import clear_media_inspect_cache, inspect_media_file


class PreflightTests(unittest.TestCase):
    def setUp(self):
        clear_media_inspect_cache()

    def test_video_h264_vertical_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "short.mp4"
            p.write_bytes(b"example")
            data = {
                "format": {"duration": "15.2", "size": str(2 * 1024 * 1024)},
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
            with patch.object(stories, "media_probe", return_value=data):
                self.assertEqual(stories.media_validate(p), [])

    def test_video_wrong_aspect_warns(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "wide.mp4"
            p.write_bytes(b"example")
            data = {
                "format": {"duration": "10.0", "size": "1000"},
                "streams": [
                    {
                        "codec_type": "video",
                        "codec_name": "h264",
                        "width": 1920,
                        "height": 1080,
                    }
                ],
            }
            with patch.object(stories, "media_probe", return_value=data):
                issues = stories.media_validate(p)
                self.assertTrue(any("9:16" in item for item in issues))

    def test_duration_over_60_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "long.mp4"
            p.write_bytes(b"example")
            data = {
                "format": {"duration": "61", "size": "1000"},
                "streams": [
                    {
                        "codec_type": "video",
                        "codec_name": "h264",
                        "width": 1080,
                        "height": 1920,
                    }
                ],
            }
            with patch.object(stories, "media_probe", return_value=data):
                issues = stories.media_validate(p)
                self.assertTrue(any("duração" in item for item in issues))

    def test_ffprobe_failure_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "broken.mp4"
            p.write_bytes(b"example")
            with patch.object(
                stories, "media_probe", side_effect=RuntimeError("arquivo danificado")
            ):
                self.assertEqual(stories.media_validate(p), ["arquivo danificado"])

    def test_media_validate_reuses_probe_data_without_spawning_probe(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "short.mp4"
            p.write_bytes(b"example")
            valid_data = {
                "format": {"duration": "15.2", "size": str(2 * 1024 * 1024)},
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
            wide_data = {
                "format": {"duration": "10.0", "size": "1000"},
                "streams": [
                    {
                        "codec_type": "video",
                        "codec_name": "h264",
                        "width": 1920,
                        "height": 1080,
                    }
                ],
            }
            with patch.object(
                stories,
                "media_probe",
                side_effect=AssertionError("media_probe should not be called"),
            ):
                self.assertEqual(stories.media_validate(p, probe_data=valid_data), [])
                issues = stories.media_validate(p, probe_data=wide_data)
                self.assertTrue(any("9:16" in item for item in issues))

    def test_inspect_media_file_probes_once_per_valid_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "vertical.mp4"
            p.write_bytes(b"example")
            data = {
                "format": {"duration": "12.5", "size": str(3 * 1024 * 1024)},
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
            with patch.object(stories, "media_probe", return_value=data) as probe_mock:
                result = inspect_media_file(p)

            self.assertEqual(probe_mock.call_count, 1)
            self.assertTrue(result["ok"])
            self.assertEqual(result["status"], "ok")
            self.assertEqual(result["orientation"], "vertical")
            self.assertEqual(result["width"], 1080)
            self.assertEqual(result["height"], 1920)
            self.assertEqual(result["duration"], 12.5)
            self.assertEqual(result["size_bytes"], 3 * 1024 * 1024)
            self.assertEqual(result["codec"], "h264")
            self.assertTrue(result["has_audio"])
            self.assertEqual(result["issues"], [])
            self.assertFalse(result["needs_framing"])

    def test_inspect_media_file_aspect_warning_and_blocked_states(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "wide.mp4"
            p.write_bytes(b"example")
            wide_h264 = {
                "format": {"duration": "10.0", "size": "1000"},
                "streams": [
                    {
                        "codec_type": "video",
                        "codec_name": "h264",
                        "width": 1920,
                        "height": 1080,
                    }
                ],
            }
            with patch.object(
                stories, "media_probe", return_value=wide_h264
            ) as probe_mock:
                warn = inspect_media_file(p)
            self.assertEqual(probe_mock.call_count, 1)
            self.assertFalse(warn["ok"])
            self.assertEqual(warn["status"], "warning")
            self.assertEqual(warn["orientation"], "horizontal")
            self.assertTrue(warn["needs_framing"])
            self.assertEqual(warn["issues"], ["proporção diferente de 9:16"])

            wide_hevc = {
                "format": {"duration": "10.0", "size": "1000"},
                "streams": [
                    {
                        "codec_type": "video",
                        "codec_name": "hevc",
                        "width": 1920,
                        "height": 1080,
                    }
                ],
            }
            clear_media_inspect_cache()
            with patch.object(
                stories, "media_probe", return_value=wide_hevc
            ) as probe_mock:
                blocked = inspect_media_file(p)
            self.assertEqual(probe_mock.call_count, 1)
            self.assertFalse(blocked["ok"])
            self.assertEqual(blocked["status"], "blocked")
            self.assertIn("codec de vídeo não é H.264", blocked["issues"])
            self.assertIn("proporção diferente de 9:16", blocked["issues"])

    def test_parse_and_validate_media_probe_extracts_metadata_and_rules(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "clip.mp4"
            p.write_bytes(b"0123456789")
            data = {
                "format": {"duration": "0.5"},
                "streams": [
                    {
                        "codec_type": "video",
                        "codec_name": "hevc",
                        "width": 1920,
                        "height": 1080,
                        "tags": {"rotate": "90"},
                    },
                    {"codec_type": "audio", "codec_name": "aac"},
                ],
            }
            meta, issues = stories.parse_and_validate_media_probe(p, data)
            self.assertEqual(meta.duration, 0.5)
            self.assertEqual(meta.size_bytes, 10)
            self.assertEqual(meta.width, 1080)
            self.assertEqual(meta.height, 1920)
            self.assertEqual(meta.rotation, 90)
            self.assertEqual(meta.codec, "hevc")
            self.assertTrue(meta.has_audio)
            self.assertEqual(
                issues,
                [
                    "codec de vídeo não é H.264",
                    "duração fora da faixa operacional 1–60 s",
                ],
            )


if __name__ == "__main__":
    unittest.main()
