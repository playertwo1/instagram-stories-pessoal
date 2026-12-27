"""Leitura não destrutiva do Agendador de Tarefas do Windows e inicialização opcional."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from .sanitizer import sanitize_text

TASK_NAME = "InstagramStoriesPessoal"
RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE_NAME = "InstagramStoriesPessoalTray"
DEFAULT_TASK_CACHE_TTL_SECONDS = 300.0
_HHMM_RE = re.compile(r"([01]\d|2[0-3]):[0-5]\d")

_TASK_CACHE_LOCK = threading.Lock()
_TASK_CACHE: dict[tuple[str, str, str], tuple[float, dict]] = {}


def build_schedule_status(
    *,
    supported: bool,
    task_name: str = TASK_NAME,
    exists: bool = False,
    enabled: bool = False,
    state: str = "unknown",
    last_run_at: str | None = None,
    next_run_at: str | None = None,
    last_result: int | None = None,
    timezone_mismatch: bool = False,
    system_timezone: str | None = None,
    expected_timezone: str | None = None,
    scheduled_time: str | None = None,
    time_mismatch: bool = False,
    stale: bool = False,
    error: str | None = None,
) -> dict:
    """Monta o dicionário canônico de 15 chaves do estado da tarefa agendada."""
    return {
        "supported": supported,
        "task_name": task_name,
        "exists": exists,
        "enabled": enabled,
        "state": state,
        "last_run_at": last_run_at,
        "next_run_at": next_run_at,
        "last_result": last_result,
        "timezone_mismatch": timezone_mismatch,
        "system_timezone": system_timezone,
        "expected_timezone": expected_timezone,
        "scheduled_time": scheduled_time,
        "time_mismatch": time_mismatch,
        "stale": stale,
        "error": error,
    }


def invalidate_windows_task_cache(task_name: str | None = None) -> None:
    """Limpa entradas em cache de inspect_windows_task (todas ou de uma tarefa específica)."""
    with _TASK_CACHE_LOCK:
        if task_name is None:
            _TASK_CACHE.clear()
        else:
            for key in [k for k in _TASK_CACHE if k[0] == task_name]:
                _TASK_CACHE.pop(key, None)


def _is_windows() -> bool:
    return os.name == "nt"


def _to_iso_or_none(value: object) -> str | None:
    if not value:
        return None
    text = str(value).strip()
    if not text or text.startswith(("0001-", "1999-")) or text == "N/A":
        return None
    return text


def _normalize_hhmm(value: object) -> str | None:
    if not value:
        return None
    text = str(value).strip()
    if _HHMM_RE.fullmatch(text):
        return text
    match = _HHMM_RE.search(text)
    return match.group(0) if match is not None else None


def inspect_windows_task(
    task_name: str = TASK_NAME,
    expected_timezone: str = "America/Sao_Paulo",
    *,
    expected_post_time: str | None = None,
    use_cache: bool = True,
    max_age_seconds: float = DEFAULT_TASK_CACHE_TTL_SECONDS,
    allow_subprocess: bool = True,
) -> dict:
    """Consulta somente leitura da tarefa agendada no Windows. Nunca cria nem altera tarefas."""
    norm_expected_time = _normalize_hhmm(expected_post_time)
    cache_key = (task_name, expected_timezone, norm_expected_time or "")
    now_mono = time.monotonic()
    if use_cache:
        with _TASK_CACHE_LOCK:
            cached = _TASK_CACHE.get(cache_key)
        if cached is not None:
            cached_at, cached_value = cached
            if (not allow_subprocess) or (now_mono - cached_at) < max_age_seconds:
                return dict(cached_value)

    tz_info = _inspect_timezone(expected_timezone)
    if not _is_windows():
        return build_schedule_status(
            supported=False,
            task_name=task_name,
            state="unavailable",
            timezone_mismatch=tz_info["mismatch"],
            system_timezone=tz_info["system_timezone"],
            expected_timezone=expected_timezone,
            stale=False,
        )
    if not allow_subprocess:
        return build_schedule_status(
            supported=True,
            task_name=task_name,
            state="unknown",
            timezone_mismatch=tz_info["mismatch"],
            system_timezone=tz_info["system_timezone"],
            expected_timezone=expected_timezone,
            stale=True,
        )
    ps_script = (
        f"$t = Get-ScheduledTask -TaskName '{task_name}' -ErrorAction SilentlyContinue; "
        "if (-not $t) { @{ exists = $false } | ConvertTo-Json -Compress; exit 0 }; "
        "$i = Get-ScheduledTaskInfo -TaskName $t.TaskName -ErrorAction SilentlyContinue; "
        "$tr = @($t.Triggers) | Where-Object { $_.StartBoundary } | Select-Object -First 1; "
        "$st = if ($tr -and $tr.StartBoundary) { try { ([datetime]$tr.StartBoundary).ToString('HH:mm') } catch { $null } } else { $null }; "
        "@{ "
        "exists = $true; "
        "state = [string]$t.State; "
        "enabled = [bool]$t.Settings.Enabled; "
        "lastRun = if ($i -and $i.LastRunTime -and $i.LastRunTime.Year -gt 1999) { $i.LastRunTime.ToString('o') } else { $null }; "
        "nextRun = if ($i -and $i.NextRunTime -and $i.NextRunTime.Year -gt 1999) { $i.NextRunTime.ToString('o') } else { $null }; "
        "lastResult = if ($i) { [int]$i.LastTaskResult } else { $null }; "
        "scheduledTime = $st "
        "} | ConvertTo-Json -Compress"
    )
    try:
        res = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps_script],
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )
        if res.returncode != 0:
            return build_schedule_status(
                supported=True,
                task_name=task_name,
                state="error",
                timezone_mismatch=tz_info["mismatch"],
                system_timezone=tz_info["system_timezone"],
                expected_timezone=expected_timezone,
                stale=True,
                error=sanitize_text(
                    res.stderr or "Não foi possível consultar o Agendador."
                ),
            )
        raw = (res.stdout or "").strip()
        data = json.loads(raw) if raw else {"exists": False}
        exists = bool(data.get("exists"))
        state = str(
            data.get("state")
            or ("Disabled" if exists and not data.get("enabled") else "Missing")
        )
        enabled = bool(data.get("enabled")) and state.lower() != "disabled"
        scheduled_time = _normalize_hhmm(data.get("scheduledTime")) if exists else None
        time_mismatch = bool(
            exists
            and enabled
            and norm_expected_time
            and scheduled_time
            and scheduled_time != norm_expected_time
        )
        result = build_schedule_status(
            supported=True,
            task_name=task_name,
            exists=exists,
            enabled=enabled,
            state=state if exists else "not_registered",
            last_run_at=_to_iso_or_none(data.get("lastRun")),
            next_run_at=_to_iso_or_none(data.get("nextRun")),
            last_result=data.get("lastResult"),
            timezone_mismatch=tz_info["mismatch"],
            system_timezone=tz_info["system_timezone"],
            expected_timezone=expected_timezone,
            scheduled_time=scheduled_time,
            time_mismatch=time_mismatch,
            stale=False,
        )
        with _TASK_CACHE_LOCK:
            _TASK_CACHE[cache_key] = (time.monotonic(), dict(result))
        return result
    except (OSError, subprocess.SubprocessError, ValueError, TypeError) as exc:
        return build_schedule_status(
            supported=True,
            task_name=task_name,
            state="error",
            timezone_mismatch=tz_info["mismatch"],
            system_timezone=tz_info["system_timezone"],
            expected_timezone=expected_timezone,
            stale=True,
            error=sanitize_text(str(exc)),
        )


def _run_powershell_task_mutation(
    ps_script: str,
    *,
    task_name: str,
    success_message: str,
    default_error: str,
    runner: Callable[..., Any] | None = None,
    caught_exceptions: tuple[type[Exception], ...] = (
        OSError,
        subprocess.SubprocessError,
    ),
) -> tuple[bool, str]:
    """Executa uma mutação de tarefa via PowerShell, invalida o cache e sanitiza erros."""
    run_fn = runner or subprocess.run
    try:
        res = run_fn(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps_script],
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except caught_exceptions as exc:
        return False, sanitize_text(str(exc))
    finally:
        invalidate_windows_task_cache(task_name)
    if res.returncode != 0:
        return False, sanitize_text(res.stderr or default_error)
    return True, success_message


def update_task_time(hhmm: str, task_name: str = TASK_NAME) -> tuple[bool, str]:
    """Troca só o horário diário da tarefa já registrada (ação explícita do usuário ao salvar)."""
    if not _is_windows():
        return False, "Só existe no Windows."
    if not _HHMM_RE.fullmatch(hhmm or ""):
        return False, "Horário inválido."
    ps = (
        f"$t = Get-ScheduledTask -TaskName '{task_name}' -ErrorAction Stop; "
        f"Set-ScheduledTask -TaskName '{task_name}' -Trigger (New-ScheduledTaskTrigger -Daily -At '{hhmm}') "
        "-ErrorAction Stop | Out-Null"
    )
    return _run_powershell_task_mutation(
        ps,
        task_name=task_name,
        success_message=f"Tarefa agendada passou a rodar às {hhmm}.",
        default_error="O Agendador recusou a alteração.",
        caught_exceptions=(OSError, subprocess.SubprocessError),
    )


def _ps_quote(value: str) -> str:
    return value.replace("'", "''")


def register_windows_task(
    hhmm: str,
    project_root: Path,
    task_name: str = TASK_NAME,
    *,
    runner=None,
) -> tuple[bool, str]:
    """Registra (ou reativa) a tarefa diária do usuário atual no Agendador do Windows sem exigir admin."""
    if not _is_windows():
        return False, "O agendamento automático só existe no Windows."
    if not _HHMM_RE.fullmatch(hhmm or ""):
        return False, "Horário inválido. Use o formato HH:MM."

    root = os.path.abspath(os.fspath(project_root))
    if getattr(sys, "frozen", False):
        exe_path = os.path.abspath(sys.executable)
        cli_candidate = os.path.join(
            os.path.dirname(exe_path), "StoriesPessoal-CLI.exe"
        )
        exe = cli_candidate if os.path.isfile(cli_candidate) else exe_path
        arg = "run"
    else:
        pythonw = os.path.join(root, ".venv", "Scripts", "pythonw.exe")
        exe = pythonw if os.path.isfile(pythonw) else os.path.abspath(sys.executable)
        hidden_script = os.path.join(root, "scripts", "run_daily_hidden.pyw")
        if os.path.isfile(hidden_script):
            arg = f'"{hidden_script}"'
        else:
            arg = f'"{os.path.join(root, "stories.py")}" run'

    q_name = _ps_quote(task_name)
    q_exe = _ps_quote(exe)
    q_arg = _ps_quote(arg)
    q_dir = _ps_quote(root)
    q_hhmm = _ps_quote(hhmm)
    ps = (
        f"$existing = Get-ScheduledTask -TaskName '{q_name}' -ErrorAction SilentlyContinue; "
        "if ($existing) { "
        f"Enable-ScheduledTask -TaskName '{q_name}' -ErrorAction SilentlyContinue | Out-Null; "
        f"Set-ScheduledTask -TaskName '{q_name}' -Trigger (New-ScheduledTaskTrigger -Daily -At '{q_hhmm}') -ErrorAction Stop | Out-Null; "
        "} else { "
        f"$action = New-ScheduledTaskAction -Execute '{q_exe}' -Argument '{q_arg}' -WorkingDirectory '{q_dir}'; "
        f"$trigger = New-ScheduledTaskTrigger -Daily -At '{q_hhmm}'; "
        "$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew "
        "-ExecutionTimeLimit (New-TimeSpan -Hours 1) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries; "
        "$principal = New-ScheduledTaskPrincipal -UserId ([System.Security.Principal.WindowsIdentity]::GetCurrent().Name) "
        "-LogonType Interactive -RunLevel Limited; "
        f"Register-ScheduledTask -TaskName '{q_name}' -Action $action -Trigger $trigger -Settings $settings "
        "-Principal $principal -Description '1 Story/dia: Drive > SQLite > instagrapi (somente usuario logado)' "
        "-ErrorAction Stop | Out-Null; "
        "}"
    )
    return _run_powershell_task_mutation(
        ps,
        task_name=task_name,
        success_message=f"Agendamento diário ativado às {hhmm}.",
        default_error="Não foi possível registrar a tarefa no Agendador do Windows.",
        runner=runner,
        caught_exceptions=(Exception,),
    )


def _inspect_timezone(expected_timezone: str = "America/Sao_Paulo") -> dict:
    try:
        now_local = datetime.now().astimezone()
        now_target = datetime.now(ZoneInfo(expected_timezone))
        local_offset = now_local.utcoffset()
        target_offset = now_target.utcoffset()
        tz_name = str(now_local.tzname() or "Local")
        mismatch = local_offset != target_offset
        return {"system_timezone": tz_name, "mismatch": mismatch}
    except (ValueError, KeyError, OSError):
        return {"system_timezone": "Desconhecido", "mismatch": False}


def get_start_with_windows(project_root: Path) -> bool:
    """Consulta somente leitura da opção 'Iniciar app com o Windows' (desligada por padrão)."""
    if os.name != "nt":
        return False
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_READ
        ) as key:
            val, _ = winreg.QueryValueEx(key, RUN_VALUE_NAME)
            return bool(val)
    except OSError:
        return False


def set_start_with_windows(enabled: bool, project_root: Path) -> bool:
    """Ativa/desativa inicialização da bandeja no login do usuário (separado do job agendado)."""
    if os.name != "nt":
        return False
    import winreg

    if enabled:
        if getattr(sys, "frozen", False):
            cmd = f'"{Path(sys.executable).resolve()}" gui --minimized'
        else:
            pythonw = project_root / ".venv" / "Scripts" / "pythonw.exe"
            exe = pythonw if pythonw.exists() else Path(sys.executable)
            cmd = f'"{exe}" "{project_root / "stories.py"}" gui --minimized'
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH) as key:
            winreg.SetValueEx(key, RUN_VALUE_NAME, 0, winreg.REG_SZ, cmd)
        return True
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_SET_VALUE
        ) as key:
            winreg.DeleteValue(key, RUN_VALUE_NAME)
    except FileNotFoundError:
        pass
    return False
