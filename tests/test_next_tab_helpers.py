"""Testes unitários para os helpers puros de stories_app.ui.next_tab_helpers."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from stories_app.framing import FramedCopyResult
from stories_app.ui.next_tab_helpers import (
    empty_description_text,
    format_duration_label,
    format_sync_status,
    resolve_empty_state_meta,
    resolve_media_status,
    resolve_publish_state,
)


def _cand(
    *,
    file_exists: bool = True,
    duration: float = 15.0,
    ok: bool = True,
    status: str = "ok",
    summary: str = "Pronto",
) -> dict:
    return {
        "filename": "video.mp4",
        "path": "/tmp/nonexistent.mp4",
        "file_exists": file_exists,
        "media_check": {
            "duration": duration,
            "ok": ok,
            "status": status,
            "summary": summary,
        },
    }


def _framed_copy(mode: str = "fit") -> FramedCopyResult:
    return FramedCopyResult(
        copy_path=Path("/tmp/copy.mp4"),
        copy_sha256="a" * 64,
        original_sha256="b" * 64,
        mode=mode,
        offset=0.0,
        width=1080,
        height=1920,
        duration=15.0,
        has_audio=True,
    )


class NextTabHelpersTests(unittest.TestCase):
    def test_format_sync_status_and_duration_label(self) -> None:
        self.assertEqual(format_sync_status(None), "Última atualização: não registrada")
        self.assertEqual(
            format_sync_status({"last_success_local": "10:00", "stale": False}),
            "Última atualização: 10:00",
        )
        self.assertEqual(
            format_sync_status({"last_success_local": "10:00", "stale": True}),
            "Última atualização: 10:00 (em cache — última tentativa falhou)",
        )
        self.assertEqual(format_duration_label(0), "00:00")
        self.assertEqual(format_duration_label(9.8), "00:09")
        self.assertEqual(format_duration_label(60.0), "60s")

    def test_empty_state_meta_and_description(self) -> None:
        self.assertIn("Atualizar fila", empty_description_text(False))
        self.assertNotIn("Atualizar fila", empty_description_text(True))

        meta = resolve_empty_state_meta(
            {
                "tray_state": "ready",
                "account": "ana",
                "queue": {"empty_message": "Fila vazia"},
            },
            videos_in_strip=True,
            sync_txt="Última atualização: 09:00",
        )
        self.assertEqual(meta["empty_state"], "no_videos")
        self.assertEqual(meta["empty_msg"], "Fila vazia")
        self.assertEqual(meta["account_txt"], "Conta de destino: @ana")
        self.assertEqual(
            meta["meta"], "Conta de destino: @ana · Última atualização: 09:00"
        )

        meta_no_acc = resolve_empty_state_meta(
            {}, videos_in_strip=False, sync_txt="Última atualização: não registrada"
        )
        self.assertEqual(
            meta_no_acc["account_txt"], "Conta de destino: não configurada"
        )

    def test_resolve_media_status_all_branches(self) -> None:
        # Framed copy ready
        title, color, detail, ready = resolve_media_status(
            {"ok": False, "status": "warning"},
            active_framed_copy=_framed_copy("fit"),
            framed_preview_missing=False,
        )
        self.assertEqual(
            (title, color, ready), ("Cópia local 9:16 pronta", "success", True)
        )
        self.assertIn("Encaixar", detail)

        # Framed copy missing preview
        title, color, detail, ready = resolve_media_status(
            {"ok": False, "status": "warning"},
            active_framed_copy=_framed_copy("fill"),
            framed_preview_missing=True,
        )
        self.assertEqual(
            (title, color, ready),
            ("Cópia local 9:16 pronta (prévia não verificada)", "attention", True),
        )
        self.assertIn("Preencher", detail)

        # Original ok / warning / blocked
        self.assertEqual(
            resolve_media_status(
                {"ok": True, "status": "ok", "summary": "9:16 OK"},
                active_framed_copy=None,
                framed_preview_missing=False,
            ),
            ("Vídeo verificado", "success", "9:16 OK", True),
        )
        self.assertEqual(
            resolve_media_status(
                {"ok": False, "status": "warning", "summary": "16:9"},
                active_framed_copy=None,
                framed_preview_missing=False,
            ),
            ("Precisa de enquadramento 9:16", "attention", "16:9", False),
        )
        self.assertEqual(
            resolve_media_status(
                {"ok": False, "status": "error", "summary": "Corrompido"},
                active_framed_copy=None,
                framed_preview_missing=False,
            ),
            ("Bloqueado na validação local", "danger", "Corrompido", False),
        )

    def test_resolve_publish_state_all_ten_confirm_hint_branches(self) -> None:
        base_snap = {
            "session_ready": True,
            "today_status": "pending",
            "blocking_reason": None,
        }
        base_cand = _cand()

        # 1. can_publish
        w, f, p, hint = resolve_publish_state(
            base_snap,
            base_cand,
            is_demo=False,
            media_ready=True,
            busy=False,
            framing_busy=False,
        )
        self.assertEqual((w, f, p), (True, True, True))
        self.assertIn("confirma o vídeo", hint)

        # 2. busy
        w, f, p, hint = resolve_publish_state(
            base_snap,
            base_cand,
            is_demo=False,
            media_ready=True,
            busy=True,
            framing_busy=False,
        )
        self.assertEqual((w, f, p), (False, False, False))
        self.assertIn("operação atual", hint)

        # 3. framing_busy
        _, _, p, hint = resolve_publish_state(
            base_snap,
            base_cand,
            is_demo=False,
            media_ready=True,
            busy=False,
            framing_busy=True,
        )
        self.assertFalse(p)
        self.assertIn("enquadramento terminar", hint)

        # 4. uncertain_attempt
        _, _, p, hint = resolve_publish_state(
            {**base_snap, "blocking_reason": {"code": "uncertain_attempt"}},
            base_cand,
            is_demo=False,
            media_ready=True,
            busy=False,
            framing_busy=False,
        )
        self.assertFalse(p)
        self.assertIn("tentativa incerta", hint)

        # 5. today_posted
        _, _, p, hint = resolve_publish_state(
            {**base_snap, "today_status": "posted"},
            base_cand,
            is_demo=False,
            media_ready=True,
            busy=False,
            framing_busy=False,
        )
        self.assertFalse(p)
        self.assertIn("publicado hoje", hint)

        # 6. not file_ok
        w, f, p, hint = resolve_publish_state(
            base_snap,
            _cand(file_exists=False),
            is_demo=False,
            media_ready=True,
            busy=False,
            framing_busy=False,
        )
        self.assertEqual((w, f, p), (False, False, False))
        self.assertIn("não foi encontrado no cache", hint)

        # 7. not media_ready and warning
        _, f, p, hint = resolve_publish_state(
            base_snap,
            _cand(ok=False, status="warning", summary="16:9"),
            is_demo=False,
            media_ready=False,
            busy=False,
            framing_busy=False,
        )
        self.assertTrue(f)
        self.assertFalse(p)
        self.assertIn("Enquadrar 9:16", hint)

        # 8. not media_ready and error
        _, _, p, hint = resolve_publish_state(
            base_snap,
            _cand(ok=False, status="error", summary="sem vídeo"),
            is_demo=False,
            media_ready=False,
            busy=False,
            framing_busy=False,
        )
        self.assertFalse(p)
        self.assertIn("validação local: sem vídeo", hint)

        # 9. not session_ok
        _, _, p, hint = resolve_publish_state(
            {**base_snap, "session_ready": False},
            base_cand,
            is_demo=False,
            media_ready=True,
            busy=False,
            framing_busy=False,
        )
        self.assertFalse(p)
        self.assertIn("entre no Instagram", hint)

        # Demo mode bypasses session_ready
        _, _, p_demo, _ = resolve_publish_state(
            {**base_snap, "session_ready": False},
            base_cand,
            is_demo=True,
            media_ready=True,
            busy=False,
            framing_busy=False,
        )
        self.assertTrue(p_demo)


if __name__ == "__main__":
    unittest.main()
