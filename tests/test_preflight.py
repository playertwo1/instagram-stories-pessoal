import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import stories


class PreflightTests(unittest.TestCase):
    def test_video_h264_vertical_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'short.mp4'
            p.write_bytes(b'example')
            data = {'format': {'duration': '15.2', 'size': str(2*1024*1024)},
                    'streams': [{'codec_type':'video','codec_name':'h264','width':1080,'height':1920},
                                {'codec_type':'audio','codec_name':'aac'}]}
            with patch.object(stories, 'media_probe', return_value=data):
                self.assertEqual(stories.media_validate(p), [])

    def test_video_wrong_aspect_warns(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'wide.mp4'
            p.write_bytes(b'example')
            data = {'format': {'duration':'10.0', 'size':'1000'},
                    'streams':[{'codec_type':'video','codec_name':'h264','width':1920,'height':1080}]}
            with patch.object(stories, 'media_probe', return_value=data):
                issues = stories.media_validate(p)
                self.assertTrue(any('9:16' in item for item in issues))

    def test_duration_over_60_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'long.mp4'
            p.write_bytes(b'example')
            data = {'format': {'duration':'61', 'size':'1000'},
                    'streams':[{'codec_type':'video','codec_name':'h264','width':1080,'height':1920}]}
            with patch.object(stories, 'media_probe', return_value=data):
                issues = stories.media_validate(p)
                self.assertTrue(any('duração' in item for item in issues))

    def test_ffprobe_failure_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'broken.mp4'
            p.write_bytes(b'example')
            with patch.object(stories, 'media_probe', side_effect=RuntimeError('arquivo danificado')):
                self.assertEqual(stories.media_validate(p), ['arquivo danificado'])

    def test_media_validate_reuses_probe_data_without_spawning_probe(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'short.mp4'
            p.write_bytes(b'example')
            valid_data = {
                'format': {'duration': '15.2', 'size': str(2 * 1024 * 1024)},
                'streams': [
                    {'codec_type': 'video', 'codec_name': 'h264', 'width': 1080, 'height': 1920},
                    {'codec_type': 'audio', 'codec_name': 'aac'},
                ],
            }
            wide_data = {
                'format': {'duration': '10.0', 'size': '1000'},
                'streams': [{'codec_type': 'video', 'codec_name': 'h264', 'width': 1920, 'height': 1080}],
            }
            with patch.object(stories, 'media_probe', side_effect=AssertionError('media_probe should not be called')):
                self.assertEqual(stories.media_validate(p, probe_data=valid_data), [])
                issues = stories.media_validate(p, probe_data=wide_data)
                self.assertTrue(any('9:16' in item for item in issues))

    def test_inspect_media_file_probes_once(self):
        from stories_app.engine import inspect_media_file

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'vertical.mp4'
            p.write_bytes(b'example')
            data = {
                'format': {'duration': '12.0', 'size': '2048'},
                'streams': [
                    {'codec_type': 'video', 'codec_name': 'h264', 'width': 1080, 'height': 1920},
                    {'codec_type': 'audio', 'codec_name': 'aac'},
                ],
            }
            with patch.object(stories, 'media_probe', return_value=data) as mock_probe:
                meta = inspect_media_file(p)
            self.assertEqual(mock_probe.call_count, 1)
            self.assertTrue(meta['ok'])
            self.assertEqual(meta['issues'], [])
            self.assertEqual((meta['width'], meta['height']), (1080, 1920))

if __name__ == '__main__':
    unittest.main()
