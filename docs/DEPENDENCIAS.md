# Dependências, downloads e instalação automatizada

## Ferramentas instaladas pelo instalador supervisionado

| Ferramenta | winget ID | Função | Fonte |
|---|---|---|---|
| Python 3.11 | `Python.Python.3.11` | runtime e ambiente virtual | https://www.python.org/downloads/windows/ |
| rclone | `Rclone.Rclone` | Google Drive somente leitura | https://rclone.org/downloads/ |
| FFmpeg + ffprobe | `Gyan.FFmpeg` | validação e miniatura | https://ffmpeg.org/download.html |

O instalador só baixa **os ausentes**, via `winget` (origem winget), respeita instalações existentes e pode exigir elevação/UAC. Sem `winget`, instalar `App Installer` da Microsoft ou seguir os downloads oficiais.

Python/PyPI (em `.venv` isolado, não global): `instagrapi==3.2.18`, `python-dotenv`, `tzdata`, `filelock`, `keyring`. Não há instaladores binários incorporados ao ZIP, porque variam por arquitetura, exigem atualização e devem vir de fonte verificada.

## Automação

PowerShell:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\preparar_windows.ps1 -InstalarFerramentas
```

**Scripts não executam postagens e não agendam sem autorização.** Dependendo do Windows, abrir novo PowerShell para atualizar PATH.

```powershell
py -3.11 --version
rclone version
ffmpeg -version
ffprobe -version
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Não instalar Docker/WSL/Node/Postiz/n8n; são desnecessários para este MVP. `Git` é opcional, somente se o usuário quiser manter código em repositório e desenvolver novas versões.

## Compatibilidade

- Windows 10/11; agendamento por `ScheduledTasks` e conta Windows logada.
- Python 3.11 e biblioteca `instagrapi` 3.2.18 presente no PyPI em 19/11/2026; essa versão **não foi testada com a conta real do usuário**.
- Não pressupor que o caminho das ferramentas vá aparecer imediatamente no PATH após `winget install`.
