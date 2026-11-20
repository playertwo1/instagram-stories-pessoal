# Instalação Windows 10/11 — execução por IA ou operador

Leia primeiro `../LEIA_PRIMEIRO.md` e `../PROMPT_PARA_IA.md`.

1. Extraia o ZIP numa pasta local do Windows, fora do OneDrive ou Google Drive Desktop, de preferência `C:\Projetos\InstagramStoriesPessoal`. O código cria `data/cache`, `state/work`, `logs`, `backups` sem tocar no seu Drive.
2. No PowerShell, execute: `powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\preparar_windows.ps1 -InstalarFerramentas`. O script instala com winget Python 3.11, rclone, FFmpeg, baixa dependências Python pelo PyPI e roda testes. Pode requerer autorização UAC e um novo terminal para atualizar PATH. Opcional: duplo clique em `scripts/INSTALAR.cmd` após revisar o conteúdo.
3. Execute `.\scripts\configurar_projeto.ps1 -InstagramUser SEU_USUARIO -Hora '09:00'`.
4. Configure o Google OAuth Client ID próprio, o remote `gdrive` com acesso `drive.readonly` e autorização no navegador: `docs/GOOGLE_OAUTH.md`; depois `.\scripts\configurar_drive.ps1`.
5. Execute `.\scripts\verificar.ps1 -Sincronizar`, corrija mídia que não passar no `media-check`.
6. Com o titular presente, use `.\.venv\Scripts\python.exe stories.py set-password` e `.\.venv\Scripts\python.exe stories.py login`.
7. **Após aprovação específica**, `.\.venv\Scripts\python.exe stories.py post` faz um Story real. Verifique no Instagram.
8. **Após segunda aprovação**, `.\scripts\register_task.ps1 -At '09:00'` cria a tarefa diária. Confira no Agendador de Tarefas; o Windows precisa permanecer logado (pode estar bloqueado), ligado e com conexão de rede.
9. Acompanhe `logs/daily_YYYY-MM.log`; para parar, `.\scripts\remover_agendamento.ps1 -Confirmar`.

Sem acesso remoto ao Windows, uma IA poderá fornecer instruções e arquivos, mas não instalará ferramentas no seu computador automaticamente. Nunca envie suas credenciais ao chat.
