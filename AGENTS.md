# AGENTS.md

## Local CI Checks

Run the same checks enforced by `.github/workflows/ci.yml` before opening or updating a pull request.

### 1. Environment Setup

Create a Python 3.11+ virtual environment at `.venv` and install dependencies (including pinned development tools from `requirements-dev.txt`):

- **Linux / macOS:**
  ```bash
  python -m venv .venv
  .venv/bin/python -m pip install --upgrade pip
  .venv/bin/python -m pip install -r requirements.txt -r requirements-ui.txt -r requirements-dev.txt
  ```

- **Windows (PowerShell):**
  ```powershell
  python -m venv .venv
  .\.venv\Scripts\python.exe -m pip install --upgrade pip
  .\.venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-ui.txt -r requirements-build.txt -r requirements-dev.txt
  ```

### 2. Format, Lint, Typecheck, and Tests

Activate `.venv` (or invoke the executables inside `.venv`) and run:

```bash
ruff format --check .
ruff check .
mypy stories.py stories_app/
QT_QPA_PLATFORM=offscreen pytest
```

On Windows PowerShell:

```powershell
.\.venv\Scripts\ruff.exe format --check .
.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\mypy.exe stories.py stories_app/
$env:QT_QPA_PLATFORM = "offscreen"
.\.venv\Scripts\pytest.exe
```

#### Pre-commit Hooks

Install and run the pinned Ruff and `mypy` hooks defined in `.pre-commit-config.yaml`:

- **Linux / macOS:**
  ```bash
  .venv/bin/pre-commit install
  .venv/bin/pre-commit run --all-files
  ```

- **Windows (PowerShell):**
  ```powershell
  .\.venv\Scripts\pre-commit.exe install
  .\.venv\Scripts\pre-commit.exe run --all-files
  ```

### 3. Windows Packaging (PyInstaller)

`scripts/build_release.ps1` requires `.venv\Scripts\python.exe` with `requirements.txt`, `requirements-ui.txt`, and `requirements-build.txt` installed.

When `-Version` is omitted, the script derives the version dynamically from Git metadata (`git describe --tags --exact-match`, falling back to `git describe --tags --always --dirty`, and finally `dev` if Git metadata is unavailable). Only alphanumeric characters, `.`, `_`, and `-` (without `..`) are accepted.

- **Build using automatic Git-derived version:**
  ```powershell
  pwsh -File scripts/build_release.ps1 -SkipTests
  ```

- **Build with an explicit release version:**
  ```powershell
  pwsh -File scripts/build_release.ps1 -Version v2.2.0 -SkipTests
  ```

This generates and packages the following artifacts in `release_dist\`:
- `release_dist\StoriesPessoal.exe`
- `release_dist\StoriesPessoal-CLI.exe`
- `release_dist\StoriesPessoal-<Version>-Windows-x64.zip`
- `release_dist\StoriesPessoal-Setup-<Version>.exe` (Inno Setup 6, `installer\StoriesPessoal.iss`; skip with `-SkipInstaller`)
- `release_dist\SHA256SUMS.txt`

The in-app updater (`stories_app/updater.py`) only offers stable `vX.Y.Z` releases that contain both the installer and `SHA256SUMS.txt`. Do not rename these assets: installed copies look for these exact names. The build version is embedded as `stories_app/_build_version.txt`; source runs report `dev` and never self-update.

#### Verifying Release Artifacts Locally

Verify local SHA-256 checksums against `release_dist\SHA256SUMS.txt`:

```powershell
Get-Content release_dist\SHA256SUMS.txt | ForEach-Object {
  $expected, $name = $_ -split '\s+', 2
  $actual = (Get-FileHash (Join-Path 'release_dist' $name) -Algorithm SHA256).Hash.ToLower()
  if ($actual -ne $expected) { throw "Checksum mismatch for $name" }
  Write-Host "OK: $name"
}
```

For assets downloaded from an official GitHub Release published by `.github/workflows/release.yml`, verify the SLSA build provenance attestation with GitHub CLI:

```bash
gh attestation verify StoriesPessoal.exe --repo playertwo1/instagram-stories-pessoal
gh attestation verify StoriesPessoal-CLI.exe --repo playertwo1/instagram-stories-pessoal
gh attestation verify StoriesPessoal-Setup-<Version>.exe --repo playertwo1/instagram-stories-pessoal
gh attestation verify StoriesPessoal-<Version>-Windows-x64.zip --repo playertwo1/instagram-stories-pessoal
```
