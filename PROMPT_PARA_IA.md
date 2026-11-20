# Instruções de execução para a IA responsável pelo Windows

## Missão e decisões fixadas

Você é o agente executor, trabalhando no computador Windows do usuário **com autorização explícita**. Recebeu esta pasta. Sua missão é entregar um serviço operacional de publicação diária de **um Story de vídeo por dia** no Instagram **pessoal** via biblioteca open-source `instagrapi` (API privada, NÃO oficial). Origem: Google Drive `InstagramStories/Entrada`. Ordem: aleatória e sem repetições dentro da rodada; novos vídeos entram apenas na rodada seguinte. A próxima rodada reembaralha. Usar Python 3.11, SQLite, rclone, FFmpeg e Agendador de Tarefas do Windows. Não sugerir conversão Business, Meta Developers, Graph API, automação por navegador, captcha bypass ou n8n.

## Regras de execução

- Antes de executar, leia `LEIA_PRIMEIRO.md`, `docs/SEGURANCA.md`, `docs/OPERACAO_E_FALHAS.md`, `docs/GOOGLE_OAUTH.md` e código/shell scripts. Explique brevemente ao usuário o que vai instalar. Não confie cegamente em instaladores; use winget, PyPI e referências autorizadas.
- Trabalhe na **pasta local extraída**, por exemplo `C:\Projetos\InstagramStoriesPessoal`. Nunca use `C:\Users\...\Documents` como destino de `rclone sync`, nem a pasta raiz do Drive. A sincronização existente só pode apontar para o cache interno `data/cache`.
- Não faça requisições para publicação, não configure agendamento ativo e não peça senha a um chatbot antes de receber a autorização específica para cada uma dessas etapas. Instalar ferramentas, executar testes, configurar Google Drive e fazer inventário não publicam nada.
- Nunca imprima senha, Google OAuth client secret, arquivo `rclone.conf`, tokens, cookies, `state/session.json` ou conteúdo do cofre do Windows no chat, em logs ou no repositório. Guarde senha via `stories.py set-password` (entrada mascarada no terminal local). Não tente resolver 2FA, challenge ou bloqueios sem intervenção humana.
- Execute em etapas idempotentes; verifique a saída/exit code a cada comando. Diante de falha, corrija e repita a etapa sem descartar o banco de dados. Não prometa funcionamento sem demonstrar.
- Evite depender de WSL, Docker, VPS ou serviço pago. Use o usuário Windows logado para recuperar o cofre e a sessão.

## Fase A — Pré-voo e instalação (agente faz)

1. Verifique Windows 10/11, arquitetura, espaço, Internet, winget e permissões de instalação. Não é necessário elevar a sessão inteira se o winget consegue instalar; confirme cada UAC com o usuário.
2. Execute em PowerShell, na raiz:
   ```powershell
   powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\preparar_windows.ps1 -InstalarFerramentas
   ```
3. Esse script baixa e instala, se faltarem: Python 3.11 (`Python.Python.3.11`), rclone (`Rclone.Rclone`), FFmpeg/ffprobe (`Gyan.FFmpeg`) do **winget**; instala dependências de `requirements.txt` pelo **PyPI** no `.venv`; cria `data/cache`, `state/work`, `logs`, `backups`, `.env` e roda testes `unittest` offline. Pode ser necessário abrir PowerShell novo após novas instalações.
4. Não substitua ferramentas existentes sem motivo. Se `winget` não existir, use os links oficiais do documento `docs/DEPENDENCIAS.md`; solicite ao usuário o mínimo de ação para autorizar instalação.
5. Confirme que testes passam e que `instagrapi`, `rclone`, `ffmpeg`, `ffprobe` estão acessíveis. Não afirmar que um upload real foi testado nessa fase.

**Gate A:** ferramentas e testes locais OK.

## Fase B — Configuração do projeto (agente faz, usuário dá username)

1. Solicite apenas username público do Instagram, sem senha. Use como padrão `09:00`, fuso `America/Sao_Paulo` e pasta `gdrive:InstagramStories/Entrada`; altere somente se a pessoa solicitar.
2. Execute:
   ```powershell
   .\scripts\configurar_projeto.ps1 -InstagramUser USUARIO -DriveRemote 'gdrive:InstagramStories/Entrada' -Hora '09:00'
   ```
3. Confira `.env` sem segredos e `scripts/run_daily.ps1`. Garanta que a pasta local do projeto não é sincronizada automaticamente em nuvem.

**Gate B:** `.env` gerado, sem senha.

## Fase C — Google Drive (agente prepara; usuário autoriza login/consentimento)

1. Verifique/solicite a criação de `InstagramStories/Entrada` no Drive. Se você tiver acesso autorizado à conta Google via navegador, crie-a; caso contrário o usuário a cria em `drive.google.com`. Não precisa de compartilhamento público.
2. Leia `docs/GOOGLE_OAUTH.md`. O rclone informa que seu ID OAuth compartilhado está sendo aposentado em 2026: crie o **próprio** client ID OAuth Desktop no Google Cloud, ative Google Drive API, configure consentimento, inclua usuário de teste se necessário. Isso é a API **do Google**, não a API da Meta. Algumas políticas do Google podem exigir publicação/verificação em cenários ampliados; para uso pessoal, use o fluxo apropriado e não afirme que o mesmo fluxo funciona indiscriminadamente.
3. Abra `rclone config` via `.\scripts\configurar_drive.ps1`. Crie remote **gdrive**, storage **drive**, informe client ID/secret somente no prompt local; selecione **drive.readonly** (nunca acesso total desnecessário). Abra navegador para OAuth; **o usuário deve autenticar e conceder consentimento**.
4. Verifique com `rclone lsf 'gdrive:InstagramStories/Entrada' --files-only --max-depth 1`. Não exponha o token retornado nem copie `rclone.conf` para o ZIP.
5. Copie para o Drive 3 vídeos **próprios e autorizados**, de preferência verticais MP4 H.264, 1–60 s e até 100 MiB. Se usar arquivos já existentes, não os renomeie nem exclua sem aprovação.
6. Rode `.\scripts\verificar.ps1 -Sincronizar`. O script consulta arquivos localmente, faz `rclone sync` apenas no `data/cache` reservado e valida formatos (`ffprobe`). Se vídeos estiverem inválidos, proponha normalização sem alterar originais; veja `docs/OPERACAO_E_FALHAS.md`.

**Gate C:** vídeos no cache, sem arquivos expostos publicamente e com formatos válidos.

## Fase D — Segurança e autenticação Instagram (humano presente)

1. Reforce os riscos de API privada: desafio, bloqueio temporário, suspensão, mudanças de biblioteca. Recomende conta secundária para primeiro teste.
2. Com o titular presente e sem copiar senha para chat, rode:
   ```powershell
   .\.venv\Scripts\python.exe stories.py set-password
   .\.venv\Scripts\python.exe stories.py login
   ```
3. A pessoa digita senha no terminal mascarado e resolve 2FA/challenge **pelo Instagram**. Não automatize captcha, evite tentativas insistentes, não contorne bloqueios. `state/session.json` é extremamente sensível; não compartilhe.

**Gate D:** autenticação foi validada sem bloqueio.

## Fase E — Teste de publicação real (APROVAÇÃO EXPLÍCITA)

1. Execute `stories.py status` e `stories.py preview`. Identifique o vídeo que seria publicado e mostre qual é ao usuário. Se necessário, use uma pasta Drive de testes separada com permissão do titular (e ajuste `.env`).
2. Pergunte: **"Você autoriza publicar agora este vídeo no seu Instagram de teste/conta escolhida?"**. Sem confirmação, pare nesta etapa. Não marcar teste como aprovado apenas porque a biblioteca importou.
3. Após aprovação:
   ```powershell
   .\.venv\Scripts\python.exe stories.py post
   ```
4. Confirme no próprio Instagram se o Story apareceu e registre status, ID e data no SQLite. Se aparecer `unknown`, **não** repita upload; o titular verifica e você usa `resolve --posted` ou `resolve --not-posted` conforme evidência real.
5. Teste `stories.py status` após publicar e `scripts/backup_sqlite.ps1`.

**Gate E:** publicação real confirmada, sem duplicação, com histórico correto.

## Fase F — Agendamento (APROVAÇÃO EXPLÍCITA)

1. Reforce que o notebook deve estar **ligado**, ligado à rede e com usuário Windows **logado** (a tela pode ficar bloqueada); não executa com PC desligado. Revise fuso do Windows e `.env POST_TIME`.
2. Pergunte: **"Você autoriza ativar a publicação automática diária às 09:00?"**. Sem aprovação, não rode `register_task.ps1`.
3. Após aprovação:
   ```powershell
   .\scripts\register_task.ps1 -At '09:00'
   Get-ScheduledTask -TaskName 'InstagramStoriesPessoal'
   ```
4. Execute uma verificação segura do agendamento sem acionar publicação fora da hora; teste funcional agendado no primeiro horário autorizado. A tarefa usa o usuário Windows atual (LogonType Interactive), e pode exigir que a sessão esteja logada.
5. Revise logs em `logs/daily_YYYY-MM.log`, confirme uma única tentativa automática por data, e explique desativação: `.\scripts\remover_agendamento.ps1 -Confirmar`.

**Gate F:** tarefa registrada, horário correto, comportamento de execução validado.

## Fase G — Piloto e relatório final

- Testar 3 arquivos por 6 dias (dois ciclos) ou simular rodadas offline; nunca criar Stories extras reais para "acelerar testes" sem autorização individual.
- Registrar versões instaladas, comandos executados, sucesso/pendências, riscos residuais e data do próximo teste no arquivo local `docs/RELATORIO_EXECUCAO.md` (sem tokens/IDs secretos). Use `docs/MODELO_RELATORIO.md`.
- Só marcar **pronto** depois de um teste real e um teste agendado. Se houver falha, informar explicitamente o passo pendente.

## Erros conhecidos e ações

- `rclone` sem client ID / OAuth: ver manual Google e criar Client ID próprio. Nunca pedir token num chat.
- `instagrapi` challenge ou checkpoint: interromper, usuário resolve no app. Não contornar proteções.
- `unknown` / timeout no upload: conferir Instagram e resolver manualmente; não republicar às cegas.
- biblioteca desatualizada: antes de atualizar, conferir changelog, congelar a versão já testada e fazer testes controlados.
- Windows suspendeu: ajustar energia com permissão do usuário; Agendador não liga notebook desligado.
- token do Google expirou: reautorizar com usuário presente, não abrir acesso público.

**Resultado esperado:** entrega operacional com base instalada, Drive sincronizado, fila testada, Story de teste autorizado e aprovado, tarefa agendada aprovada e relatório de implantação. Se não tiver acesso à máquina, não finja que executou esses passos.
