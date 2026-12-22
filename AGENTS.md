# AGENTS.md

## Local CI Checks

Run the same checks enforced by `.github/workflows/ci.yml` before opening or updating a pull request.

### 1. Environment Setup

Create a Python 3.11+ virtual environment at `.venv` and install dependencies:

- **Linux / macOS:**
  ```bash
  python -m venv .venv
  .venv/bin/python -m pip install --upgrade pip
  .venv/bin/python -m pip install -r requirements.txt -r requirements-ui.txt pytest ruff mypy
  ```

- **Windows (PowerShell):**
  ```powershell
  python -m venv .venv
  .\.venv\Scripts\python.exe -m pip install --upgrade pip
  .\.venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-ui.txt -r requirements-build.txt pytest ruff mypy
  ```

### 2. Lint, Typecheck, and Tests

Activate `.venv` (or invoke the executables inside `.venv`) and run:

```bash
ruff check .
mypy stories.py stories_app/
QT_QPA_PLATFORM=offscreen pytest
```

On Windows PowerShell:

```powershell
.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\mypy.exe stories.py stories_app/
$env:QT_QPA_PLATFORM = "offscreen"
.\.venv\Scripts\pytest.exe
```

### 3. Windows Packaging (PyInstaller)

`scripts/build_release.ps1` requires `.venv\Scripts\python.exe` with `requirements.txt`, `requirements-ui.txt`, and `requirements-build.txt` installed.

```powershell
pwsh -File scripts/build_release.ps1 -SkipTests
```

This generates and packages the following artifacts in `release_dist\`:
- `release_dist\StoriesPessoal.exe`
- `release_dist\StoriesPessoal-CLI.exe`
- `release_dist\StoriesPessoal-<Version>-Windows-x64.zip`
- `release_dist\SHA256SUMS.txt`
