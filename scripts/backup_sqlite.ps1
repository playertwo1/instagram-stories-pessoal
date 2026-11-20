#requires -Version 5.1
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$python = Join-Path $root '.venv/Scripts/python.exe'
if (-not (Test-Path $python)) { throw 'Ambiente virtual ausente.' }
$dest = Join-Path $root ('backups/stories_'+(Get-Date -Format 'yyyyMMdd_HHmmss')+'.sqlite3')
New-Item -ItemType Directory -Path (Join-Path $root 'backups') -Force | Out-Null
# SQLite backup API fornece snapshot consistente, mesmo se a origem estiver aberta.
& $python -c 'import sqlite3,sys; src=sqlite3.connect(sys.argv[1]); dst=sqlite3.connect(sys.argv[2]); src.backup(dst); dst.close(); src.close()' (Join-Path $root 'state/stories.sqlite3') $dest
if ($LASTEXITCODE -ne 0) { throw 'Backup falhou.' }
Write-Host "Banco copiado em $dest. Mantenha backup privado. NAO inclui senha nem sessao Instagram."
