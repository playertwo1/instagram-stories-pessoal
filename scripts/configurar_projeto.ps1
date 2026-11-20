#requires -Version 5.1
param([string]$InstagramUser, [string]$DriveRemote = 'gdrive:InstagramStories/Entrada', [string]$Hora = '09:00')
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
if ([string]::IsNullOrWhiteSpace($InstagramUser)) { $InstagramUser = Read-Host 'Usuario do Instagram (sem @; nao digite senha)' }
$InstagramUser = $InstagramUser.Trim().TrimStart('@')
if ($InstagramUser -notmatch '^[A-Za-z0-9._]{1,30}$') { throw 'Usuario do Instagram invalido.' }
if ($DriveRemote -notmatch '^[A-Za-z0-9_-]+:[^:*?"<>|]+$') { throw 'DRIVE_REMOTE deve ser gdrive:InstagramStories/Entrada (sem pasta vazia).' }
try { [void][datetime]::ParseExact($Hora, 'HH:mm', [Globalization.CultureInfo]::InvariantCulture) }
catch { throw 'Hora deve ter formato HH:mm, por exemplo 09:00.' }
$lines = @(
    '# Contem apenas configuracao nao secreta; NUNCA inclua senhas aqui.',
    ('IG_USERNAME=' + $InstagramUser),
    'DRIVE_ENABLED=true',
    ('DRIVE_REMOTE=' + $DriveRemote),
    'TIMEZONE=America/Sao_Paulo',
    ('POST_TIME=' + $Hora)
)
$target = Join-Path $root '.env'
[System.IO.File]::WriteAllText($target, ($lines -join "`n")+"`n", (New-Object System.Text.UTF8Encoding($false)))
Write-Host 'Configuracao salva em .env sem incluir senha. Agendamento NAO foi ativado.' -ForegroundColor Green
