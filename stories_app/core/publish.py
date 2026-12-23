"""Pipeline unificado de publicação de Stories e resolução de tentativas incertas."""

from __future__ import annotations

import getpass
import os
import shutil
import sqlite3
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from stories_app.sanitizer import classify_error

from .config import RuntimeConfig, get_runtime_config, local_now, now_utc
from .media import (
    make_thumbnail,
    media_probe,
    media_probe_and_validate,
    video_display_dimensions,
)
from .queries import copy_and_sha256, find_resolvable_attempt, mark_result, sha256_file

MANUAL_POSTED_STORY_PK = "confirmado-manualmente"
RESOLUTION_NOTE_POSTED = "Confirmado manualmente após verificação no aplicativo"
RESOLUTION_NOTE_NOT_POSTED = "Confirmado manualmente como não publicado"


class StoryUploadClient(Protocol):
    def video_upload_to_story(
        self,
        path: Path,
        *,
        thumbnail: Path | None = None,
        resize_mode: str = ...,
    ) -> object: ...


@dataclass
class PublishResult:
    ok: bool
    status: str  # 'posted' | 'failed' | 'unknown'
    attempt_id: int
    story_pk: str | None = None
    filename: str | None = None
    cycle_id: int | None = None
    observed_hhmm: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    raw_error: str | None = None


@dataclass
class ResolveResult:
    ok: bool
    found: bool
    status: str | None = None  # 'posted' | 'failed'
    attempt_id: int | None = None
    message: str = ""


def auth_client(
    *,
    interactive: bool = False,
    code_provider: Callable[[], str | None] | None = None,
    config: RuntimeConfig | None = None,
):
    cfg = config or get_runtime_config()
    username = os.getenv("IG_USERNAME", "").strip()
    if not username:
        raise RuntimeError("Configure IG_USERNAME no .env (sem arroba).")
    import keyring

    password = keyring.get_password("InstagramStoriesPessoal", username)
    if not password:
        raise RuntimeError(
            "Senha ausente no Gerenciador de Credenciais. Execute set-password."
        )
    from instagrapi import (
        Client,  # carregamento tardio permite simular sem acessar Instagram
    )
    from instagrapi.exceptions import TwoFactorRequired

    cl = Client()
    if cfg.session_path.exists():
        cl.load_settings(cfg.session_path)
    try:
        cl.login(username, password)
    except TwoFactorRequired:
        if code_provider is not None:
            raw_code = code_provider()
            code = (raw_code or "").strip()
            if not code:
                raise RuntimeError("Código 2FA não informado.")
            cl.login(username, password, verification_code=code)
        else:
            if not interactive or not sys.stdin.isatty():
                raise
            code = getpass.getpass("Código 2FA do Instagram: ").strip()
            if not code:
                raise RuntimeError("Código 2FA não informado.")
            cl.login(username, password, verification_code=code)
    cl.dump_settings(cfg.session_path)
    try:
        cfg.session_path.chmod(0o600)
    except OSError:
        pass
    return cl


def execute_staged_publish(
    conn: sqlite3.Connection,
    *,
    attempt_id: int,
    upload_source: Path,
    expected_sha256: str,
    start_local_day: str,
    filename: str,
    cycle_id: int | None = None,
    config: RuntimeConfig | None = None,
    work_dir: Path | None = None,
    thumb_output: Path | None = None,
    local_now_fn: Callable[[], datetime] | None = None,
    probe_fn: Callable[[Path], dict] | None = None,
    pre_probed_data: dict | None = None,
    pre_staged_path: Path | None = None,
    thumbnail_fn: Callable[..., Path] | None = None,
    sha256_fn: Callable[[Path], str] | None = None,
    uploader: Callable[[Path, Path, str], object] | None = None,
    cl_factory: Callable[[], StoryUploadClient] | None = None,
    auth_client_fn: Callable[[], StoryUploadClient] | None = None,
) -> PublishResult:
    """Executa staging, verificação SHA-256, validação em passagem única, upload e transição de estado."""
    cfg = config or get_runtime_config()
    wdir = work_dir or cfg.work_dir
    wdir.mkdir(parents=True, exist_ok=True)
    staged = wdir / f"{attempt_id}.mp4"
    now_loc_fn = local_now_fn or (lambda: local_now(cfg.timezone))
    custom_sha256_fn = (
        sha256_fn if (sha256_fn is not None and sha256_fn is not sha256_file) else None
    )
    probe = probe_fn or media_probe
    make_thumb = thumbnail_fn or (
        lambda p, output_path=None: make_thumbnail(
            p, output_path=output_path, config=cfg
        )
    )

    cl: StoryUploadClient | None = None
    try:
        if pre_staged_path is not None:
            if pre_staged_path != staged:
                pre_staged_path.replace(staged)
            if (
                custom_sha256_fn is not None
                and custom_sha256_fn(staged) != expected_sha256
            ):
                raise RuntimeError(
                    "Integridade da cópia de trabalho falhou (SHA-256 divergente)."
                )
        elif custom_sha256_fn is not None:
            shutil.copy2(upload_source, staged)
            if custom_sha256_fn(staged) != expected_sha256:
                raise RuntimeError(
                    "Integridade da cópia de trabalho falhou (SHA-256 divergente)."
                )
        else:
            if copy_and_sha256(upload_source, staged) != expected_sha256:
                raise RuntimeError(
                    "Integridade da cópia de trabalho falhou (SHA-256 divergente)."
                )
        probe_data, problems = media_probe_and_validate(
            staged, probe_data=pre_probed_data, probe_fn=probe
        )
        if problems:
            raise RuntimeError(
                "Vídeo fora do perfil recomendado: " + "; ".join(problems)
            )
        assert probe_data is not None
        video = next(
            stream
            for stream in probe_data["streams"]
            if stream.get("codec_type") == "video"
        )
        w, h, _ = video_display_dimensions(video)
        resize_mode = "fill" if w * 16 == h * 9 else "fit"
        thumbnail = make_thumb(staged, output_path=thumb_output)
        if uploader is None:
            if cl_factory is not None:
                cl = cl_factory()
            elif auth_client_fn is not None:
                cl = auth_client_fn()
            else:
                cl = auth_client(config=cfg)
    except Exception as exc:  # noqa: BLE001  # boundary: pre-upload preparation/auth failure must mark attempt failed
        code, msg = classify_error(exc)
        fin_utc = now_loc_fn().astimezone(UTC).isoformat(timespec="seconds")
        mark_result(
            conn,
            attempt_id,
            "failed",
            error=msg,
            finished_at=fin_utc,
            timezone_name=cfg.timezone,
        )
        staged.unlink(missing_ok=True)
        if pre_staged_path is not None and pre_staged_path != staged:
            pre_staged_path.unlink(missing_ok=True)
        return PublishResult(
            ok=False,
            status="failed",
            attempt_id=attempt_id,
            filename=filename,
            cycle_id=cycle_id,
            error_code=code,
            error_message=msg,
            raw_error=str(exc),
        )

    try:
        if uploader is not None:
            story = uploader(staged, thumbnail, resize_mode)
        else:
            assert cl is not None
            story = cl.video_upload_to_story(
                staged, thumbnail=thumbnail, resize_mode=resize_mode
            )
        pk = str(getattr(story, "pk", "") or "")
        if not pk:
            raise RuntimeError("A biblioteca não confirmou o identificador do Story.")
    except Exception as exc:  # noqa: BLE001  # boundary: uncertain upload result must never auto-retry
        # Não refazer upload automaticamente: o servidor pode ter publicado apesar do erro.
        end_loc = now_loc_fn()
        end_day = end_loc.date().isoformat()
        plausible_end = end_day if end_day != start_local_day else None
        code, msg = classify_error(exc)
        mark_result(
            conn,
            attempt_id,
            "unknown",
            error=msg,
            plausible_end_day=plausible_end,
            finished_at=end_loc.astimezone(UTC).isoformat(timespec="seconds"),
            timezone_name=cfg.timezone,
        )
        return PublishResult(
            ok=False,
            status="unknown",
            attempt_id=attempt_id,
            filename=filename,
            cycle_id=cycle_id,
            error_code=code,
            error_message=msg,
            raw_error=str(exc),
        )

    obs_loc = now_loc_fn()
    obs_utc = obs_loc.astimezone(UTC).isoformat(timespec="seconds")
    mark_result(
        conn,
        attempt_id,
        "posted",
        story_pk=pk,
        observed_at=obs_utc,
        observed_local_day=obs_loc.date().isoformat(),
        finished_at=obs_utc,
        timezone_name=cfg.timezone,
    )
    staged.unlink(missing_ok=True)
    return PublishResult(
        ok=True,
        status="posted",
        attempt_id=attempt_id,
        story_pk=pk,
        filename=filename,
        cycle_id=cycle_id,
        observed_hhmm=obs_loc.strftime("%H:%M"),
    )


def resolve_uncertain_attempt(
    conn: sqlite3.Connection,
    resolution: str,
    *,
    attempt_id: int | None = None,
    observed_local_day: str | None = None,
    work_dir: Path | None = None,
    config: RuntimeConfig | None = None,
    when_utc: str | None = None,
) -> ResolveResult:
    """Resolve tentativa incerta garantindo finished_at, resolved_at, nota padrão e remoção do staging."""
    if resolution not in ("posted", "not-posted"):
        raise ValueError("Resolução inválida")
    cfg = config or get_runtime_config()
    wdir = work_dir or cfg.work_dir
    row = find_resolvable_attempt(conn, attempt_id=attempt_id)
    if not row:
        return ResolveResult(
            ok=False, found=False, message="Tentativa não encontrada ou já resolvida."
        )

    resolved_id = int(row["id"])
    res_utc = when_utc or now_utc()
    if resolution == "posted":
        mark_result(
            conn,
            resolved_id,
            "posted",
            story_pk=MANUAL_POSTED_STORY_PK,
            observed_local_day=observed_local_day,
            finished_at=res_utc,
            resolved_at=res_utc,
            resolution_note=RESOLUTION_NOTE_POSTED,
            timezone_name=cfg.timezone,
        )
        (wdir / f"{resolved_id}.mp4").unlink(missing_ok=True)
        return ResolveResult(
            ok=True,
            found=True,
            status="posted",
            attempt_id=resolved_id,
            message="Tentativa confirmada como publicada.",
        )

    mark_result(
        conn,
        resolved_id,
        "failed",
        error=RESOLUTION_NOTE_NOT_POSTED,
        finished_at=res_utc,
        resolved_at=res_utc,
        resolution_note=RESOLUTION_NOTE_NOT_POSTED,
        timezone_name=cfg.timezone,
    )
    (wdir / f"{resolved_id}.mp4").unlink(missing_ok=True)
    return ResolveResult(
        ok=True,
        found=True,
        status="failed",
        attempt_id=resolved_id,
        message="Tentativa marcada como não publicada; vídeo voltou à fila.",
    )
