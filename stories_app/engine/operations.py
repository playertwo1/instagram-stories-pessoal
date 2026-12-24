"""Orquestração de sincronização, publicação confirmada e resolução de tentativas."""

from __future__ import annotations

import secrets
import sqlite3
import stat
from collections.abc import Callable
from pathlib import Path

from filelock import FileLock

from ..core.config import RuntimeConfig, current_profile_name
from ..core.media import media_probe_and_validate as _core_media_probe_and_validate
from ..core.publish import (
    PublishResult,
    StoryUploadClient,
    execute_staged_publish,
    resolve_uncertain_attempt,
)
from ..core.queries import (
    claim_one,
    copy_and_sha256,
    current_cycle,
    find_posted_for_day,
    find_stuck_attempt,
    next_video,
    sha256_file,
)
from ..core.sync import run_sync_sequence
from ..core.sync import sync_files as _core_sync_files
from .pause import get_pause_state
from .runtime import (
    Clock,
    _resolve_auth_client_fn,
    _resolve_config,
    _resolve_drive_sync_fn,
    _resolve_make_thumbnail_fn,
    _resolve_media_probe_fn,
)


def sync_queue(
    conn: sqlite3.Connection,
    *,
    video_dir: Path | None = None,
    lock_path: Path | None = None,
    drive_sync_fn: Callable[[], None] | None = None,
    clock: Clock | None = None,
    config: RuntimeConfig | None = None,
) -> dict:
    """Sincroniza Drive -> cache e atualiza inventário sob lock, preservando cache em erro de rede."""
    cfg = _resolve_config(config)
    clk = clock or Clock(timezone_name=cfg.timezone)
    vdir = video_dir or cfg.video_dir
    lpath = lock_path or (cfg.state_dir / "process.lock")
    lpath.parent.mkdir(parents=True, exist_ok=True)
    sync_fn = drive_sync_fn or _resolve_drive_sync_fn(cfg)
    with FileLock(str(lpath), timeout=0):
        res = run_sync_sequence(
            conn,
            config=cfg,
            video_dir=vdir,
            drive_sync_fn=sync_fn,
            sync_files_fn=lambda c, folder: _core_sync_files(c, folder, config=cfg),
            when_utc_fn=clk.utc_now_iso,
            sanitize_errors=True,
            reraise=False,
        )
    if res.ok:
        return {
            "ok": True,
            "count": res.count,
            "message": f"Fila atualizada: {res.count} vídeo(s) no cache.",
        }
    return {"ok": False, "code": res.error_code, "message": res.error_message}


def _validate_publish_preconditions(
    conn: sqlite3.Connection,
    candidate_identity: dict,
    *,
    account: str,
    today: str,
    allow_during_pause: bool,
    clock: Clock,
    config: RuntimeConfig,
) -> tuple[sqlite3.Row | None, dict | None]:
    """Valida bloqueios de tentativa incerta, pausa, postagem diária, conta e identidade do candidato."""
    stuck = find_stuck_attempt(conn)
    if stuck:
        return None, {
            "ok": False,
            "code": "uncertain_attempt",
            "attempt_id": stuck["id"],
            "message": "Há uma publicação com resultado incerto aguardando verificação no Instagram.",
        }

    pause_state = get_pause_state(conn, profile=account, clock=clock, config=config)
    if pause_state["active"] and not allow_during_pause:
        return None, {
            "ok": False,
            "code": "paused_confirmation_required",
            "message": f"O agendamento está pausado até {pause_state['pause_until_display']}. Confirme que deseja publicar agora mantendo a pausa.",
        }

    if find_posted_for_day(conn, today) is not None:
        return None, {
            "ok": False,
            "code": "already_posted_today",
            "message": "Já existe um Story publicado e confirmado hoje.",
        }

    if candidate_identity.get("account") != account:
        return None, {
            "ok": False,
            "code": "account_changed",
            "message": "A conta de destino mudou após a prévia. Atualize e confirme novamente.",
        }

    cycle_id = current_cycle(conn)
    item = next_video(conn, cycle_id) if cycle_id is not None else None
    if (
        item is None
        or cycle_id != candidate_identity.get("cycle_id")
        or item["video_id"] != candidate_identity.get("video_id")
        or item["position"] != candidate_identity.get("position")
        or item["sha256"] != candidate_identity.get("original_sha256")
    ):
        return None, {
            "ok": False,
            "code": "candidate_changed",
            "message": "O próximo vídeo da fila mudou após a prévia. Nenhuma publicação foi feita; confira o novo vídeo.",
        }
    return item, None


def _resolve_upload_source(
    candidate_identity: dict,
    item: sqlite3.Row,
    video_dir: Path,
    work_dir: Path,
    probe_fn: Callable[[Path], dict],
) -> tuple[
    tuple[Path, str, str | None, str | None, dict | None, Path] | None, dict | None
]:
    """Verifica existência, integridade e faz staging pré-claim em passagem única."""
    source = video_dir / item["filename"]
    try:
        src_stat = source.stat()
    except OSError:
        src_stat = None
    if src_stat is None or not stat.S_ISREG(src_stat.st_mode):
        return None, {
            "ok": False,
            "code": "source_missing",
            "message": "O arquivo original não está mais no cache local. Atualize a fila.",
        }

    framed_copy_path_raw = candidate_identity.get("framed_copy_path")
    framed_copy_sha = candidate_identity.get("framed_copy_sha256")
    framing_mode = candidate_identity.get("framing_mode")
    expected_orig_sha = candidate_identity.get("original_sha256")

    if framed_copy_path_raw or framed_copy_sha or framing_mode:
        item_keys = set(item.keys())
        db_size = item["file_size"] if "file_size" in item_keys else None
        db_mtime = item["mtime_ns"] if "mtime_ns" in item_keys else None
        if (
            db_size is not None
            and db_mtime is not None
            and src_stat.st_size == db_size
            and src_stat.st_mtime_ns == db_mtime
        ):
            actual_orig_sha = item["sha256"]
        else:
            actual_orig_sha = sha256_file(source)
        if actual_orig_sha != expected_orig_sha:
            return None, {
                "ok": False,
                "code": "source_modified",
                "message": "O arquivo foi modificado após a prévia. Atualize e confirme novamente.",
            }

        if (
            not framed_copy_path_raw
            or not framed_copy_sha
            or framing_mode not in ("fit", "fill")
        ):
            return None, {
                "ok": False,
                "code": "framed_copy_invalid",
                "message": "Referência de cópia enquadrada incompleta ou inválida. Gere a cópia novamente.",
            }
        framed_path = Path(framed_copy_path_raw)
        if not framed_path.is_file():
            return None, {
                "ok": False,
                "code": "framed_copy_missing",
                "message": "A cópia enquadrada não existe mais. Gere a cópia novamente antes de enviar.",
            }

        work_dir.mkdir(parents=True, exist_ok=True)
        temp_staged = work_dir / f".staging_{secrets.token_hex(8)}.mp4"
        try:
            actual_framed_sha = copy_and_sha256(framed_path, temp_staged)
            if actual_framed_sha != framed_copy_sha:
                temp_staged.unlink(missing_ok=True)
                return None, {
                    "ok": False,
                    "code": "framed_copy_modified",
                    "message": "A cópia enquadrada foi alterada após a geração. Gere e confirme novamente.",
                }
            framed_probe_data, framed_issues = _core_media_probe_and_validate(
                framed_path, probe_fn=probe_fn
            )
            if framed_issues:
                temp_staged.unlink(missing_ok=True)
                return None, {
                    "ok": False,
                    "code": "framed_copy_invalid",
                    "message": "Cópia enquadrada inválida: " + "; ".join(framed_issues),
                }
        except Exception:
            temp_staged.unlink(missing_ok=True)
            raise

        return (
            framed_path,
            framed_copy_sha,
            framed_copy_sha,
            framing_mode,
            framed_probe_data,
            temp_staged,
        ), None

    work_dir.mkdir(parents=True, exist_ok=True)
    temp_staged = work_dir / f".staging_{secrets.token_hex(8)}.mp4"
    try:
        actual_orig_sha = copy_and_sha256(source, temp_staged)
        if actual_orig_sha != expected_orig_sha:
            temp_staged.unlink(missing_ok=True)
            return None, {
                "ok": False,
                "code": "source_modified",
                "message": "O arquivo foi modificado após a prévia. Atualize e confirme novamente.",
            }
    except Exception:
        temp_staged.unlink(missing_ok=True)
        raise

    return (source, actual_orig_sha, None, None, None, temp_staged), None


def _publish_result_to_contract(result: PublishResult) -> dict:
    """Converte PublishResult do núcleo para o dicionário de contrato V1/V2."""
    if result.ok:
        return {
            "ok": True,
            "status": "posted",
            "attempt_id": result.attempt_id,
            "story_pk": result.story_pk,
            "filename": result.filename,
            "observed_hhmm": result.observed_hhmm,
            "message": f"Publicado: {result.filename}",
        }
    if result.status == "unknown":
        return {
            "ok": False,
            "code": "uncertain_result",
            "status": "unknown",
            "attempt_id": result.attempt_id,
            "message": "Não foi possível confirmar a publicação. Confira no aplicativo oficial do Instagram.",
            "detail_code": result.error_code,
        }
    return {
        "ok": False,
        "code": result.error_code,
        "status": "failed",
        "attempt_id": result.attempt_id,
        "message": result.error_message,
    }


def publish_confirmed(
    conn: sqlite3.Connection,
    candidate_identity: dict,
    *,
    allow_during_pause: bool = False,
    do_sync: bool = False,
    drive_sync_fn: Callable[[], None] | None = None,
    uploader: Callable[[Path, Path, str], object] | None = None,
    cl_factory: Callable[[], StoryUploadClient] | None = None,
    clock: Clock | None = None,
    video_dir: Path | None = None,
    work_dir: Path | None = None,
    thumb_dir: Path | None = None,
    lock_path: Path | None = None,
    config: RuntimeConfig | None = None,
) -> dict:
    """Executa publicação manual estritamente vinculada ao candidato visto na prévia."""
    cfg = _resolve_config(config)
    clk = clock or Clock(timezone_name=cfg.timezone)
    vdir = video_dir or cfg.video_dir
    wdir = work_dir or cfg.work_dir
    lpath = lock_path or (cfg.state_dir / "process.lock")
    lpath.parent.mkdir(parents=True, exist_ok=True)
    probe_fn = _resolve_media_probe_fn()

    with FileLock(str(lpath), timeout=0):
        if do_sync:
            sync_res = run_sync_sequence(
                conn,
                config=cfg,
                video_dir=vdir,
                drive_sync_fn=drive_sync_fn or _resolve_drive_sync_fn(cfg),
                sync_files_fn=lambda c, folder: _core_sync_files(c, folder, config=cfg),
                when_utc_fn=clk.utc_now_iso,
                sanitize_errors=True,
                reraise=False,
            )
            if not sync_res.ok:
                return {
                    "ok": False,
                    "code": sync_res.error_code,
                    "message": sync_res.error_message,
                }

        now_loc = clk.local_now()
        today = now_loc.date().isoformat()
        account = current_profile_name()

        item, pre_err = _validate_publish_preconditions(
            conn,
            candidate_identity,
            account=account,
            today=today,
            allow_during_pause=allow_during_pause,
            clock=clk,
            config=cfg,
        )
        if pre_err is not None:
            return pre_err
        assert item is not None

        resolved_source, src_err = _resolve_upload_source(
            candidate_identity, item, vdir, wdir, probe_fn
        )
        if src_err is not None:
            return src_err
        assert resolved_source is not None
        (
            upload_source,
            expected_upload_sha,
            framed_copy_sha,
            framing_mode,
            pre_probed_data,
            temp_staged,
        ) = resolved_source

        try:
            claim = claim_one(
                conn,
                today,
                scheduled=False,
                origin="manual",
                started_at=clk.utc_now_iso(),
                profile=account,
                allow_during_pause=allow_during_pause,
                framed_copy_sha256=framed_copy_sha,
                framing_mode=framing_mode,
            )
            if claim is None:
                temp_staged.unlink(missing_ok=True)
                return {
                    "ok": False,
                    "code": "not_eligible",
                    "message": "Nenhum vídeo elegível para publicar hoje.",
                }
            attempt_id, _ = claim
            staged_path = wdir / f"{attempt_id}.mp4"
            temp_staged.replace(staged_path)
        except Exception:
            temp_staged.unlink(missing_ok=True)
            raise

        thumb_out = (thumb_dir / f"{attempt_id}.jpg") if thumb_dir else None
        result = execute_staged_publish(
            conn,
            attempt_id=attempt_id,
            upload_source=upload_source,
            expected_sha256=expected_upload_sha,
            start_local_day=today,
            filename=item["filename"],
            cycle_id=item["cycle_id"],
            config=cfg,
            work_dir=wdir,
            thumb_output=thumb_out,
            local_now_fn=clk.local_now,
            probe_fn=probe_fn,
            pre_probed_data=pre_probed_data,
            pre_staged_path=staged_path,
            thumbnail_fn=_resolve_make_thumbnail_fn(cfg),
            uploader=uploader,
            cl_factory=cl_factory,
            auth_client_fn=_resolve_auth_client_fn(cfg),
        )
        return _publish_result_to_contract(result)


def resolve_attempt(
    conn: sqlite3.Connection,
    attempt_id: int,
    resolution: str,
    *,
    observed_local_day: str | None = None,
    work_dir: Path | None = None,
    clock: Clock | None = None,
    config: RuntimeConfig | None = None,
) -> dict:
    """Resolve tentativa específica após verificação humana explícita no Instagram."""
    cfg = _resolve_config(config)
    clk = clock or Clock(timezone_name=cfg.timezone)
    res = resolve_uncertain_attempt(
        conn,
        resolution,
        attempt_id=attempt_id,
        observed_local_day=observed_local_day,
        work_dir=work_dir or cfg.work_dir,
        config=cfg,
        when_utc=clk.utc_now_iso(),
    )
    if not res.ok:
        return {"ok": False, "message": res.message}
    return {
        "ok": True,
        "status": res.status,
        "attempt_id": res.attempt_id,
        "message": res.message,
    }


def get_protected_framed_hashes(conn: sqlite3.Connection) -> set[str]:
    """Retorna hashes SHA-256 dos vídeos originais com tentativas enquadradas ativas ou incertas."""
    rows = conn.execute(
        """
        SELECT v.sha256
        FROM attempts a
        JOIN videos v ON v.id = a.video_id
        WHERE a.status IN ('claimed', 'unknown')
          AND a.framed_copy_sha256 IS NOT NULL
        """
    ).fetchall()
    return {str(r["sha256"]) for r in rows if r["sha256"]}
