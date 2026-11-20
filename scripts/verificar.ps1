#requires -Version 5.1
param([switch]$Sincronizar)
$ErrorActionPreference = 'Stop'
$machine = [Environment]::GetEnvironmentVariable('Path','Machine')
$user = [Environment]::GetEnvironmentVariable('Path','User')
$env:Path = ($machine + ';' + $user + ';' + $env:Path)
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$python = Join-Path $root '.venv/Scripts/python.exe'
if (-not (Test-Path $python)) { throw 'Falta .venv. Execute preparar_windows.ps1.' }
Push-Location $root
try {
  Write-Host '1/4: checagem do ambiente (doctor)'
  & $python stories.py doctor
  if ($LASTEXITCODE -ne 0) { Write-Warning 'Doctor encontrou itens pendentes; reveja antes de agendar.' }
  if ($Sincronizar) {
    Write-Host '2/4: sincronizacao Drive -> cache; nunca publica'
    & $python stories.py sync
    if ($LASTEXITCODE -ne 0) { throw 'Sync falhou.' }
  } else { Write-Host '2/4: sincronizacao nao solicitada. Para faze-la, acrescente -Sincronizar.' }
  Write-Host '3/4: verificacao de formatos do cache'
  & $python stories.py media-check
  if ($LASTEXITCODE -ne 0) { Write-Warning 'Arquivos ausentes ou fora do perfil operacional. Veja docs/OPERACAO_E_FALHAS.md.' }
  Write-Host '4/4: estado da fila'
  & $python stories.py status
} finally { Pop-Location }
