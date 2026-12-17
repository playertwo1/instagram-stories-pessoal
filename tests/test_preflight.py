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

if __name__ == '__main__':
    unittest.main()
