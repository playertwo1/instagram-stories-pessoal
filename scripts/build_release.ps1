#requires -Version 5.1
param(
    [string]$Version = '',
    [switch]$SkipTests
)

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path

function Resolve-DefaultVersion {
    param(
        [Parameter(Mandatory = $true)]
        [string]$RepoRoot
    )

    if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
        return 'dev'
    }

    $previousErrorAction = $ErrorActionPreference
    $hasNativePref = $null -ne (Get-Variable -Name PSNativeCommandUseErrorActionPreference -ErrorAction SilentlyContinue)
    if ($hasNativePref) {
        $previousNativePref = $PSNativeCommandUseErrorActionPreference
        $PSNativeCommandUseErrorActionPreference = $false
    }
    $ErrorActionPreference = 'Continue'
    try {
        $exactTag = & git -C $RepoRoot describe --tags --exact-match 2>$null
        $exactTagLine = ($exactTag | Select-Object -First 1)
        if ($LASTEXITCODE -eq 0 -and -not [string]::IsNullOrWhiteSpace($exactTagLine)) {
            return $exactTagLine.Trim()
        }

        $described = & git -C $RepoRoot describe --tags --always --dirty 2>$null
        $describedLine = ($described | Select-Object -First 1)
        if ($LASTEXITCODE -eq 0 -and -not [string]::IsNullOrWhiteSpace($describedLine)) {
            return $describedLine.Trim()
        }
    } finally {
        $ErrorActionPreference = $previousErrorAction
        if ($hasNativePref) {
            $PSNativeCommandUseErrorActionPreference = $previousNativePref
        }
    }

    return 'dev'
}

if ([string]::IsNullOrWhiteSpace($Version)) {
    $Version = Resolve-DefaultVersion -RepoRoot $root
} else {
    $Version = $Version.Trim()
}

if ($Version -notmatch '^[A-Za-z0-9][A-Za-z0-9._-]*$' -or $Version.Contains('..')) {
    throw "Versao invalida '$Version'. Use apenas letras, numeros, '.', '_' e '-' (sem '..' ou caracteres especiais)."
}

$python = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path $python)) { throw "Python .venv nao encontrado em $python" }

Write-Host "Versao do pacote: $Version"

Push-Location $root
try {
    if (-not $SkipTests) {
        Write-Host '1/5: Executando suite de testes local...'
        & $python -m unittest discover -s tests -v
        if ($LASTEXITCODE -ne 0) { throw 'Testes falharam; empacotamento abortado.' }
    }

    Write-Host '2/5: Limpando artefatos anteriores de build...'
    Remove-Item -Recurse -Force -ErrorAction SilentlyContinue (Join-Path $root 'build')
    Remove-Item -Recurse -Force -ErrorAction SilentlyContinue (Join-Path $root 'dist')
    Remove-Item -Recurse -Force -ErrorAction SilentlyContinue (Join-Path $root 'release_dist')
    New-Item -ItemType Directory -Path (Join-Path $root 'release_dist') -Force | Out-Null

    $iconPath = Join-Path $root 'stories_app\ui\app_icon.ico'
    $commonCollect = @(
        '--collect-data', 'tzdata',
        '--collect-all', 'curl_cffi',
        '--hidden-import', 'keyring.backends.Windows',
        '--hidden-import', 'win32ctypes.core',
        '--hidden-import', 'instagrapi',
        '--hidden-import', 'filelock',
        '--hidden-import', 'dotenv'
    )

    $qtExcludes = @(
        '--exclude-module', 'PySide6.QtWebEngineCore',
        '--exclude-module', 'PySide6.QtWebEngineWidgets',
        '--exclude-module', 'PySide6.QtWebEngineQuick',
        '--exclude-module', 'PySide6.QtPdf',
        '--exclude-module', 'PySide6.QtPdfWidgets',
        '--exclude-module', 'PySide6.QtQuick',
        '--exclude-module', 'PySide6.QtQuickWidgets',
        '--exclude-module', 'PySide6.QtQml',
        '--exclude-module', 'PySide6.QtMultimedia',
        '--exclude-module', 'PySide6.QtMultimediaWidgets',
        '--exclude-module', 'PySide6.Qt3DCore',
        '--exclude-module', 'PySide6.Qt3DRender',
        '--exclude-module', 'PySide6.Qt3DInput',
        '--exclude-module', 'PySide6.Qt3DLogic',
        '--exclude-module', 'PySide6.Qt3DExtras',
        '--exclude-module', 'PySide6.QtCharts',
        '--exclude-module', 'PySide6.QtDataVisualization',
        '--exclude-module', 'PySide6.QtSensors',
        '--exclude-module', 'PySide6.QtSerialPort',
        '--exclude-module', 'PySide6.QtBluetooth',
        '--exclude-module', 'PySide6.QtNfc',
        '--exclude-module', 'PySide6.QtPositioning',
        '--exclude-module', 'PySide6.QtLocation',
        '--exclude-module', 'PySide6.QtWebSockets',
        '--exclude-module', 'PySide6.QtWebChannel',
        '--exclude-module', 'PySide6.QtSql',
        '--exclude-module', 'PySide6.QtTest',
        '--exclude-module', 'PySide6.QtSvg',
        '--exclude-module', 'PySide6.QtSvgWidgets',
        '--exclude-module', 'PySide6.QtOpenGL',
        '--exclude-module', 'PySide6.QtOpenGLWidgets',
        '--exclude-module', 'PySide6.QtDesigner',
        '--exclude-module', 'PySide6.QtHelp',
        '--exclude-module', 'PySide6.QtUiTools',
        '--exclude-module', 'tkinter',
        '--exclude-module', 'unittest'
    )

    Write-Host '3/5: Empacotando StoriesPessoal.exe (GUI/Bandeja Windows)...'
    & $python -m PyInstaller --noconfirm --clean --onefile --windowed `
        --name StoriesPessoal `
        --icon $iconPath `
        --specpath (Join-Path $root 'build') `
        @commonCollect @qtExcludes `
        (Join-Path $root 'stories.py')
    if ($LASTEXITCODE -ne 0) { throw 'Falha ao gerar StoriesPessoal.exe' }

    Write-Host '4/5: Empacotando StoriesPessoal-CLI.exe (CLI/Agendador sem Qt)...'
    & $python -m PyInstaller --noconfirm --clean --onefile --console `
        --name StoriesPessoal-CLI `
        --icon $iconPath `
        --specpath (Join-Path $root 'build') `
        @commonCollect `
        --exclude-module PySide6 `
        --exclude-module shiboken6 `
        --exclude-module tkinter `
        --exclude-module unittest `
        (Join-Path $root 'stories.py')
    if ($LASTEXITCODE -ne 0) { throw 'Falha ao gerar StoriesPessoal-CLI.exe' }

    Write-Host '5/5: Montando pacote ZIP limpo e SHA256SUMS.txt...'
    $stage = Join-Path $root 'release_dist\StoriesPessoal-Windows-x64'
    New-Item -ItemType Directory -Path $stage -Force | Out-Null
    Copy-Item (Join-Path $root 'dist\StoriesPessoal.exe') $stage
    Copy-Item (Join-Path $root 'dist\StoriesPessoal-CLI.exe') $stage
    Copy-Item (Join-Path $root '.env.example') $stage
    Copy-Item (Join-Path $root 'README.md') $stage
    New-Item -ItemType Directory -Path (Join-Path $stage 'docs') -Force | Out-Null
    Copy-Item (Join-Path $root 'docs\OPERACAO_E_FALHAS.md') (Join-Path $stage 'docs')
    Copy-Item (Join-Path $root 'docs\APP_BANDEJA_WINDOWS.md') (Join-Path $stage 'docs')
    Copy-Item (Join-Path $root 'docs\APP_BANDEJA_WINDOWS_V2.md') (Join-Path $stage 'docs')

    $guiExe = Join-Path $root 'release_dist\StoriesPessoal.exe'
    $cliExe = Join-Path $root 'release_dist\StoriesPessoal-CLI.exe'
    Copy-Item (Join-Path $root 'dist\StoriesPessoal.exe') $guiExe
    Copy-Item (Join-Path $root 'dist\StoriesPessoal-CLI.exe') $cliExe

    $zipPath = Join-Path $root "release_dist\StoriesPessoal-$Version-Windows-x64.zip"
    Compress-Archive -Path (Join-Path $stage '*') -DestinationPath $zipPath -Force

    $hashes = @(
        (Get-FileHash $guiExe -Algorithm SHA256),
        (Get-FileHash $cliExe -Algorithm SHA256),
        (Get-FileHash $zipPath -Algorithm SHA256)
    ) | ForEach-Object { "$($_.Hash.ToLower())  $(Split-Path $_.Path -Leaf)" }
    $hashes | Out-File -FilePath (Join-Path $root 'release_dist\SHA256SUMS.txt') -Encoding ascii

    Write-Host 'Build concluido em release_dist\:' -ForegroundColor Green
    Get-ChildItem (Join-Path $root 'release_dist') -File | Format-Table Name, Length -AutoSize
} finally {
    Pop-Location
}
