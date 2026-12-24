import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

from filelock import Timeout

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import stories
from stories_app.engine import (
    Clock,
    clear_pause,
    get_dashboard_snapshot,
    get_pause_state,
    get_protected_framed_hashes,
    inspect_media_file,
    publish_confirmed,
    set_pause_until,
)
from stories_app.framing import (
    cleanup_abandoned_copies,
    compute_crop_rect,
    render_framed_copy,
)

TZ = ZoneInfo("America/Sao_Paulo")
FIXTURES_PATH = Path(__file__).resolve().parent / "fixtures" / "cenarios.json"


def _gen_synthetic_clip(
    dest: Path,
    width: int,
    height: int,
    *,
    duration: float = 2.0,
    with_audio: bool = True,
    rotate_meta: int | None = None,
) -> Path:
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "lavfi",
        "-i",
        f"testsrc=size={width}x{height}:rate=30:duration={duration}",
    ]
    if with_audio:
        cmd.extend(
            [
                "-f",
                "lavfi",
                "-i",
                f"sine=frequency=440:sample_rate=44100:duration={duration}",
            ]
        )
    cmd.extend(["-c:v", "libx264", "-pix_fmt", "yuv420p"])
    if with_audio:
        cmd.extend(["-c:a", "aac"])
    else:
        cmd.append("-an")
    if rotate_meta is not None:
        raw_tmp = dest.with_name(dest.stem + "_raw.mp4")
        cmd.append(str(raw_tmp))
        res = subprocess.run(
            cmd, check=False, capture_output=True, text=True, timeout=30
        )
        if res.returncode != 0:
            raise RuntimeError(f"ffmpeg falhou ao gerar fixture: {res.stderr}")
        res2 = subprocess.run(
            [
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-display_rotation",
                str(rotate_meta),
                "-i",
                str(raw_tmp),
                "-c",
                "copy",
                str(dest),
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
        )
        raw_tmp.unlink(missing_ok=True)
        if res2.returncode != 0:
            raise RuntimeError(
                f"ffmpeg falhou ao aplicar display_rotation: {res2.stderr}"
            )
        return dest
    cmd.append(str(dest))
    res = subprocess.run(cmd, check=False, capture_output=True, text=True, timeout=30)
    if res.returncode != 0:
        raise RuntimeError(f"ffmpeg falhou ao gerar fixture: {res.stderr}")
    return dest


class V2FeaturesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.vdir = self.base / "cache"
        self.wdir = self.base / "work"
        self.fdir = self.wdir / "framed"
        self.tdir = self.base / "thumbs"
        self.vdir.mkdir()
        self.db_path = self.base / "stories.sqlite3"
        self.lock_path = self.base / "process.lock"
        self.session_path = self.base / "session.json"
        self.session_path.write_text('{"ok": true}', encoding="utf-8")
        self.conn = stories.database(self.db_path)
        self.addCleanup(lambda: self.conn.close())
        self.scenarios = {
            s["id"]: s
            for s in json.loads(FIXTURES_PATH.read_text(encoding="utf-8"))["scenarios"]
        }

    def test_pausa_v2_skips_scheduled_without_consuming_or_replaying(self) -> None:
        scen = self.scenarios["PAUSA_V2"]
        (self.vdir / "v1.mp4").write_bytes(b"v1")
        (self.vdir / "v2.mp4").write_bytes(b"v2")
        stories.sync_files(self.conn, self.vdir)
        with self.conn:
            cid = stories.ensure_cycle(self.conn)
        initial_order = [
            r["filename"]
            for r in self.conn.execute(
                "SELECT v.filename FROM cycle_items ci JOIN videos v ON v.id=ci.video_id WHERE ci.cycle_id=? ORDER BY ci.position",
                (cid,),
            ).fetchall()
        ]

        clk_before = Clock(lambda: datetime(2026, 12, 2, 12, 0, tzinfo=TZ))
        p_state = set_pause_until(self.conn, scen["resumeDate"], clock=clk_before)
        self.assertTrue(p_state["active"])
        self.assertEqual(p_state["pause_until_day"], scen["resumeDate"])

        uploads = []

        class FakeCl:
            def video_upload_to_story(self, staged, thumbnail=None, resize_mode=None):
                uploads.append(staged.name)
                return type("S", (), {"pk": "pk-v2"})()

        skipped_dt = datetime.fromisoformat(scen["skippedTriggerLocal"])
        with (
            patch.object(stories, "VIDEO_DIR", self.vdir),
            patch.object(stories, "WORK_DIR", self.wdir),
            patch.object(stories, "DRIVE_ENABLED", False),
            patch.object(stories, "POST_TIME", "09:00"),
            patch.object(stories, "local_now", return_value=skipped_dt),
        ):
            stories.publish(self.conn, scheduled=True, cl_factory=lambda: FakeCl())

        self.assertEqual(len(uploads), scen["expectedScheduledReplayCalls"])
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM attempts").fetchone()[0], 0
        )

        # Ordem intacta; retomar agendamento não publica por si só
        resumed = clear_pause(self.conn, clock=Clock(lambda: skipped_dt))
        self.assertFalse(resumed["active"])
        self.assertEqual(len(uploads), 0)
        after_order = [
            r["filename"]
            for r in self.conn.execute(
                "SELECT v.filename FROM cycle_items ci JOIN videos v ON v.id=ci.video_id WHERE ci.cycle_id=? ORDER BY ci.position",
                (cid,),
            ).fetchall()
        ]
        self.assertEqual(initial_order, after_order)

        # Reativar pausa e testar publicação manual durante pausa (exige confirmação explícita)
        set_pause_until(self.conn, scen["resumeDate"], clock=clk_before)
        snap = get_dashboard_snapshot(
            self.conn,
            video_dir=self.vdir,
            clock=Clock(lambda: skipped_dt),
            probe_media=False,
            schedule_inspector=lambda: {
                "supported": True,
                "exists": False,
                "enabled": False,
                "task_name": "T",
            },
            session_path=self.session_path,
        )
        identity = snap["next_candidate"]["identity"]

        blocked_manual = publish_confirmed(
            self.conn,
            identity,
            allow_during_pause=False,
            uploader=lambda s, t, m: uploads.append(s) or type("S", (), {"pk": "1"})(),
            clock=Clock(lambda: skipped_dt),
            video_dir=self.vdir,
            work_dir=self.wdir,
            thumb_dir=self.tdir,
            lock_path=self.lock_path,
        )
        self.assertFalse(blocked_manual["ok"])
        self.assertEqual(blocked_manual["code"], "paused_confirmation_required")

        # Com confirmação explícita, publica e mantém pausa ativa depois
        probe_ok = {
            "format": {"duration": "10.0", "size": "1000"},
            "streams": [
                {
                    "codec_type": "video",
                    "codec_name": "h264",
                    "width": 1080,
                    "height": 1920,
                }
            ],
        }
        with (
            patch.object(stories, "media_probe", return_value=probe_ok),
            patch.object(
                stories, "make_thumbnail", side_effect=lambda p, output_path=None: p
            ),
        ):
            ok_manual = publish_confirmed(
                self.conn,
                identity,
                allow_during_pause=True,
                uploader=lambda s, t, m: (
                    uploads.append(s) or type("S", (), {"pk": "pk-manual-pause"})()
                ),
                clock=Clock(lambda: skipped_dt),
                video_dir=self.vdir,
                work_dir=self.wdir,
                thumb_dir=self.tdir,
                lock_path=self.lock_path,
            )
        self.assertTrue(ok_manual["ok"])
        self.assertTrue(
            get_pause_state(self.conn, clock=Clock(lambda: skipped_dt))["active"]
        )

    def test_real_ffmpeg_framing_horizontal_square_and_rotated_with_audio(self) -> None:
        horiz = _gen_synthetic_clip(
            self.vdir / "horiz.mp4", 640, 360, duration=2.0, with_audio=True
        )
        square = _gen_synthetic_clip(
            self.vdir / "square.mp4", 480, 480, duration=2.0, with_audio=True
        )
        rot90 = _gen_synthetic_clip(
            self.vdir / "rot90.mp4",
            640,
            360,
            duration=2.0,
            with_audio=True,
            rotate_meta=90,
        )

        h_meta = inspect_media_file(horiz)
        s_meta = inspect_media_file(square)
        r_meta = inspect_media_file(rot90)
        self.assertEqual(h_meta["orientation"], "horizontal")
        self.assertEqual(s_meta["orientation"], "quadrado")
        self.assertEqual(r_meta["orientation"], "vertical")
        self.assertTrue(r_meta["ok"])

        orig_sha = stories.sha256_file(horiz)
        orig_mtime_ns = horiz.stat().st_mtime_ns
        fit_res = render_framed_copy(
            horiz, "fit", out_dir=self.fdir, original_sha256=orig_sha
        )
        self.assertNotEqual(fit_res.copy_path.resolve(), horiz.resolve())
        self.assertEqual((fit_res.width, fit_res.height), (1080, 1920))
        self.assertTrue(fit_res.has_audio)
        self.assertGreaterEqual(fit_res.duration, 1.5)
        self.assertEqual(stories.media_validate(fit_res.copy_path), [])
        self.assertEqual(stories.sha256_file(horiz), orig_sha)
        self.assertEqual(horiz.stat().st_mtime_ns, orig_mtime_ns)

        horiz_fill_res = render_framed_copy(
            horiz, "fill", offset=0.5, out_dir=self.fdir, original_sha256=orig_sha
        )
        self.assertNotEqual(horiz_fill_res.copy_path.resolve(), horiz.resolve())
        self.assertEqual((horiz_fill_res.width, horiz_fill_res.height), (1080, 1920))
        self.assertTrue(horiz_fill_res.has_audio)
        self.assertEqual(stories.media_validate(horiz_fill_res.copy_path), [])
        self.assertEqual(stories.sha256_file(horiz), orig_sha)
        self.assertEqual(horiz.stat().st_mtime_ns, orig_mtime_ns)

        sq_sha = stories.sha256_file(square)
        sq_mtime_ns = square.stat().st_mtime_ns
        fill_res = render_framed_copy(
            square, "fill", offset=-0.4, out_dir=self.fdir, original_sha256=sq_sha
        )
        self.assertNotEqual(fill_res.copy_path.resolve(), square.resolve())
        self.assertEqual((fill_res.width, fill_res.height), (1080, 1920))
        self.assertTrue(fill_res.has_audio)
        self.assertEqual(stories.media_validate(fill_res.copy_path), [])
        self.assertEqual(stories.sha256_file(square), sq_sha)
        self.assertEqual(square.stat().st_mtime_ns, sq_mtime_ns)

        rot_sha = stories.sha256_file(rot90)
        rot_mtime_ns = rot90.stat().st_mtime_ns
        rot_fit = render_framed_copy(
            rot90, "fit", out_dir=self.fdir, original_sha256=rot_sha
        )
        self.assertEqual((rot_fit.width, rot_fit.height), (1080, 1920))
        self.assertTrue(rot_fit.has_audio)
        self.assertEqual(stories.sha256_file(rot90), rot_sha)
        self.assertEqual(rot90.stat().st_mtime_ns, rot_mtime_ns)

        crop_info = compute_crop_rect(640, 360, "fill", 0.0)
        self.assertEqual(crop_info["mode"], "fill")
        self.assertLess(crop_info["crop_w"], 1.0)
        self.assertGreater(crop_info["crop_x"], 0.0)

    def test_framing_cancel_disk_full_tampered_copy_and_cleanup(self) -> None:
        horiz = _gen_synthetic_clip(
            self.vdir / "horiz_err.mp4", 640, 360, duration=2.0, with_audio=True
        )
        stories.sync_files(self.conn, self.vdir)
        with self.conn:
            stories.ensure_cycle(self.conn)

        # Disco cheio
        with self.assertRaises(RuntimeError) as ctx:
            render_framed_copy(
                horiz,
                "fit",
                out_dir=self.fdir,
                disk_usage_fn=lambda _: SimpleNamespace(free=1024),
            )
        self.assertIn("Espaço insuficiente", str(ctx.exception))

        # Cancelamento imediato
        ev = threading.Event()
        ev.set()
        with self.assertRaises(RuntimeError) as ctx_cancel:
            render_framed_copy(horiz, "fit", out_dir=self.fdir, cancel_event=ev)
        self.assertIn("cancelada", str(ctx_cancel.exception).lower())

        # Cópia válida adulterada antes de publicar -> bloqueada sem upload
        snap = get_dashboard_snapshot(
            self.conn,
            video_dir=self.vdir,
            schedule_inspector=lambda: {
                "supported": True,
                "exists": False,
                "enabled": False,
                "task_name": "T",
            },
            session_path=self.session_path,
        )
        identity = dict(snap["next_candidate"]["identity"])
        framed = render_framed_copy(
            horiz, "fit", out_dir=self.fdir, original_sha256=identity["original_sha256"]
        )
        identity["framed_copy_path"] = str(framed.copy_path)
        identity["framed_copy_sha256"] = framed.copy_sha256
        identity["framing_mode"] = framed.mode

        # Adultera cópia
        framed.copy_path.write_bytes(b"tampered-bytes")
        uploads = []
        res_tampered = publish_confirmed(
            self.conn,
            identity,
            uploader=lambda s, t, m: uploads.append(s) or type("S", (), {"pk": "1"})(),
            video_dir=self.vdir,
            work_dir=self.wdir,
            thumb_dir=self.tdir,
            lock_path=self.lock_path,
        )
        self.assertFalse(res_tampered["ok"])
        self.assertEqual(res_tampered["code"], "framed_copy_modified")
        self.assertEqual(len(uploads), 0)

        # Cleanup protege cópia referenciada e remove cópias antigas
        old_copy = self.fdir / "old_unused.mp4"
        old_copy.write_bytes(b"old")
        os.utime(old_copy, (1000, 1000))
        protected_copy = self.fdir / "in_use.mp4"
        protected_copy.write_bytes(b"keep")
        os.utime(protected_copy, (1000, 1000))

        removed = cleanup_abandoned_copies(
            self.fdir, protected_paths={protected_copy}, now_ts=200000.0
        )
        self.assertIn(old_copy, removed)
        self.assertTrue(protected_copy.exists())

    def test_pause_day_rollover_resumes_with_single_item_at_stopped_position(
        self,
    ) -> None:
        (self.vdir / "a1.mp4").write_bytes(b"item-1")
        (self.vdir / "a2.mp4").write_bytes(b"item-2")
        (self.vdir / "a3.mp4").write_bytes(b"item-3")
        stories.sync_files(self.conn, self.vdir)
        with self.conn:
            cid = stories.ensure_cycle(self.conn)
        order = [
            r["filename"]
            for r in self.conn.execute(
                "SELECT v.filename FROM cycle_items ci JOIN videos v ON v.id=ci.video_id WHERE ci.cycle_id=? ORDER BY ci.position",
                (cid,),
            ).fetchall()
        ]
        self.assertEqual(len(order), 3)

        probe_ok = {
            "format": {"duration": "10.0", "size": "1000"},
            "streams": [
                {
                    "codec_type": "video",
                    "codec_name": "h264",
                    "width": 1080,
                    "height": 1920,
                }
            ],
        }
        uploads: list[tuple[str, str]] = []
        current_now = [datetime(2026, 12, 1, 9, 0, tzinfo=TZ)]

        class FakeCl:
            def video_upload_to_story(self, staged, thumbnail=None, resize_mode=None):
                uploads.append((current_now[0].isoformat(), staged.name))
                return type("S", (), {"pk": f"pk-{len(uploads)}"})()

        with (
            patch.object(stories, "VIDEO_DIR", self.vdir),
            patch.object(stories, "WORK_DIR", self.wdir),
            patch.object(stories, "DRIVE_ENABLED", False),
            patch.object(stories, "POST_TIME", "09:00"),
            patch.object(stories, "local_now", side_effect=lambda: current_now[0]),
            patch.object(stories, "media_probe", return_value=probe_ok),
            patch.object(
                stories, "make_thumbnail", side_effect=lambda p, output_path=None: p
            ),
        ):
            # Dia 01/12 às 09:00 publica o item da posição 1
            stories.publish(self.conn, scheduled=True, cl_factory=lambda: FakeCl())
            self.assertEqual(len(uploads), 1)
            next_row = stories.next_video(self.conn, cid)
            self.assertEqual(next_row["position"], 2)
            self.assertEqual(next_row["filename"], order[1])

            # Pausa até início de 04/12
            set_pause_until(
                self.conn,
                "2026-12-04",
                clock=Clock(lambda: datetime(2026, 12, 1, 12, 0, tzinfo=TZ)),
            )

            # Viradas de dia durante a pausa e disparo de 00:01 no dia de retorno não publicam
            for dt in (
                datetime(2026, 12, 2, 9, 0, tzinfo=TZ),
                datetime(2026, 12, 2, 23, 59, tzinfo=TZ),
                datetime(2026, 12, 3, 0, 1, tzinfo=TZ),
                datetime(2026, 12, 3, 9, 0, tzinfo=TZ),
                datetime(2026, 12, 3, 23, 59, tzinfo=TZ),
                datetime(2026, 12, 4, 0, 1, tzinfo=TZ),
            ):
                current_now[0] = dt
                stories.publish(self.conn, scheduled=True, cl_factory=lambda: FakeCl())

            self.assertEqual(len(uploads), 1)
            self.assertEqual(
                self.conn.execute("SELECT COUNT(*) FROM attempts").fetchone()[0], 1
            )

            # Reinício do banco antes do disparo de 04/12 às 09:00 mantém posição e ordem
            self.conn.close()
            self.conn = stories.database(self.db_path)
            self.assertFalse(
                get_pause_state(
                    self.conn,
                    clock=Clock(lambda: datetime(2026, 12, 4, 0, 1, tzinfo=TZ)),
                )["active"]
            )

            # No dia seguinte ao fim da pausa (04/12 às 09:00), publica UM item só na posição 2
            current_now[0] = datetime(2026, 12, 4, 9, 0, tzinfo=TZ)
            stories.publish(self.conn, scheduled=True, cl_factory=lambda: FakeCl())
            self.assertEqual(len(uploads), 2)

            # Novo disparo no mesmo dia (04/12 às 10:00) não recupera dias pulados em lote
            current_now[0] = datetime(2026, 12, 4, 10, 0, tzinfo=TZ)
            stories.publish(self.conn, scheduled=True, cl_factory=lambda: FakeCl())
            self.assertEqual(len(uploads), 2)

        posted_rows = self.conn.execute(
            """SELECT ci.position, v.filename, a.observed_local_day
               FROM attempts a
               JOIN videos v ON v.id=a.video_id
               JOIN cycle_items ci ON ci.cycle_id=a.cycle_id AND ci.video_id=a.video_id
               WHERE a.status='posted' ORDER BY a.id"""
        ).fetchall()
        self.assertEqual(len(posted_rows), 2)
        self.assertEqual(
            (
                posted_rows[1]["position"],
                posted_rows[1]["filename"],
                posted_rows[1]["observed_local_day"],
            ),
            (2, order[1], "2026-12-04"),
        )
        next_after = stories.next_video(self.conn, cid)
        self.assertEqual(
            (next_after["position"], next_after["filename"]), (3, order[2])
        )

    def test_midnight_rollover_with_and_without_pause(self) -> None:
        (self.vdir / "m1.mp4").write_bytes(b"mid-1")
        (self.vdir / "m2.mp4").write_bytes(b"mid-2")
        (self.vdir / "m3.mp4").write_bytes(b"mid-3")
        stories.sync_files(self.conn, self.vdir)
        with self.conn:
            stories.ensure_cycle(self.conn)

        probe_ok = {
            "format": {"duration": "10.0", "size": "1000"},
            "streams": [
                {
                    "codec_type": "video",
                    "codec_name": "h264",
                    "width": 1080,
                    "height": 1920,
                }
            ],
        }

        # 1) Virada de meia-noite COM pausa ativa: não publica em 23:59, 00:01 nem 09:00
        set_pause_until(
            self.conn,
            "2026-12-05",
            clock=Clock(lambda: datetime(2026, 12, 2, 12, 0, tzinfo=TZ)),
        )
        uploads_paused: list[str] = []
        now_box = [datetime(2026, 12, 2, 23, 59, tzinfo=TZ)]

        class PausedCl:
            def video_upload_to_story(self, staged, thumbnail=None, resize_mode=None):
                uploads_paused.append(staged.name)
                return type("S", (), {"pk": "pk-p"})()

        with (
            patch.object(stories, "VIDEO_DIR", self.vdir),
            patch.object(stories, "WORK_DIR", self.wdir),
            patch.object(stories, "DRIVE_ENABLED", False),
            patch.object(stories, "POST_TIME", "09:00"),
            patch.object(stories, "local_now", side_effect=lambda: now_box[0]),
            patch.object(stories, "media_probe", return_value=probe_ok),
            patch.object(
                stories, "make_thumbnail", side_effect=lambda p, output_path=None: p
            ),
        ):
            for dt in (
                datetime(2026, 12, 2, 23, 59, tzinfo=TZ),
                datetime(2026, 12, 3, 0, 1, tzinfo=TZ),
                datetime(2026, 12, 3, 9, 0, tzinfo=TZ),
            ):
                now_box[0] = dt
                stories.publish(
                    self.conn, scheduled=True, cl_factory=lambda: PausedCl()
                )
        self.assertEqual(uploads_paused, [])

        # 2) Virada de meia-noite SEM pausa: inicia 23:59, conclui 00:01, pausa ativada durante envio não interrompe,
        #    e às 09:00 do dia novo não duplica.
        clear_pause(
            self.conn, clock=Clock(lambda: datetime(2026, 12, 3, 10, 0, tzinfo=TZ))
        )
        now_box[0] = datetime(2026, 12, 5, 23, 59, tzinfo=TZ)
        uploads_unpaused: list[str] = []

        db_conn = self.conn

        class CrossingMidnightCl:
            def video_upload_to_story(self, staged, thumbnail=None, resize_mode=None):
                # Pausa registrada após início do envio não interrompe o disparo atual
                set_pause_until(
                    db_conn,
                    "2026-12-08",
                    clock=Clock(lambda: datetime(2026, 12, 5, 23, 59, 30, tzinfo=TZ)),
                )
                now_box[0] = datetime(2026, 12, 6, 0, 1, tzinfo=TZ)
                uploads_unpaused.append(staged.name)
                return type("S", (), {"pk": "pk-cross"})()

        with (
            patch.object(stories, "VIDEO_DIR", self.vdir),
            patch.object(stories, "WORK_DIR", self.wdir),
            patch.object(stories, "DRIVE_ENABLED", False),
            patch.object(stories, "POST_TIME", "09:00"),
            patch.object(stories, "local_now", side_effect=lambda: now_box[0]),
            patch.object(stories, "media_probe", return_value=probe_ok),
            patch.object(
                stories, "make_thumbnail", side_effect=lambda p, output_path=None: p
            ),
        ):
            stories.publish(
                self.conn, scheduled=True, cl_factory=lambda: CrossingMidnightCl()
            )
            self.assertEqual(len(uploads_unpaused), 1)
            row = self.conn.execute(
                "SELECT status, observed_local_day FROM attempts ORDER BY id DESC LIMIT 1"
            ).fetchone()
            self.assertEqual(row["status"], "posted")
            self.assertEqual(row["observed_local_day"], "2026-12-06")

            # Mesmo após remover pausa, 09:00 de 06/12 não pode publicar segunda vez no dia
            clear_pause(
                self.conn, clock=Clock(lambda: datetime(2026, 12, 6, 8, 0, tzinfo=TZ))
            )
            now_box[0] = datetime(2026, 12, 6, 9, 0, tzinfo=TZ)
            stories.publish(
                self.conn, scheduled=True, cl_factory=lambda: CrossingMidnightCl()
            )
            self.assertEqual(len(uploads_unpaused), 1)

    def test_framed_preview_requires_confirmation_and_framing_change_revalidates(
        self,
    ) -> None:
        horiz = _gen_synthetic_clip(
            self.vdir / "horiz_confirm.mp4", 640, 360, duration=2.0, with_audio=True
        )
        stories.sync_files(self.conn, self.vdir)
        with self.conn:
            cid = stories.ensure_cycle(self.conn)

        snap = get_dashboard_snapshot(
            self.conn,
            video_dir=self.vdir,
            schedule_inspector=lambda: {
                "supported": True,
                "exists": False,
                "enabled": False,
                "task_name": "T",
            },
            session_path=self.session_path,
        )
        base_identity = dict(snap["next_candidate"]["identity"])
        fit_copy = render_framed_copy(
            horiz,
            "fit",
            out_dir=self.fdir,
            original_sha256=base_identity["original_sha256"],
        )
        fill_copy = render_framed_copy(
            horiz,
            "fill",
            offset=-0.3,
            out_dir=self.fdir,
            original_sha256=base_identity["original_sha256"],
        )

        # Renderizar cópias não cria tentativa nem publica
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM attempts").fetchone()[0], 0
        )

        # Trocar enquadramento sem atualizar o hash aprovado bloqueia sem upload
        stale_identity = dict(base_identity)
        stale_identity["framed_copy_path"] = str(fill_copy.copy_path)
        stale_identity["framed_copy_sha256"] = fit_copy.copy_sha256
        stale_identity["framing_mode"] = "fill"
        uploads: list[str] = []
        res_stale = publish_confirmed(
            self.conn,
            stale_identity,
            uploader=lambda s, t, m: (
                uploads.append(str(s)) or type("S", (), {"pk": "1"})()
            ),
            video_dir=self.vdir,
            work_dir=self.wdir,
            thumb_dir=self.tdir,
            lock_path=self.lock_path,
        )
        self.assertFalse(res_stale["ok"])
        self.assertEqual(res_stale["code"], "framed_copy_modified")
        self.assertEqual(uploads, [])

        # Referência incompleta de enquadramento também é recusada
        incomplete_identity = dict(base_identity)
        incomplete_identity["framing_mode"] = "fit"
        res_incomplete = publish_confirmed(
            self.conn,
            incomplete_identity,
            uploader=lambda s, t, m: (
                uploads.append(str(s)) or type("S", (), {"pk": "1"})()
            ),
            video_dir=self.vdir,
            work_dir=self.wdir,
            thumb_dir=self.tdir,
            lock_path=self.lock_path,
        )
        self.assertFalse(res_incomplete["ok"])
        self.assertEqual(res_incomplete["code"], "framed_copy_invalid")
        self.assertEqual(uploads, [])

        # Tarefa agendada nunca escolhe recorte nem reutiliza cópia da pasta framed
        with (
            patch.object(stories, "VIDEO_DIR", self.vdir),
            patch.object(stories, "WORK_DIR", self.wdir),
            patch.object(stories, "DRIVE_ENABLED", False),
            patch.object(stories, "POST_TIME", "09:00"),
            patch.object(
                stories,
                "local_now",
                return_value=datetime(2026, 12, 2, 9, 0, tzinfo=TZ),
            ),
        ):
            stories.publish(
                self.conn,
                scheduled=True,
                cl_factory=lambda: type(
                    "C",
                    (),
                    {"video_upload_to_story": lambda *a, **kw: uploads.append("sched")},
                )(),
            )
        self.assertEqual(uploads, [])

        # Confirmação válida da cópia renderizada publica 1 vez e consome o item original da fila
        approved_identity = dict(base_identity)
        approved_identity["framed_copy_path"] = str(fill_copy.copy_path)
        approved_identity["framed_copy_sha256"] = fill_copy.copy_sha256
        approved_identity["framing_mode"] = fill_copy.mode
        res_ok = publish_confirmed(
            self.conn,
            approved_identity,
            uploader=lambda s, t, m: (
                uploads.append(str(s)) or type("S", (), {"pk": "pk-framed-1"})()
            ),
            clock=Clock(lambda: datetime(2026, 12, 3, 10, 0, tzinfo=TZ)),
            video_dir=self.vdir,
            work_dir=self.wdir,
            thumb_dir=self.tdir,
            lock_path=self.lock_path,
        )
        self.assertTrue(res_ok["ok"])
        self.assertEqual(len(uploads), 1)
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM cycle_items WHERE cycle_id=?", (cid,)
            ).fetchone()[0],
            1,
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT status FROM cycle_items WHERE cycle_id=?", (cid,)
            ).fetchone()["status"],
            "posted",
        )

    def test_concurrent_pause_resume_and_uncertain_block(self) -> None:
        (self.vdir / "cp1.mp4").write_bytes(b"cp-1")
        (self.vdir / "cp2.mp4").write_bytes(b"cp-2")
        stories.sync_files(self.conn, self.vdir)
        with self.conn:
            cid = stories.ensure_cycle(self.conn)
            vid = self.conn.execute(
                "SELECT video_id FROM cycle_items WHERE cycle_id=? ORDER BY position LIMIT 1",
                (cid,),
            ).fetchone()["video_id"]
            self.conn.execute(
                """INSERT INTO attempts(local_day, cycle_id, video_id, status, started_at, origin)
                   VALUES('2026-12-01', ?, ?, 'unknown', '2026-12-01T12:00:00+00:00', 'scheduled')""",
                (cid, vid),
            )

        # Pausa e retomada nunca contornam bloqueio por resultado incerto
        set_pause_until(
            self.conn,
            "2026-12-10",
            clock=Clock(lambda: datetime(2026, 12, 2, 10, 0, tzinfo=TZ)),
        )
        clear_pause(
            self.conn, clock=Clock(lambda: datetime(2026, 12, 2, 10, 5, tzinfo=TZ))
        )
        snap = get_dashboard_snapshot(
            self.conn,
            video_dir=self.vdir,
            clock=Clock(lambda: datetime(2026, 12, 2, 10, 10, tzinfo=TZ)),
            probe_media=False,
            schedule_inspector=lambda: {
                "supported": True,
                "exists": False,
                "enabled": False,
                "task_name": "T",
            },
            session_path=self.session_path,
        )
        blocked = publish_confirmed(
            self.conn,
            snap["next_candidate"]["identity"],
            allow_during_pause=True,
            uploader=lambda s, t, m: type("S", (), {"pk": "never"})(),
            clock=Clock(lambda: datetime(2026, 12, 2, 10, 10, tzinfo=TZ)),
            video_dir=self.vdir,
            work_dir=self.wdir,
            thumb_dir=self.tdir,
            lock_path=self.lock_path,
        )
        self.assertFalse(blocked["ok"])
        self.assertEqual(blocked["code"], "uncertain_attempt")

        # Remove bloqueio para testar concorrência entre pausa/retomada e envios
        with self.conn:
            self.conn.execute("DELETE FROM attempts WHERE status='unknown'")
        probe_ok = {
            "format": {"duration": "10.0", "size": "1000"},
            "streams": [
                {
                    "codec_type": "video",
                    "codec_name": "h264",
                    "width": 1080,
                    "height": 1920,
                }
            ],
        }
        snap2 = get_dashboard_snapshot(
            self.conn,
            video_dir=self.vdir,
            clock=Clock(lambda: datetime(2026, 12, 2, 10, 15, tzinfo=TZ)),
            probe_media=False,
            schedule_inspector=lambda: {
                "supported": True,
                "exists": False,
                "enabled": False,
                "task_name": "T",
            },
            session_path=self.session_path,
        )
        identity = snap2["next_candidate"]["identity"]
        uploads: list[str] = []
        up_lock = threading.Lock()
        barrier = threading.Barrier(3)
        fixed = datetime(2026, 12, 2, 10, 15, tzinfo=TZ)

        def fake_upload(staged, thumb, mode):
            with up_lock:
                uploads.append(staged.name)
            return type("S", (), {"pk": f"pk-c-{len(uploads)}"})()

        class FakeCl:
            def video_upload_to_story(self, staged, thumbnail=None, resize_mode=None):
                return fake_upload(staged, thumbnail, resize_mode)

        def t_pause_resume():
            c = stories.database(self.db_path)
            try:
                barrier.wait(timeout=5)
                set_pause_until(c, "2026-12-06", clock=Clock(lambda: fixed))
                clear_pause(c, clock=Clock(lambda: fixed + timedelta(seconds=1)))
            finally:
                c.close()

        thread_errors: list[Exception] = []

        def t_manual():
            c = stories.database(self.db_path)
            try:
                barrier.wait(timeout=5)
                # Lock ocupado (ex.: agendado pulando pela pausa) recusa na hora; o usuário tentaria de novo.
                for _ in range(500):
                    try:
                        publish_confirmed(
                            c,
                            identity,
                            allow_during_pause=True,
                            uploader=fake_upload,
                            clock=Clock(lambda: fixed),
                            video_dir=self.vdir,
                            work_dir=self.wdir,
                            thumb_dir=self.tdir,
                            lock_path=self.lock_path,
                        )
                        break
                    except Timeout:
                        time.sleep(0.01)
            except Exception as exc:  # noqa: BLE001  # concurrency test records lock/race errors without aborting join
                thread_errors.append(exc)
            finally:
                c.close()

        def t_scheduled():
            c = stories.database(self.db_path)
            try:
                barrier.wait(timeout=5)
                from filelock import FileLock

                with FileLock(str(self.lock_path), timeout=5):
                    stories.publish(c, scheduled=True, cl_factory=lambda: FakeCl())
            except Exception as exc:  # noqa: BLE001  # concurrency test records lock/race errors without aborting join
                thread_errors.append(exc)
            finally:
                c.close()

        with (
            patch.object(stories, "VIDEO_DIR", self.vdir),
            patch.object(stories, "WORK_DIR", self.wdir),
            patch.object(stories, "DRIVE_ENABLED", False),
            patch.object(stories, "POST_TIME", "09:00"),
            patch.object(stories, "local_now", return_value=fixed),
            patch.object(stories, "media_probe", return_value=probe_ok),
            patch.object(
                stories, "make_thumbnail", side_effect=lambda p, output_path=None: p
            ),
        ):
            threads = [
                threading.Thread(target=fn)
                for fn in (t_pause_resume, t_manual, t_scheduled)
            ]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=10)

        self.assertLessEqual(len(uploads), 1)
        self.assertEqual(len(uploads), 1)

    def test_framed_render_and_publish_probe_counts_and_corrupt_handling(self) -> None:
        horiz = _gen_synthetic_clip(
            self.vdir / "horiz_probe_count.mp4", 640, 360, duration=2.0, with_audio=True
        )
        stories.sync_files(self.conn, self.vdir)
        with self.conn:
            stories.ensure_cycle(self.conn)

        snap = get_dashboard_snapshot(
            self.conn,
            video_dir=self.vdir,
            probe_media=False,
            schedule_inspector=lambda: {
                "supported": True,
                "exists": False,
                "enabled": False,
                "task_name": "T",
            },
            session_path=self.session_path,
        )
        identity = dict(snap["next_candidate"]["identity"])

        real_probe = stories.media_probe
        probe_calls: list[Path] = []

        def counting_probe(path: Path) -> dict:
            probe_calls.append(path)
            return real_probe(path)

        with patch.object(stories, "media_probe", side_effect=counting_probe):
            framed = render_framed_copy(
                horiz,
                "fit",
                out_dir=self.fdir,
                original_sha256=identity["original_sha256"],
            )
            # 1 probe on source + 1 probe on rendered output (down from 5)
            self.assertEqual(len(probe_calls), 2)

            identity["framed_copy_path"] = str(framed.copy_path)
            identity["framed_copy_sha256"] = framed.copy_sha256
            identity["framing_mode"] = framed.mode

            res = publish_confirmed(
                self.conn,
                identity,
                uploader=lambda s, t, m: type("S", (), {"pk": "pk-framed-count"})(),
                clock=Clock(lambda: datetime(2026, 12, 4, 10, 0, tzinfo=TZ)),
                video_dir=self.vdir,
                work_dir=self.wdir,
                thumb_dir=self.tdir,
                lock_path=self.lock_path,
            )
            self.assertTrue(res["ok"])
            # 1 probe in publish_confirmed + 0 in stage_and_upload_attempt -> 3 total (down from 8)
            self.assertEqual(len(probe_calls), 3)

        # Corrupt framed copy probe error preserves 'framed_copy_invalid' before claim_one
        self._add_corrupt_test_video = _gen_synthetic_clip(
            self.vdir / "horiz_corrupt_check.mp4",
            640,
            360,
            duration=2.0,
            with_audio=True,
        )
        stories.sync_files(self.conn, self.vdir)
        with self.conn:
            stories.ensure_cycle(self.conn)
        snap2 = get_dashboard_snapshot(
            self.conn,
            video_dir=self.vdir,
            probe_media=False,
            clock=Clock(lambda: datetime(2026, 12, 5, 10, 0, tzinfo=TZ)),
            schedule_inspector=lambda: {
                "supported": True,
                "exists": False,
                "enabled": False,
                "task_name": "T",
            },
            session_path=self.session_path,
        )
        bad_identity = dict(snap2["next_candidate"]["identity"])
        bad_copy = self.fdir / "corrupt.mp4"
        bad_copy.write_bytes(b"not-a-valid-mp4")
        bad_identity["framed_copy_path"] = str(bad_copy)
        bad_identity["framed_copy_sha256"] = stories.sha256_file(bad_copy)
        bad_identity["framing_mode"] = "fit"

        attempts_before = self.conn.execute("SELECT COUNT(*) FROM attempts").fetchone()[
            0
        ]
        with patch.object(
            stories,
            "media_probe",
            side_effect=RuntimeError("ffprobe rejeitou o arquivo"),
        ):
            res_bad = publish_confirmed(
                self.conn,
                bad_identity,
                uploader=lambda s, t, m: type("S", (), {"pk": "never"})(),
                clock=Clock(lambda: datetime(2026, 12, 5, 10, 0, tzinfo=TZ)),
                video_dir=self.vdir,
                work_dir=self.wdir,
                thumb_dir=self.tdir,
                lock_path=self.lock_path,
            )
        self.assertFalse(res_bad["ok"])
        self.assertEqual(res_bad["code"], "framed_copy_invalid")
        self.assertIn("ffprobe rejeitou o arquivo", res_bad["message"])
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM attempts").fetchone()[0],
            attempts_before,
        )

    def test_cleanup_abandoned_copies_protects_active_framed_attempts_by_original_hash(
        self,
    ) -> None:
        self.fdir.mkdir(parents=True, exist_ok=True)
        (self.vdir / "claimed_vid.mp4").write_bytes(b"original-claimed-video-bytes")
        (self.vdir / "unknown_vid.mp4").write_bytes(b"original-unknown-video-bytes")
        (self.vdir / "other_vid.mp4").write_bytes(b"original-other-video-bytes")
        stories.sync_files(self.conn, self.vdir)
        videos = {
            r["filename"]: (r["id"], r["sha256"])
            for r in self.conn.execute(
                "SELECT id, filename, sha256 FROM videos"
            ).fetchall()
        }
        claimed_id, claimed_orig_sha = videos["claimed_vid.mp4"]
        unknown_id, unknown_orig_sha = videos["unknown_vid.mp4"]
        _other_id, other_orig_sha = videos["other_vid.mp4"]

        claimed_copy = self.fdir / f"{claimed_orig_sha[:12]}_fill_1700000001000.mp4"
        unknown_copy = self.fdir / f"{unknown_orig_sha[:12]}_fill_1700000002000.mp4"
        other_copy = self.fdir / f"{other_orig_sha[:12]}_fill_1700000003000.mp4"
        claimed_copy.write_bytes(b"rendered-claimed-copy-bytes")
        unknown_copy.write_bytes(b"rendered-unknown-copy-bytes")
        other_copy.write_bytes(b"rendered-other-copy-bytes")

        claimed_copy_sha = stories.sha256_file(claimed_copy)
        unknown_copy_sha = stories.sha256_file(unknown_copy)
        self.assertNotEqual(claimed_copy_sha[:12], claimed_orig_sha[:12])
        self.assertNotEqual(unknown_copy_sha[:12], unknown_orig_sha[:12])

        with self.conn:
            cid = stories.ensure_cycle(self.conn)
            self.conn.execute(
                """INSERT INTO attempts(local_day, cycle_id, video_id, status, started_at, origin, framed_copy_sha256)
                   VALUES(?,?,?,?,?,?,?)""",
                (
                    "2026-12-01",
                    cid,
                    claimed_id,
                    "claimed",
                    "2026-12-01T12:00:00+00:00",
                    "manual",
                    claimed_copy_sha,
                ),
            )
            self.conn.execute(
                """INSERT INTO attempts(local_day, cycle_id, video_id, status, started_at, origin, framed_copy_sha256)
                   VALUES(?,?,?,?,?,?,?)""",
                (
                    "2026-12-02",
                    cid,
                    unknown_id,
                    "unknown",
                    "2026-12-02T12:00:00+00:00",
                    "manual",
                    unknown_copy_sha,
                ),
            )

        # 1) Proteção sob expiração por max_age_seconds
        os.utime(claimed_copy, (1000, 1000))
        os.utime(unknown_copy, (1000, 1000))
        os.utime(other_copy, (1000, 1000))
        protected = get_protected_framed_hashes(self.conn)
        self.assertEqual(protected, {claimed_orig_sha, unknown_orig_sha})

        removed_age = cleanup_abandoned_copies(
            self.fdir,
            protected_hashes=protected,
            max_age_seconds=3600,
            max_keep=5,
            now_ts=200000.0,
        )
        self.assertEqual(removed_age, [other_copy])
        self.assertTrue(claimed_copy.exists())
        self.assertTrue(unknown_copy.exists())
        self.assertFalse(other_copy.exists())

        # 2) Proteção sob estouro de max_keep com arquivos mais novos + strings vazias ignoradas
        newer_files: list[Path] = []
        for idx in range(3):
            p = self.fdir / f"fffffffffff{idx}_fill_170000001{idx}000.mp4"
            p.write_bytes(f"newer-{idx}".encode())
            os.utime(p, (199000 + idx * 10, 199000 + idx * 10))
            newer_files.append(p)
        os.utime(claimed_copy, (198000, 198000))
        os.utime(unknown_copy, (198000, 198000))

        removed_keep = cleanup_abandoned_copies(
            self.fdir,
            protected_hashes=protected | {""},
            max_age_seconds=24 * 3600,
            max_keep=1,
            now_ts=200000.0,
        )
        self.assertTrue(claimed_copy.exists())
        self.assertTrue(unknown_copy.exists())
        self.assertTrue(newer_files[-1].exists())
        self.assertEqual(set(removed_keep), {newer_files[0], newer_files[1]})

        # 3) Remoção após transição de status para posted e failed
        with self.conn:
            self.conn.execute(
                "UPDATE attempts SET status='posted' WHERE video_id=?", (claimed_id,)
            )
            self.conn.execute(
                "UPDATE attempts SET status='failed' WHERE video_id=?", (unknown_id,)
            )
        self.assertEqual(get_protected_framed_hashes(self.conn), set())

        os.utime(claimed_copy, (1000, 1000))
        os.utime(unknown_copy, (1000, 1000))
        removed_after = cleanup_abandoned_copies(
            self.fdir,
            protected_hashes=get_protected_framed_hashes(self.conn),
            max_age_seconds=3600,
            max_keep=5,
            now_ts=200000.0,
        )
        self.assertEqual(set(removed_after), {claimed_copy, unknown_copy})
        self.assertFalse(claimed_copy.exists())
        self.assertFalse(unknown_copy.exists())


if __name__ == "__main__":
    unittest.main()
