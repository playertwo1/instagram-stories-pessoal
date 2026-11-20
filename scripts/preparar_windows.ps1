#requires -Version 5.1
param([switch]$InstalarFerramentas, [switch]$SemPip)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
Set-Location $root

function Step([string]$message) { Write-Host "`n>>> $message" -ForegroundColor Cyan }
function HasCmd([string]$name) { return $null -ne (Get-Command $name -ErrorAction SilentlyContinue) }
function InstallPkg([string]$id) {
    if (-not (HasCmd 'winget')) { throw "winget ausente: instale App Installer (Microsoft Store) e tente novamente. Consulte docs/DEPENDENCIAS.md." }
    Write-Host "Instalando $id pelo Gerenciador de Pacotes do Windows (fonte winget)..."
    & winget install --id $id --exact --source winget --accept-package-agreements --accept-source-agreements
    if ($LASTEXITCODE -ne 0) { Write-Warning "winget devolveu codigo $LASTEXITCODE para $id; verificaremos o executavel." }
}
function RefreshPath {
    $machine = [Environment]::GetEnvironmentVariable('Path','Machine')
    $user = [Environment]::GetEnvironmentVariable('Path','User')
    $env:Path = ($machine + ';' + $user + ';' + $env:Path)
}
function ResolvePython {
    if (HasCmd 'py') {
        & py -3.11 -c "import sys; assert sys.version_info[:2] == (3,11)" 2>$null
        if ($LASTEXITCODE -eq 0) { return @('py','-3.11') }
    }
    if (HasCmd 'python') {
        & python -c "import sys; assert sys.version_info >= (3,11)" 2>$null
        if ($LASTEXITCODE -eq 0) { return @('python') }
    }
    throw 'Python >=3.11 nao detectado. Veja docs/DEPENDENCIAS.md e abra novo PowerShell.'
}

Step 'Verificando plataforma'
if ($env:OS -ne 'Windows_NT') { throw 'Este instalador e exclusivo para Windows 10/11.' }
if ($InstalarFerramentas) {
    Step 'Instalando dependencias de sistema ausentes'
    try { $null = ResolvePython } catch { InstallPkg 'Python.Python.3.11' }
    if (-not (HasCmd 'rclone')) { InstallPkg 'Rclone.Rclone' }
    if (-not (HasCmd 'ffmpeg')) { InstallPkg 'Gyan.FFmpeg' }
    RefreshPath
} else {
    Write-Host 'Modo de verificacao: nenhuma ferramenta do sistema sera instalada. Use -InstalarFerramentas para instalar as ausentes.'
}
Step 'Validando ferramentas'
$pythonCmd = ResolvePython
foreach ($name in @('rclone','ffmpeg','ffprobe')) {
    if (-not (HasCmd $name)) { throw "$name nao encontrado. Se acabou de instalar, abra outro PowerShell ou execute -InstalarFerramentas." }
    Write-Host "[OK] $name"
}
Step 'Criando diretorios do projeto (sem tocar nos seus videos do Drive)'
@('data/cache', 'state', 'state/work', 'logs', 'backups') | ForEach-Object {
    New-Item -ItemType Directory -Path (Join-Path $root $_) -Force | Out-Null
}
if (-not (Test-Path (Join-Path $root '.env'))) {
    Copy-Item (Join-Path $root '.env.example') (Join-Path $root '.env')
    Write-Host 'Criado .env inicial. Configure IG_USERNAME em scripts/configurar_projeto.ps1.'
}
Step 'Ambiente virtual Python isolado'
$venvPy = Join-Path $root '.venv/Scripts/python.exe'
if (-not (Test-Path $venvPy)) {
    if ($pythonCmd.Count -eq 2) { & $pythonCmd[0] $pythonCmd[1] -m venv (Join-Path $root '.venv') }
    else { & $pythonCmd[0] -m venv (Join-Path $root '.venv') }
    if ($LASTEXITCODE -ne 0) { throw 'Falha criando .venv' }
}
if (-not $SemPip) {
    Step 'Baixando e instalando dependencias Python do PyPI em .venv'
    & $venvPy -m pip install --disable-pip-version-check -r (Join-Path $root 'requirements.txt')
    if ($LASTEXITCODE -ne 0) { throw 'pip falhou. Veja mensagens, conexao e versao do Python.' }
}
Step 'Testes locais (sem Internet/Instagram/Google Drive)'
& $venvPy -m unittest discover -s (Join-Path $root 'tests') -v
if ($LASTEXITCODE -ne 0) { throw 'Testes falharam: NAO habilite agendamento.' }
Write-Host "`nBASE INSTALADA. PROXIMOS PASSOS:" -ForegroundColor Green
Write-Host '1. scripts/configurar_projeto.ps1 (usuario IG, pasta remota, horario)'
Write-Host '2. scripts/configurar_drive.ps1 (OAuth Google: autorizacao humana)'
Write-Host '3. scripts/verificar.ps1 (diagnosticos de videos e ambiente)'
Write-Host '4. stories.py set-password; stories.py login (usuario presente)'
Write-Host '5. TESTE REAL somente com autorizacao do titular; depois registrar agendamento.'
Write-Host 'Leia PROMPT_PARA_IA.md para o roteiro detalhado.'
