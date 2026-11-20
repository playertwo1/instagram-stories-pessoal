#requires -Version 5.1
$ErrorActionPreference = 'Stop'
$machine = [Environment]::GetEnvironmentVariable('Path','Machine')
$user = [Environment]::GetEnvironmentVariable('Path','User')
$env:Path = ($machine + ';' + $user + ';' + $env:Path)
if (-not (Get-Command rclone -ErrorAction SilentlyContinue)) { throw 'rclone nao encontrado. Execute preparar_windows.ps1 primeiro.' }
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$envfile = Join-Path $root '.env'
$remote = 'gdrive:InstagramStories/Entrada'
if (Test-Path $envfile) {
    $line = Get-Content $envfile | Where-Object { $_ -match '^DRIVE_REMOTE=' } | Select-Object -First 1
    if ($line) { $remote = $line.Substring(13).Trim() }
}
Write-Host 'CONFIGURACAO GOOGLE DRIVE (nao Meta):' -ForegroundColor Cyan
Write-Host "1. Pasta alvo configurada no .env: $remote"
Write-Host '2. Crie seu proprio OAuth Client ID no Google Cloud (Desktop) conforme docs/GOOGLE_OAUTH.md.'
Write-Host '3. Durante rclone config: novo remote gdrive; tipo drive; informe client ID e secret.'
Write-Host '4. Escolha ESCOPO drive.readonly; autenticacao via navegador; autorize somente se reconhecer o app.'
Write-Host '5. Retorne ao PowerShell quando o navegador concluir.'
Write-Host 'ATENCAO: nao cole token, client secret nem senhas em chats, logs ou GitHub.' -ForegroundColor Yellow
& rclone config
if ($LASTEXITCODE -ne 0) { throw 'Configuracao do rclone encerrada com erro.' }
Write-Host "Verificando apenas a listagem de arquivos em $remote ..."
& rclone lsf $remote --files-only --max-depth 1
if ($LASTEXITCODE -ne 0) { throw 'Remote/pasta nao acessivel. Confira nome e caminho.' }
Write-Host 'Google Drive acessivel. Nenhum arquivo foi publicado no Instagram.' -ForegroundColor Green
