#requires -Version 5.1
param([string]$At = '09:00')
$ErrorActionPreference = 'Stop'
$project = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
if (-not (Test-Path (Join-Path $project '.venv/Scripts/python.exe'))) { throw 'Execute preparar_windows.ps1 antes.' }
if (-not (Test-Path (Join-Path $project 'state/session.json'))) { throw 'Ainda nao ha sessao Instagram. Execute login e teste antes de ativar.' }
if ($At -notmatch '^([01][0-9]|2[0-3]):[0-5][0-9]$') { throw 'Horario invalido, use HH:mm.' }
$envfile = Join-Path $project '.env'
if (-not (Test-Path $envfile)) { throw 'Falta .env.' }
$line = Get-Content $envfile | Where-Object { $_ -match '^POST_TIME=' } | Select-Object -First 1
if (-not $line -or $line.Substring(10).Trim() -ne $At) { throw "Hora $At difere de POST_TIME no .env. Ajuste scripts/configurar_projeto.ps1 primeiro." }
$tz = Get-TimeZone
$now = Get-Date
$expected = [System.TimeZoneInfo]::FindSystemTimeZoneById('E. South America Standard Time')
if ($tz.GetUtcOffset($now) -ne $expected.GetUtcOffset($now)) {
    throw 'O Windows nao usa o mesmo offset de Brasilia. Ajuste o fuso Windows ou revise o horario antes de agendar.'
}
$name = 'InstagramStoriesPessoal'
if (Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue) { throw "A tarefa $name ja existe. Revise-a primeiro, ou remova conscientemente para recriar." }
# pythonw nao tem console: a execucao diaria roda sem abrir janela (run_daily_hidden.pyw chama run_daily.ps1 escondido).
$pythonw = Join-Path $project '.venv/Scripts/pythonw.exe'
$script = Join-Path $PSScriptRoot 'run_daily_hidden.pyw'
$action = New-ScheduledTaskAction -Execute $pythonw -Argument "`"$script`"" -WorkingDirectory $project
$trigger = New-ScheduledTaskTrigger -Daily -At $At
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 1) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$principal = New-ScheduledTaskPrincipal -UserId ([System.Security.Principal.WindowsIdentity]::GetCurrent().Name) -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Description '1 Story/dia: Drive > SQLite > instagrapi (somente usuario logado)' -ErrorAction Stop | Out-Null
Write-Host "AGENDAMENTO CRIADO: $name às $At (horário local do Windows)." -ForegroundColor Green
Write-Host 'A conta Windows deve estar LOGADA (pode estar bloqueada) e PC acordado, com internet. Nao executa com sessao encerrada.'
