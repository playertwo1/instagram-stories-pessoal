#requires -Version 5.1
$ErrorActionPreference = 'Stop'
$machine = [Environment]::GetEnvironmentVariable('Path','Machine')
$user = [Environment]::GetEnvironmentVariable('Path','User')
$env:Path = ($machine + ';' + $user + ';' + $env:Path)
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$python = Join-Path $root '.venv/Scripts/python.exe'
$logdir = Join-Path $root 'logs'
New-Item -ItemType Directory -Path $logdir -Force | Out-Null
$logfile = Join-Path $logdir ('daily_'+(Get-Date -Format yyyy-MM)+'.log')
"`n=== Execucao $(Get-Date -Format o) ===" | Out-File -FilePath $logfile -Append -Encoding utf8
Set-Location $root
if (-not (Test-Path $python)) { throw 'Python .venv nao encontrado' }
& $python stories.py post --scheduled *>> $logfile
$exit = $LASTEXITCODE
"Resultado: $exit" | Out-File -FilePath $logfile -Append -Encoding utf8
exit $exit
