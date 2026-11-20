# LEIA PRIMEIRO — Instagram Stories Automático (conta pessoal)

**Objetivo:** pasta `InstagramStories/Entrada` no Google Drive -> um Story de vídeo por dia no Instagram **pessoal**, seleção aleatória e sem repetição até concluir a rodada. Reinicia com nova ordem. Execução no **Windows**, sem Meta Developers, sem Instagram Business e sem API oficial da Meta.

Este ZIP foi preparado para uma **IA com acesso autorizado ao computador Windows** instalar e configurar o projeto. O pacote contém código, scripts, testes, plano de execução e instruções; **não** contém executáveis, senhas, tokens nem acesso à sua conta. A instalação e publicação reais só acontecem na máquina autorizada.

## Entregáveis

- `stories.py`: protótipo executável, motor SQLite, sincronização, CLI, publicação com `instagrapi`.
- `scripts/INSTALAR.cmd` e `scripts/preparar_windows.ps1`: instalador supervisionado. Baixa Python, rclone e FFmpeg pelo **winget**, instala bibliotecas Python pelo PyPI, cria pastas, executa testes.
- `scripts/configurar_projeto.ps1`: configura usuário, caminho do Google Drive e horário **sem gravar senha**.
- `scripts/configurar_drive.ps1`: inicia autorização interativa do Google Drive; precisa de confirmação humana no navegador e de OAuth Client ID próprio do Google.
- `scripts/verificar.ps1`: verifica pré-requisitos, sincronização e arquivos **sem postar**.
- `scripts/register_task.ps1`: agenda no Windows **somente após** sessão criada, teste real autorizado e aprovação do usuário.
- `scripts/remover_agendamento.ps1`, `scripts/backup_sqlite.ps1`: operação e reversão.
- `PROMPT_PARA_IA.md`: especificação das ações para o agente executor.
- `docs/GOOGLE_OAUTH.md`, `docs/OPERACAO_E_FALHAS.md`, `docs/DEPENDENCIAS.md`, `docs/SEGURANCA.md`, `docs/CRITERIOS_ACEITE.md`: manuais e critérios de entrega.
- `DEPENDENCIAS.json`: inventário do que a IA precisa baixar, com fontes.

## O que o usuário realmente terá de fazer

1. **Informar o nome de usuário do Instagram** (não a senha em chat).
2. **Autorizar o Google Drive** no navegador, criando/aceitando um OAuth Client ID próprio de Google Drive se ainda não houver. Uma IA com navegador autorizado poderá conduzir o formulário; o login, o consentimento e possíveis aprovações precisam da pessoa.
3. **Digitar a senha do Instagram no próprio Windows** quando o script solicitar e aprovar qualquer verificação de segurança/2FA no aplicativo. **Não fornecer senha/cookies/tokens ao chatbot.**
4. **Autorizar explicitamente uma publicação de teste** depois de visualizar o vídeo de teste; por fim, **aprovar a ativação do agendamento diário**. Sem essa aprovação, os scripts não agendam nem publicam automaticamente.
5. Se o Windows solicitar permissão de instalação (UAC) ou login da Microsoft/Google, **aprovar pessoalmente**. Confirmar que o notebook continuará ligado, conectado e com usuário Windows logado (pode estar com tela bloqueada).

## Como entregar o pacote a outra IA

Descompacte este ZIP num diretório **local** do Windows (exemplo `C:\Projetos\InstagramStoriesPessoal`), fora de pastas sincronizadas. Envie a essa IA a pasta inteira e a instrução: **"Leia PROMPT_PARA_IA.md e execute o plano, respeitando os pontos de aprovação humana"**.

Se a IA não puder executar comandos nesse computador, o pacote **não** instalará nada remotamente por si só; ela deverá orientar a execução local dos scripts.

## Começo rápido (operador humano)

No Windows PowerShell, dentro da pasta extraída, revise o script e rode:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\preparar_windows.ps1 -InstalarFerramentas
.\scripts\configurar_projeto.ps1 -InstagramUser SEU_USUARIO -DriveRemote 'gdrive:InstagramStories/Entrada' -Hora '09:00'
.\scripts\configurar_drive.ps1
.\scripts\verificar.ps1 -Sincronizar
```

Depois, somente com a pessoa presente:

```powershell
.\.venv\Scripts\python.exe stories.py set-password
.\.venv\Scripts\python.exe stories.py login
.\.venv\Scripts\python.exe stories.py preview
# Publica de verdade: SOMENTE apos aprovacão explicita e com video de teste
.\.venv\Scripts\python.exe stories.py post
# Agendamento automatico: SOMENTE depois de validar publicacao e de nova aprovacao
.\scripts\register_task.ps1 -At '09:00'
```

**Status deste pacote:** lógica local testada; **não** foram testadas instalação no seu Windows, conta Google, login Instagram ou publicação real. O `instagrapi` usa API **privada/não oficial**: risco de bloqueio, captcha/challenge e ruptura quando o Instagram mudar. Nenhum bypass de segurança está incluído.
