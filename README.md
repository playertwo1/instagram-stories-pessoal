# Instagram Stories Pessoal — App de Bandeja & Automação Windows

[![Release v2.2.0](https://img.shields.io/badge/Release-v2.2.0-ffd0e3?style=for-the-badge&logo=github&logoColor=11121b)](https://github.com/playertwo1/instagram-stories-pessoal/releases/tag/v2.2.0)
[![Windows](https://img.shields.io/badge/Windows-10%20%2F%2011-171823?style=for-the-badge&logo=windows&logoColor=a6ebcd)](https://github.com/playertwo1/instagram-stories-pessoal/releases/tag/v2.2.0)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-26354a?style=for-the-badge&logo=python&logoColor=b9d9ff)](requirements.txt)
[![Tests](https://img.shields.io/badge/Tests-22%20passing-1c332b?style=for-the-badge)](tests)

Automação diária e painel na bandeja do Windows para publicar **1 Story de vídeo por dia** em uma conta **pessoal** do Instagram (sem converter para conta Business e sem depender de Graph API), sincronizando `.mp4` de uma pasta do Google Drive via `rclone` (somente leitura), mantendo fila aleatória persistida em SQLite sem repetições na rodada, e com interface gráfica em **PySide6/Qt**.

---

## Principais Recursos

### V1 — App de Bandeja, Prévia, Fila e Recuperação Segura
- **Bandeja do Windows (`QSystemTrayIcon`):** acesso rápido ao painel, atualização da fila e estado resumido (*Pronto*, *Publicado às HH:mm*, *Próximo previsto às HH:mm*, *Pausado até DD/MM*, *Precisa de atenção*, *Sem vídeos* ou *Sem conexão*), sem notificar nomes de arquivos/contas por padrão e sem publicação por um clique.
- **Aba Próximo:** miniatura local, duração, validação via `ffprobe`, botão **Ver vídeo** (player local sem publicar) e **Publicar agora** com diálogo de confirmação vinculado à conta, rodada, posição e **SHA-256** do arquivo.
- **Aba Fila:** exibe os próximos vídeos na ordem exata da rodada congelada no SQLite, vídeos indisponíveis e novas mídias que entrarão apenas na próxima rodada (leituras nunca embaralham nem sincronizam sozinhas).
- **Aba Histórico:** lista paginada (mais recentes primeiro) com filtros por data e situação (*Publicado*, *Falhou antes do envio*, *Resultado incerto*, *Em andamento*), origem (`Manual`, `Agendada`, `Legado`) e erros sanitizados (sem senhas, tokens ou tracebacks).
- **Agendamento & Inicialização:** exibe o status da tarefa `InstagramStoriesPessoal` no Agendador de Tarefas do Windows em modo somente leitura e oferece opção separada para iniciar o painel na bandeja com o Windows (desligada por padrão).

### V2 — Pausa Programada e Enquadramento 9:16
- **Pausa até uma data:** pause publicações agendadas até o início de uma data escolhida (horário de Brasília) mantendo intacta a ordem da fila e sem publicar dias pulados em lote ao retomar. Envio manual durante a pausa exige confirmação explícita mantendo a pausa ativa.
- **Enquadramento 9:16 com prévia:** para vídeos horizontais ou quadrados (incluindo detecção real de metadados de rotação), escolha **Encaixar** (vídeo inteiro com fundo `#11121B`) ou **Preencher** (corte 9:16 com ajuste de posição), gerando uma cópia local em segundo plano com FFmpeg (progresso, cancelamento, preservação de áudio e original intacto).

---

## Prévia Conceitual da Interface

| V1 · Bandeja, Próximo, Fila e Histórico | V2 · Pausa e Enquadramento 9:16 | Recuperação de Resultado Incerto |
| :---: | :---: | :---: |
| ![V1](docs/referencias/stories-windows-v1.svg) | ![V2](docs/referencias/stories-windows-v2.svg) | ![Recuperação](docs/referencias/stories-resultado-incerto.svg) |

---

## Garantias de Integridade e Segurança

- **Trava por resultado incerto:** qualquer timeout, queda ou resposta inconclusiva após iniciar o upload marca a tentativa como `unknown` e bloqueia novos envios (manuais ou agendados) até verificação humana explícita no app oficial do Instagram.
- **Anti-troca silenciosa (`PREVIA_TROCADA`):** se a sincronização ou o disco trocarem o primeiro vídeo da fila ou seus bytes após a prévia, o envio é abortado antes de reservar tentativa.
- **Proteção na virada de meia-noite (`MEIA_NOITE`):** a contabilização diária em `America/Sao_Paulo` usa o instante observado da publicação; um envio iniciado às `23:59` e confirmado às `00:01` conta para o dia novo e impede um segundo Story às `09:00`.
- **Concorrência segura:** interface, CLI e tarefa agendada compartilham `state/process.lock` (`FileLock`) e transações `BEGIN IMMEDIATE` no SQLite com índice único diário.
- **Credenciais protegidas:** senha armazenada no **Gerenciador de Credenciais do Windows** (`keyring`) e sessão em `state/session.json` (ignorado pelo Git). Nenhuma senha ou mídia é incluída no repositório ou nas releases.

---

### Novidades da 2.2.0

- Ajustes de interface e acessibilidade, estado vazio da aba **Próximo** e rótulos de fuso horário em pausa, rodapé e diagnóstico.
- Menos E/S: a janela só atualiza quando o estado muda, e a preparação da mídia copia e calcula o hash uma única vez.
- Banco SQLite com versão de esquema e novos índices; a base da 2.1.0 é atualizada automaticamente.
- Render de enquadramento com limite de tempo e encerramento correto dos processos ao sair da bandeja.

## Download Rápido (Windows x64)

Baixe na página da [**última release**](https://github.com/playertwo1/instagram-stories-pessoal/releases/latest):

- **`StoriesPessoal-Setup-<versão>.exe`** — Instalador recomendado. Não pede administrador, cria o atalho no menu Iniciar e habilita a atualização pelo painel.
- **`StoriesPessoal.exe`** — Aplicativo standalone de bandeja e painel (abre direto a interface gráfica).
- **`StoriesPessoal-CLI.exe`** — Executável de terminal e Agendador (sem dependência do Qt).
- **`StoriesPessoal-<versão>-Windows-x64.zip`** — Pacote portátil completo com ambos os executáveis, `.env.example` e documentação.
- **`SHA256SUMS.txt`** — Checksums SHA-256 para verificação de integridade.

### Instalação e atualizações

- O instalador sugere `%LOCALAPPDATA%\Programs\StoriesPessoal`. Se você já usa a versão portátil, **escolha a mesma pasta** para manter `.env`, `state\`, `data\` e o agendamento.
- Com o painel aberto (inclusive na bandeja), o app consulta o GitHub uma vez por dia. Havendo versão nova, mostra um aviso; ao clicar em **Atualizar agora**, ele baixa o instalador, confere o SHA-256, fecha, atualiza e abre de novo.
- Nada é instalado sem o seu clique, nem durante um envio ou sincronização. No menu da bandeja é possível procurar na hora ou desligar a consulta automática.
- Versões até a 2.2.2 não têm esse recurso: instale a nova uma vez à mão.
- Desinstalar mantém seus dados na pasta. Os executáveis não têm assinatura digital, então o Windows SmartScreen pode exibir um aviso.

### Configuração e diagnóstico no painel

O painel tem as abas **Configuração** (edita o `.env`, guarda a senha no cofre do Windows) e **Diagnóstico** (testa tudo e diz o que refazer). Detalhes em [docs/CONFIGURACAO_E_DIAGNOSTICO.md](docs/CONFIGURACAO_E_DIAGNOSTICO.md).

### Testar agora sem conta real (modo demonstração)

```powershell
.\StoriesPessoal.exe --demo
```

O modo `--demo` cria um banco e vídeos sintéticos temporários isolados — não lê seu `.env`, não acessa o Google Drive e não faz login nem upload no Instagram.

### Pré-requisitos externos no Windows
- **`ffmpeg` e `ffprobe`** no `PATH` (prévia, validação de mídia e renderização 9:16).
- **`rclone`** no `PATH` (caso utilize sincronização somente leitura do Google Drive).
- Arquivo **`.env`** na mesma pasta do executável (use `.env.example` como modelo) para uso com o perfil real.

---

## Instalação a partir do Código-Fonte

### 1. Preparar ambiente e dependências

```powershell
# Dependências base do motor/CLI (Python >= 3.11)
.\scripts\preparar_windows.ps1 -InstalarFerramentas

# Dependência opcional para o painel/bandeja Windows
.\.venv\Scripts\python.exe -m pip install -r requirements-ui.txt
```

### 2. Configurar projeto e Google Drive (somente leitura)

1. Configure o `.env` local com `.\scripts\configurar_projeto.ps1 -InstagramUser SEU_USUARIO -Hora '09:00'`.
2. Siga [`docs/GOOGLE_OAUTH.md`](docs/GOOGLE_OAUTH.md) para criar seu OAuth Client ID e execute:
   ```powershell
   .\scripts\configurar_drive.ps1
   .\scripts\verificar.ps1 -Sincronizar
   ```

### 3. Credenciais do Instagram (execução humana local)

> [!WARNING]
> O projeto utiliza `instagrapi` (API privada/não oficial). Nunca compartilhe senhas ou `state/session.json`, e resolva qualquer verificação de segurança (2FA/challenge) diretamente pelo aplicativo oficial do Instagram.

```powershell
.\.venv\Scripts\python.exe stories.py set-password
.\.venv\Scripts\python.exe stories.py login
```

### 4. Abrir o painel ou agendar execução diária

```powershell
# Abrir o painel de bandeja
.\.venv\Scripts\python.exe stories.py gui

# Ativar tarefa diária no Agendador de Tarefas do Windows (requer sessão Windows logada)
.\scripts\register_task.ps1 -At '09:00'
```

---

## Comandos Úteis

```powershell
# Painel gráfico (ou StoriesPessoal.exe)
.\.venv\Scripts\python.exe stories.py gui
.\.venv\Scripts\python.exe stories.py gui --demo

# Consulta estruturada somente leitura (JSON v1)
.\.venv\Scripts\python.exe stories.py dashboard --json

# Pausa / retomada programada (V2)
.\.venv\Scripts\python.exe stories.py pause --until 2027-01-05
.\.venv\Scripts\python.exe stories.py resume

# Operações do motor CLI
.\.venv\Scripts\python.exe stories.py doctor
.\.venv\Scripts\python.exe stories.py sync
.\.venv\Scripts\python.exe stories.py media-check
.\.venv\Scripts\python.exe stories.py status
.\.venv\Scripts\python.exe stories.py preview
.\.venv\Scripts\python.exe stories.py post            # publica 1 Story manualmente
.\.venv\Scripts\python.exe stories.py resolve --posted # ou --not-posted

# Backup SQLite e remoção de agendamento
.\scripts\backup_sqlite.ps1
.\scripts\remover_agendamento.ps1 -Confirmar
```

---

## Testes e Build Local

```powershell
# Executar toda a suíte automatizada (22 testes isolados, sem login/upload real)
.\.venv\Scripts\python.exe -m unittest discover -s tests -v

# Gerar nova build empacotada localmente (.exe + .zip + SHA256SUMS.txt)
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\build_release.ps1 -Version v2.2.0
```

---

## Estrutura do Projeto

```text
├── stories.py                  # Motor principal, SQLite, FFprobe/FFmpeg e CLI (sem exigir Qt)
├── stories_app/
│   ├── engine.py               # Contrato JSON v1, publicação vinculada ao candidato, pausa e recuperação
│   ├── framing.py              # Análise de rotação e renderização local 9:16 (Encaixar / Preencher)
│   ├── sanitizer.py            # Sanitização de mensagens e classificação de erros
│   ├── scheduler_info.py       # Leitura não destrutiva do Agendador do Windows
│   └── ui/                     # Interface opcional em PySide6/Qt (bandeja, abas, diálogos e tema escuro)
├── scripts/                    # Scripts PowerShell de instalação, backup, agendamento e build local
├── tests/                      # Suíte unittest (ciclo, preflight, contrato V1, V2 e smoke UI)
└── docs/                       # Especificações V1/V2, contrato, segurança, OAuth e referências visuais
```

---

## Documentação Adicional

- [`docs/APP_BANDEJA_WINDOWS.md`](docs/APP_BANDEJA_WINDOWS.md) — Especificação V1 (bandeja, prévia, fila, histórico e recuperação)
- [`docs/APP_BANDEJA_WINDOWS_V2.md`](docs/APP_BANDEJA_WINDOWS_V2.md) — Especificação V2 (pausa até data e enquadramento 9:16)
- [`docs/CONTRATO.md`](docs/CONTRATO.md) · [`docs/DESIGN_BANDEJA.md`](docs/DESIGN_BANDEJA.md) · [`docs/TESTES.md`](docs/TESTES.md)
- [`docs/GOOGLE_OAUTH.md`](docs/GOOGLE_OAUTH.md) · [`docs/OPERACAO_E_FALHAS.md`](docs/OPERACAO_E_FALHAS.md) · [`docs/SEGURANCA.md`](docs/SEGURANCA.md)
- [`docs/ESPECIFICACAO.md`](docs/ESPECIFICACAO.md) · [`docs/CRITERIOS_ACEITE.md`](docs/CRITERIOS_ACEITE.md)
