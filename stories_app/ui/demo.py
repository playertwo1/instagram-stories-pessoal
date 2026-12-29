"""Fixtures sintéticos e backend isolado para o modo --demo."""

from __future__ import annotations

import subprocess
from pathlib import Path

from stories_app.core.queries import database, ensure_cycle
from stories_app.core.sync import sync_files
from stories_app.health import HealthService
from stories_app.ui.backend import AppBackend


def schedule_demo() -> dict:
    """Estado simulado do Agendador de Tarefas para o modo --demo."""
    return {
        "supported": True,
        "task_name": "InstagramStoriesPessoal (Demo)",
        "exists": True,
        "enabled": True,
        "state": "Ready",
        "last_run_at": None,
        "next_run_at": "09:00 (simulado)",
        "last_result": 0,
        "timezone_mismatch": False,
        "stale": False,
        "error": None,
    }


def make_synthetic_mp4(
    dest: Path,
    width: int = 1080,
    height: int = 1920,
    color: str = "#3a2d4c",
    *,
    duration: int | float = 2,
    fps: int = 30,
    preset: str | None = None,
    faststart: bool = False,
    strict: bool = False,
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
        f"color=c={color}:s={width}x{height}:d={duration}:r={fps}",
        "-f",
        "lavfi",
        "-i",
        "anullsrc=r=44100:cl=stereo",
        "-t",
        str(duration),
        "-c:v",
        "libx264",
    ]
    if preset:
        cmd.extend(["-preset", preset])
    cmd.extend(["-pix_fmt", "yuv420p", "-c:a", "aac"])
    if faststart:
        cmd.extend(["-movflags", "+faststart"])
    cmd.append(str(dest))
    res = subprocess.run(cmd, check=False, capture_output=True, text=True, timeout=30)
    if res.returncode != 0:
        if strict:
            raise RuntimeError(f"ffmpeg falhou: {res.stderr}")
        dest.write_bytes(f"synthetic-{dest.name}".encode())
    return dest


def create_demo_backend(tmp_dir: Path) -> AppBackend:
    """Cria banco e vídeos sintéticos isolados para o modo --demo (zero conta/mídia real)."""
    vdir = tmp_dir / "cache"
    vdir.mkdir(parents=True, exist_ok=True)
    db_path = tmp_dir / "demo.sqlite3"
    conn = database(db_path)
    try:
        make_synthetic_mp4(vdir / "fim_de_tarde_demo.mp4", 1080, 1920, "#3a2d4c")
        make_synthetic_mp4(vdir / "praia_horizontal_demo.mp4", 1280, 720, "#26354a")
        make_synthetic_mp4(vdir / "depois_da_chuva_demo.mp4", 1080, 1920, "#1c332b")
    except (OSError, subprocess.SubprocessError):
        (vdir / "fim_de_tarde_demo.mp4").write_bytes(b"demo-video-1")
        (vdir / "praia_horizontal_demo.mp4").write_bytes(b"demo-video-2")
        (vdir / "depois_da_chuva_demo.mp4").write_bytes(b"demo-video-3")
    sync_files(conn, vdir)
    with conn:
        ensure_cycle(conn)
    conn.close()
    demo_env = tmp_dir / "demo.env"
    demo_env.write_text(
        "IG_USERNAME=conta_demo\nDRIVE_ENABLED=false\nPOST_TIME=09:00\nTIMEZONE=America/Sao_Paulo\n",
        encoding="utf-8",
    )
    demo_vault: dict[tuple[str, str], str] = {}  # cofre simulado: nada vai ao Windows
    demo_health = HealthService(
        env_path=demo_env,
        video_dir=vdir,
        state_dir=tmp_dir / "state",
        session_path=tmp_dir / "no_session.json",
        db_path=db_path,
        stories_module=None,
        schedule_inspector=schedule_demo,
        password_get=lambda svc, user: demo_vault.get((svc, user)),
        password_set=lambda svc, user, pwd: demo_vault.__setitem__((svc, user), pwd),
        login_fn=None,
        enable_active=False,
    )
    return AppBackend(
        health_service=demo_health,
        db_path=db_path,
        video_dir=vdir,
        work_dir=tmp_dir / "work",
        thumb_dir=tmp_dir / "thumbs",
        lock_path=tmp_dir / "demo.lock",
        session_path=tmp_dir / "no_session.json",
        drive_sync_fn=lambda: None,
        uploader=lambda staged, thumb, mode: type(
            "FakeStory", (), {"pk": "demo-story-001"}
        )(),
        schedule_inspector=schedule_demo,
        startup_toggle_fn=lambda enabled: enabled,
        is_demo=True,
    )
