"""Critérios de aceite da spec 2026-12-20: drenar o stderr do FFmpeg em render_framed_copy()."""

import io
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections import deque
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from stories_app import framing
from stories_app.core.queries import sha256_file
from stories_app.engine import inspect_media_file

REAL_POPEN = subprocess.Popen
META = {
    "duration": 2.0,
    "width": 1080,
    "height": 1920,
    "has_audio": False,
    "issues": [],
}

# Processos falsos: recebem o caminho da cópia em sys.argv[1].
PARTIAL = "import sys, time\nopen(sys.argv[1], 'wb').write(b'x')\n"
NOISY = PARTIAL + (
    "sys.stderr.write('erro de decodificacao\\n' * 50000 + 'FIM-DO-STDERR\\n')\n"
    "sys.stderr.flush()\n"
    "print('out_time_us=1000000', flush=True)\n"
    "print('progress=end')\n"
)
SILENT = PARTIAL + "time.sleep(60)\n"
STDOUT_CLOSED = PARTIAL + "import os\nos.close(1)\ntime.sleep(60)\n"


class StubbornProc:
    """Ignora terminate(); só sai com kill()."""

    def __init__(self, cmd, **kwargs):
        Path(cmd[-1]).write_bytes(b"x")
        self.stdout, self.stderr = io.StringIO(""), io.StringIO("")
        self.calls: list[str] = []
        self.rc = None

    def poll(self):
        return self.rc

    def terminate(self):
        self.calls.append("terminate")

    def kill(self):
        self.calls.append("kill")
        self.rc = -9

    def wait(self, timeout=None):
        if self.rc is None:
            raise subprocess.TimeoutExpired("ffmpeg", timeout)
        return self.rc


class FramingStderrTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.source = base / "orig.mp4"
        self.source.write_bytes(b"original")
        self.sha = sha256_file(self.source)
        self.out = base / "framed"
        self.procs: list = []
        self.threads_before = set(threading.enumerate())

    def render(self, script: str, **kwargs):
        def fake_popen(cmd, **popen_kwargs):
            proc = REAL_POPEN([sys.executable, "-c", script, cmd[-1]], **popen_kwargs)
            self.procs.append(proc)
            return proc

        with (
            patch.object(framing, "inspect_media_file", return_value=META),
            patch.object(framing.subprocess, "Popen", side_effect=fake_popen),
        ):
            return framing.render_framed_copy(
                self.source, "fit", out_dir=self.out, **kwargs
            )

    def assert_clean_failure(self) -> None:
        self.assertTrue(all(p.poll() is not None for p in self.procs))
        self.assertEqual(set(threading.enumerate()) - self.threads_before, set())
        self.assertEqual(list(self.out.iterdir()), [])
        self.assertEqual(sha256_file(self.source), self.sha)

    def test_large_stderr_does_not_block_and_progress_is_reported(self) -> None:
        progress: list[int] = []
        result = self.render(NOISY, timeout=30, progress_cb=progress.append)
        self.assertEqual(progress, [50, 100])
        self.assertTrue(result.copy_path.is_file())

    def test_failure_message_keeps_end_of_stderr(self) -> None:
        with self.assertRaisesRegex(
            RuntimeError, "Falha ao gerar cópia local: (?s:.*)FIM-DO-STDERR"
        ):
            self.render(NOISY + "sys.exit(3)\n", timeout=30)
        self.assert_clean_failure()

    def test_stderr_memory_is_bounded(self) -> None:
        for text in ("linha de erro\n" * 300_000, "x" * 3_000_000):
            tail: deque[str] = deque()
            framing._drain_stderr(io.StringIO(text + "FIM"), tail)
            kept = "".join(tail)
            self.assertLessEqual(len(kept), framing.STDERR_TAIL_CHARS)
            self.assertGreater(len(kept), framing.STDERR_TAIL_CHARS - 4096 * 2)
            self.assertTrue(kept.endswith("FIM"))

    def test_timeout_stops_process_and_removes_copy(self) -> None:
        for script in (SILENT, STDOUT_CLOSED):
            with self.assertRaisesRegex(RuntimeError, "passou do tempo limite"):
                self.render(script, timeout=1)
            self.assert_clean_failure()

    def test_timeout_message_includes_stderr(self) -> None:
        script = (
            PARTIAL + "print('MOTIVO', file=sys.stderr, flush=True)\ntime.sleep(60)\n"
        )
        with self.assertRaisesRegex(RuntimeError, "tempo limite.*MOTIVO"):
            self.render(script, timeout=2)

    def test_kill_when_terminate_is_ignored(self) -> None:
        proc: list[StubbornProc] = []

        def fake_popen(cmd, **kwargs):
            proc.append(StubbornProc(cmd, **kwargs))
            return proc[0]

        with (
            patch.object(framing, "inspect_media_file", return_value=META),
            patch.object(framing.subprocess, "Popen", side_effect=fake_popen),
            self.assertRaisesRegex(RuntimeError, "tempo limite"),
        ):
            framing.render_framed_copy(
                self.source, "fit", out_dir=self.out, timeout=0.2
            )
        self.assertEqual(proc[0].calls, ["terminate", "kill"])
        self.assertEqual(list(self.out.iterdir()), [])

    def test_cancel_while_stdout_is_silent(self) -> None:
        event = threading.Event()
        timer = threading.Timer(0.5, event.set)
        timer.start()
        self.addCleanup(timer.cancel)
        started = time.monotonic()
        with self.assertRaisesRegex(RuntimeError, "cancelada pelo usuário"):
            self.render(SILENT, cancel_event=event)
        self.assertLess(time.monotonic() - started, 10)
        timer.join()
        self.assert_clean_failure()

    def test_error_in_progress_callback_cleans_up(self) -> None:
        def boom(_pct: int) -> None:
            raise KeyError("boom")

        script = PARTIAL + "print('out_time_us=1', flush=True)\ntime.sleep(60)\n"
        with self.assertRaisesRegex(KeyError, "boom"):
            self.render(script, progress_cb=boom)
        self.assert_clean_failure()


class RealCorruptedVideoTests(unittest.TestCase):
    def test_corrupted_mp4_with_large_stderr_finishes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "flip.mp4"
            subprocess.run(
                [
                    "ffmpeg",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-y",
                    "-f",
                    "lavfi",
                    "-i",
                    "testsrc=size=640x360:rate=30:duration=10",
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=frequency=440:duration=10",
                    "-c:v",
                    "libx264",
                    "-pix_fmt",
                    "yuv420p",
                    "-c:a",
                    "aac",
                    "-movflags",
                    "+faststart",
                    str(source),
                ],
                check=True,
                capture_output=True,
                timeout=60,
            )
            data = bytearray(source.read_bytes())
            start, length = len(data) // 4, len(data) // 2
            data[start : start + length] = bytes(
                b ^ 0xFF for b in data[start : start + length]
            )
            source.write_bytes(data)
            decode = subprocess.run(
                [
                    "ffmpeg",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-i",
                    str(source),
                    "-f",
                    "null",
                    "-",
                ],
                check=False,
                capture_output=True,
                timeout=60,
            )
            self.assertGreater(len(decode.stderr), 64 * 1024)
            self.assertGreater(inspect_media_file(source)["duration"], 0)
            sha = sha256_file(source)
            out = Path(tmp) / "framed"
            try:
                result = framing.render_framed_copy(
                    source, "fit", out_dir=out, timeout=60
                )
            except RuntimeError as exc:
                # Falhar é aceitável; travar até o tempo limite ou deixar sobras, não.
                self.assertNotIn("tempo limite", str(exc))
                self.assertEqual(list(out.iterdir()), [])
            else:
                self.assertEqual((result.width, result.height), (1080, 1920))
                self.assertTrue(result.has_audio)
            self.assertEqual(sha256_file(source), sha)


if __name__ == "__main__":
    unittest.main()
