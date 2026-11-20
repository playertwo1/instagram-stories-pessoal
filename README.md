# Instagram Stories Automático — Conta Pessoal (Windows)

Automação diária para publicar **1 Story de vídeo por dia** em uma conta **pessoal** do Instagram (sem converter para Business e sem usar Meta Developers / Graph API), buscando vídeos `.mp4` de uma pasta do Google Drive via [rclone](https://github.com/rclone/rclone), embaralhando a fila sem repetição dentro da rodada (com estado persistido em SQLite) e publicando via [instagrapi](https://github.com/subzeroid/instagrapi) através do Agendador de Tarefas do Windows.

---

## Status Atual da Implantação no Windows

- **Pasta local instalada:** `C:\Users\fael\.gemini\antigravity\scratch\InstagramStoriesPessoal`
- **[CONCLUÍDO] Fase A (Pré-voo e Dependências):**
  - Python 3.11.0 (`.venv` isolado com `instagrapi==3.2.18`, `keyring`, `filelock`, `python-dotenv`, `tzdata`, `Pillow`, `curl_cffi`)
  - `rclone v1.76.0` instalado via `winget`
  - `FFmpeg / ffprobe 9.0.1` validados no `PATH`
  - Diretórios `data/cache`, `state/work`, `logs` e `backups` criados
  - 10/10 testes automatizados (`unittest`) e simulação de 60 dias (2 rodadas completas sem repetição) aprovados
- **[CONCLUÍDO] Fase B (Configuração do Projeto):**
  - Arquivo `.env` local configurado (ignorado pelo Git) para o usuário `faelpedrosa`, horário `09:00` (`America/Sao_Paulo`) e pasta do Google Drive `1JJ-OPy62rI7oHGIgmJuUF82ZePz7NjSJ` (`DRIVE_REMOTE=gdrive:{1JJ-OPy62rI7oHGIgmJuUF82ZePz7NjSJ}`).

---

## O Que Você Ainda Precisa Fazer (Passo a Passo)

Por motivos de segurança e privacidade, as etapas abaixo exigem **sua intervenção direta no seu computador** (para que senhas, tokens OAuth e códigos 2FA nunca passem por terceiros ou pelo Git).

Abra o **Windows PowerShell** e entre na pasta local do projeto:

```powershell
cd C:\Users\fael\.gemini\antigravity\scratch\InstagramStoriesPessoal
```

### Passo 1 — Configurar e Autorizar o Google Drive no `rclone` (Fase C)

1. Crie o seu próprio **OAuth Client ID** (tipo *Aplicativo para computador / Desktop App*) no [Google Cloud Console](https://console.cloud.google.com/) com a **Google Drive API** ativada, seguindo o guia detalhado em [`docs/GOOGLE_OAUTH.md`](docs/GOOGLE_OAUTH.md).
2. Certifique-se de que a pasta do Google Drive (`https://drive.google.com/drive/folders/1JJ-OPy62rI7oHGIgmJuUF82ZePz7NjSJ`) contém pelo menos **3 vídeos MP4 verticais** (codec H.264, proporção 9:16, duração entre 1 e 60 segundos, até 100 MiB).
3. No PowerShell, execute:
   ```powershell
   .\scripts\configurar_drive.ps1
   ```
4. No menu interativo do `rclone config`:
   - Digite **`n`** (*New remote*) e dê o nome **`gdrive`**
   - Em *Storage*, digite **`drive`** (*Google Drive*)
   - Informe seu **`client_id`** e **`client_secret`** criados no Google Cloud
   - Em *Scope*, escolha **`drive.readonly`** (somente leitura — nunca dê permissão total desnecessária)
   - Pressione Enter nas opções avançadas padrão e conclua a autorização no navegador quando ele abrir
   - Digite **`q`** para sair do configurador. O script testará automaticamente a listagem da sua pasta.
5. Sincronize os vídeos para o cache local e valide o formato de mídia com o `ffprobe`:
   ```powershell
   .\scripts\verificar.ps1 -Sincronizar
   ```
   *(Esse comando apenas baixa os `.mp4` para `data/cache`, verifica se estão no formato correto e monta a fila no SQLite — **não publica nada**).*

---

### Passo 2 — Salvar a Senha no Cofre do Windows e Fazer Login no Instagram (Fase D)

> **Aviso importante:** O `instagrapi` utiliza a API privada/não oficial do Instagram. Existe risco de o Instagram solicitar verificação (challenge/2FA) ou aplicar bloqueios temporários. Nunca tente contornar bloqueios automaticamente; resolva qualquer alerta pelo aplicativo oficial no celular.

No PowerShell local, execute:

```powershell
.\.venv\Scripts\python.exe stories.py set-password
```
- Digite a senha da conta `faelpedrosa` quando solicitado (a digitação fica oculta e a senha é salva diretamente no **Gerenciador de Credenciais do Windows** via `keyring`).

Em seguida, autentique e gere a sessão local (`state/session.json`, ignorada pelo Git):

```powershell
.\.venv\Scripts\python.exe stories.py login
```
- Caso o Instagram solicite código 2FA ou confirmação de login no celular, aprove no aplicativo.

---

### Passo 3 — Inspecionar a Fila e Fazer 1 Publicação Real de Teste (Fase E)

1. Veja o estado da fila e qual vídeo foi sorteado para ser o próximo:
   ```powershell
   .\.venv\Scripts\python.exe stories.py status
   .\.venv\Scripts\python.exe stories.py preview
   ```
2. **Somente quando você quiser publicar de verdade o vídeo indicado no `preview`**, execute:
   ```powershell
   .\.venv\Scripts\python.exe stories.py post
   ```
3. Confira no aplicativo do Instagram se o Story foi publicado com sucesso e verifique o registro atualizado:
   ```powershell
   .\.venv\Scripts\python.exe stories.py status
   .\scripts\backup_sqlite.ps1
   ```
   *(Se ocorrer erro de rede após o envio e o status ficar como `unknown`, o sistema travará novas postagens para evitar duplicação. Confira no app do Instagram se o Story entrou no ar e destrave com `.\.venv\Scripts\python.exe stories.py resolve --posted` ou `--not-posted`).*

---

### Passo 4 — Ativar o Agendamento Diário Automático no Windows (Fase F)

Depois de confirmar que o Story de teste funcionou:

1. Ative a tarefa diária no Agendador de Tarefas do Windows (padrão `09:00`):
   ```powershell
   .\scripts\register_task.ps1 -At '09:00'
   Get-ScheduledTask -TaskName 'InstagramStoriesPessoal'
   ```
2. **Requisitos para o agendamento rodar:**
   - O computador precisa estar **ligado**, **conectado à internet** e com a sua **conta do Windows logada** (a tela pode estar bloqueada com `Win + L`, mas a sessão do usuário precisa estar aberta para acessar o Cofre de Credenciais do Windows).
   - Se o computador estiver desligado às 09:00, a opção `StartWhenAvailable` fará no máximo **1 tentativa no mesmo dia** quando o PC for ligado, sem acumular nem postar vídeos atrasados de dias anteriores em lote.

---

## Comandos Úteis do Dia a Dia

```powershell
# Diagnóstico completo do ambiente local (não posta nada)
.\.venv\Scripts\python.exe stories.py doctor

# Sincronizar novos vídeos do Google Drive para o cache local
.\.venv\Scripts\python.exe stories.py sync

# Validar se todos os vídeos do cache atendem ao perfil MP4 H.264 9:16 (1-60s, <=100 MiB)
.\.venv\Scripts\python.exe stories.py media-check

# Ver fila do ciclo atual e histórico das últimas tentativas
.\.venv\Scripts\python.exe stories.py status

# Ver qual é o próximo vídeo da fila sem publicar
.\.venv\Scripts\python.exe stories.py preview

# Fazer backup consistente do banco SQLite em backups/
.\scripts\backup_sqlite.ps1

# Desativar/remover o agendamento automático do Windows (mantém dados e vídeos)
.\scripts\remover_agendamento.ps1 -Confirmar
```

---

## Documentação Completa

- [`LEIA_PRIMEIRO.md`](LEIA_PRIMEIRO.md) — Visão geral e entregáveis do projeto
- [`PROMPT_PARA_IA.md`](PROMPT_PARA_IA.md) — Roteiro estruturado por fases e gates de aprovação
- [`docs/GOOGLE_OAUTH.md`](docs/GOOGLE_OAUTH.md) — Como criar o OAuth Client ID próprio no Google Cloud e configurar o `rclone`
- [`docs/OPERACAO_E_FALHAS.md`](docs/OPERACAO_E_FALHAS.md) — Operação diária, normalização com FFmpeg e resolução de falhas
- [`docs/SEGURANCA.md`](docs/SEGURANCA.md) — Regras de segurança, armazenamento de credenciais e riscos de API privada
- [`docs/DEPENDENCIAS.md`](docs/DEPENDENCIAS.md) — Ferramentas de sistema e pacotes Python
- [`docs/CRITERIOS_ACEITE.md`](docs/CRITERIOS_ACEITE.md) — Checklist de validação antes da operação contínua
- [`docs/RELATORIO_EXECUCAO.md`](docs/RELATORIO_EXECUCAO.md) — Relatório técnico da instalação realizada no Windows
- [`docs/ESPECIFICACAO.md`](docs/ESPECIFICACAO.md) — Arquitetura, máquina de estados e modelo de dados SQLite
