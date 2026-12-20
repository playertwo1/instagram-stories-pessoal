# Spec — adquirir `FileLock(process.lock)` em `resolve` (CLI) e `resolve_attempt()` (interface)

- **Repositório:** playertwo1/instagram-stories-pessoal
- **Base verificada:** `main` em `3200a0db` (20/12/2026, depois do merge do PR #42)
- **Data:** 20/12/2026
- **Origem:** auditoria de 19/12 do Revisor de PR (achado 3 do `instagram-stories-pessoal`), aprovada pelo Rafael em 20/12/2026 para abrir esta spec: "Sim, abrir PR com spec no instagram-stories-pessoal para adquirir FileLock(process.lock) em resolve e resolve_attempt()".
- **Tipo:** spec para outra pessoa implementar. Este PR não altera código.
- **Testes:** NOT_RUN. A suíte do repositório (`pytest`, `ruff`, `mypy`) não foi executada; a análise é só de leitura do código em `3200a0db`.

## 1. Problema

A interface, a CLI e a tarefa agendada compartilham o arquivo `state/process.lock` (`FileLock`) para que só um processo por vez mexa na fila e nas tentativas (`README.md:40`). Os caminhos de `sync` e de publicação respeitam esse lock, mas os caminhos de **verificação manual (`resolve`)** não.

### 1.1 Caminhos que adquirem o lock hoje
- CLI `sync`: `stories.py:520-523`, `FileLock(str(cfg.state_dir / 'process.lock'), timeout=0)`.
- CLI `post`: `stories.py:547-550`, `FileLock(str(STATE_DIR / 'process.lock'), timeout=0)`.
- Interface, sincronização: `sync_queue` em `stories_app/engine.py:829-832`, `FileLock(str(lpath), timeout=0)`, com `lpath = lock_path or (cfg.state_dir / 'process.lock')`.
- Interface, envio manual: `publish_confirmed` em `stories_app/engine.py:1021-1025`, mesmo padrão.

### 1.2 Caminhos de `resolve` que não adquirem o lock
- **CLI `resolve`:** o despacho em `stories.py:551-552` chama `resolve(...)` (`stories.py:367-382`) sem lock. `resolve` delega para `resolve_uncertain_attempt` (`stories_app/core/publish.py:236-295`).
- **Interface:** `AppBackend.resolve` (`stories_app/ui/backend.py:243-254`) chama `resolve_attempt` (`stories_app/engine.py:1100-1124`) sem lock, embora o backend tenha `self.lock_path` (`stories_app/ui/backend.py:59`). `resolve_attempt` também delega para `resolve_uncertain_attempt`.
- Nenhum dos dois recebe ou usa `lock_path`.

### 1.3 O que o `resolve` altera
- `find_resolvable_attempt` (`stories_app/core/queries.py:254-262`) aceita tentativas com status `'claimed'` ou `'unknown'`, pelo `--id` informado ou, sem `--id`, a mais recente.
- `resolve_uncertain_attempt` marca a tentativa como `posted` ou `failed` (`stories_app/core/publish.py:257-268` e `:278-287`) e apaga `work_dir/{id}.mp4` (`:269` e `:288`).
- O envio ativo usa exatamente esse arquivo: `execute_staged_publish` cria `staged = wdir / f'{attempt_id}.mp4'` (`stories_app/core/publish.py:135`) e envia a partir dele (`:182`).

### 1.4 Efeito
Se um `resolve` rodar enquanto outro processo está publicando:
1. A tentativa ativa está `'claimed'` e, por isso, é aceita pelo `resolve`. Sem `--id` (CLI), a mais recente `'claimed'` tende a ser justamente a do envio em andamento.
2. O `resolve` troca o status da tentativa ativa e apaga o MP4 de trabalho que o envio está usando.
3. Quando o envio termina, ele chama `mark_result`, que só aceita tentativas `'claimed'` ou `'unknown'` e, caso contrário, lança `ValueError('Tentativa inexistente ou já resolvida')` (`stories_app/core/queries.py:355-356`). O resultado real da publicação pode não ser registrado, e o envio pode falhar por falta do arquivo.
4. Se o `resolve` marcou `'not-posted'`, a tentativa vira `failed` e o vídeo volta à fila, mesmo que o Story tenha sido publicado. Isso abre espaço para publicação duplicada no dia seguinte ou em novo envio.

### 1.5 Ressalva sobre a interface
Na interface, o botão "Registrar verificação →" fica desativado enquanto a própria janela está ocupada (`stories_app/ui/history_tab.py:242`, e a lista em `:152-154`), e `_open_resolve_dialog` retorna sem fazer nada se `self._busy` (`stories_app/ui/actions.py:347-349`). Por isso, o risco dentro da mesma janela é baixo. O risco real é **entre processos diferentes**, por exemplo:
- envio agendado pelo `StoriesPessoal-CLI.exe` rodando enquanto o usuário usa `resolve` na CLI;
- envio agendado rodando enquanto o usuário registra a verificação na janela do app;
- duas janelas do app abertas, ou app e CLI ao mesmo tempo.

Não foi reproduzido (NOT_RUN).

## 2. Mudança desde a auditoria de 19/12

- A auditoria citou `stories.py:571-580` e `:822-823`, `stories_app/engine.py:977-997` e `stories_app/pipeline.py:265, :270, :288, :300`, na `main` `9a5034e7`.
- Depois disso, o **PR #19 foi mesclado** em 20/12/2026 às 11:51 (horário de Brasília), no commit `f4920f7`, "Extract shared core service layer with explicit RuntimeConfig". A lógica de resolução passou para `stories_app/core/publish.py:236-295`, e a busca da tentativa, para `stories_app/core/queries.py:254-262`.
- `stories_app/pipeline.py:250-301` ainda tem uma cópia de `resolve_uncertain_attempt`, com a mesma busca por `'claimed'`/`'unknown'` (`:263-271`) e a mesma remoção de `work_dir/{id}.mp4` (`:288`, `:300`). Na `main` atual, essa cópia não é chamada pela CLI nem pela interface; só aparece em testes (`tests/test_pipeline.py`).
- O problema continua: nenhum caminho de `resolve` adquire o lock na `main` `3200a0db`.
- **Ponto de atenção para quem implementar:** conferir as linhas de novo antes de começar, porque outros PRs abertos (#35, #36, #39, #40, #41) podem mudar a estrutura. Se algum deles voltar a usar a cópia de `pipeline.py`, ela também precisa ficar protegida pelo lock.

## 3. Objetivo

Fazer com que a verificação manual (`resolve` na CLI e "Registrar verificação" na interface) só altere tentativas e apague `work_dir/{id}.mp4` quando conseguir o mesmo `FileLock` de `process.lock` usado por `sync` e pela publicação. Quando o lock estiver ocupado, a operação deve ser recusada com mensagem clara, sem mudar o banco e sem apagar arquivos.

## 4. Requisitos

### 4.1 Aquisição do lock
- **CLI:** `resolve` deve rodar dentro de `FileLock(..., timeout=0)` sobre o mesmo arquivo usado por `sync` e `post`. Usar `current_runtime_config().state_dir / 'process.lock'`, como `sync` faz em `stories.py:522-523`, para respeitar `STATE_DIR` alterado por testes.
- **Interface:** `AppBackend.resolve` deve rodar dentro de `FileLock(str(self.lock_path), timeout=0)`, usando `self.lock_path`. Isso mantém o modo demonstração isolado, porque o backend de demonstração usa `tmp_dir / 'demo.lock'` (`stories_app/ui/demo.py:85`), e mantém os testes com `lock_path` próprio.
- **Onde colocar:** recomenda-se adquirir o lock nos pontos de entrada (despacho da CLI e `AppBackend.resolve`), como já é feito em `sync`/`post`. Também é aceitável adquirir dentro de `engine.resolve_attempt` e de `stories.resolve`, desde que o caminho do lock seja passado pelo chamador e que não haja aquisição dupla na mesma chamada.
- Não colocar o lock dentro de `resolve_uncertain_attempt` em `core/publish.py` usando só `cfg.state_dir`, porque o backend de demonstração e os testes com `lock_path` próprio deixariam de usar o lock deles. Se a implementação escolher centralizar no núcleo, deve receber `lock_path` como parâmetro.
- O lock deve cobrir a busca da tentativa, a alteração de status e a remoção do MP4, e ser liberado sempre, inclusive em erro (`with`).
- Criar a pasta do lock se ela não existir, como `sync_queue` faz (`stories_app/engine.py:830`).

### 4.2 Comportamento quando o lock está ocupado
- Não esperar pelo lock (`timeout=0`), como nos outros caminhos.
- Capturar `filelock.Timeout` e **não** deixar a mensagem padrão da biblioteca (`The file lock '...' could not be acquired.`) chegar ao usuário.
- **CLI:** escrever em `stderr` uma mensagem clara em português, por exemplo: "Outra operação está em andamento (sincronização ou publicação). Aguarde terminar e execute `resolve` de novo." Encerrar com código diferente de zero (sugestão: 1, igual ao tratamento geral de erro em `stories.py:574-576`).
- **Interface:** `AppBackend.resolve` deve devolver `{'ok': False, 'code': 'locked', 'message': '...'}` com mensagem clara, por exemplo: "Outra operação está em andamento (sincronização ou publicação agendada). Aguarde terminar e registre a verificação de novo." `_on_resolve_done` já mostra `res['message']` em aviso quando `ok` é `False` (`stories_app/ui/actions.py:360-368`), então a mensagem aparece sem mudança obrigatória na tela.
- Em ambos os casos, com o lock ocupado: nenhuma linha de `attempts` muda, nenhum `work_dir/*.mp4` é apagado e nenhum arquivo de estado é alterado.
- A verificação recusada não pode ser perdida em silêncio: a mensagem deve dizer que é preciso tentar de novo.

### 4.3 Comportamento com o lock livre
- Com o lock livre, o `resolve` continua funcionando como hoje: tentativa `'claimed'` ou `'unknown'` pode ser marcada como `posted` ou `not-posted` (`failed`), com as mesmas mensagens atuais.
- Uma tentativa `'claimed'` deixada por uma queda do processo continua resolvível, porque o sistema libera o lock quando o processo termina. A implementação não deve recusar `'claimed'` só pelo status.
- Tentativa inexistente ou já resolvida continua devolvendo a mensagem atual ("Não há publicação incerta a resolver." na CLI; `ok: False` na interface).

### 4.4 Compatibilidade
- Não mudar o formato do banco, os argumentos da CLI nem o contrato do `dashboard`.
- Não mudar o comportamento de `sync`, `post` e do envio manual.

## 5. Fora do escopo
- Mudar a regra de quais status podem ser resolvidos.
- Trocar o `FileLock` por outro mecanismo de bloqueio.
- Remover a cópia antiga em `stories_app/pipeline.py` (pode ser tratado em outro PR).
- Corrigir o agendamento com `run` ou o deadlock do `ffmpeg` (specs separadas).

## 6. Critérios de aceite
1. Com outro processo segurando `state/process.lock`, `resolve --posted` e `resolve --not-posted` na CLI não alteram nenhuma tentativa, não apagam `work_dir/{id}.mp4`, mostram a mensagem clara em português e terminam com código diferente de zero.
2. Com outro processo segurando o lock, `AppBackend.resolve` não altera nenhuma tentativa, não apaga `work_dir/{id}.mp4` e devolve `ok: False` com a mensagem clara.
3. Com o lock livre, `resolve` na CLI e na interface continua resolvendo tentativas `'claimed'` e `'unknown'` como hoje, e o MP4 de trabalho da tentativa resolvida é removido como hoje.
4. Uma tentativa `'claimed'` restante depois de um processo encerrado continua resolvível.
5. O lock é liberado depois do `resolve`, com sucesso ou com erro, e uma publicação seguinte consegue adquiri-lo.
6. O modo demonstração continua usando o próprio `demo.lock` e não cria nem usa `state/process.lock` real.
7. Nenhum caminho de `resolve` usado pela CLI ou pela interface fica sem lock.
8. Os testes existentes continuam passando.

## 7. Testes pedidos (todos NOT_RUN nesta spec)

### 7.1 Concorrência entre processos
- **Processo externo segurando o lock, CLI:** em um processo filho (ou com `FileLock` adquirido no teste, como em `tests/test_v1_contract.py:301-302`), segurar `process.lock`; criar uma tentativa `'claimed'` com `work_dir/{id}.mp4`; rodar `resolve` pela CLI. Verificar código de saída diferente de zero, mensagem em português, status da tentativa inalterado e MP4 ainda presente. NOT_RUN.
- **Processo externo segurando o lock, interface:** mesmo cenário chamando `AppBackend.resolve`. Verificar `ok: False`, mensagem clara, status inalterado e MP4 presente. NOT_RUN.
- **Envio ativo em outro processo:** processo A publica com um `uploader` falso que fica parado em um evento enquanto segura o lock; processo B chama `resolve --id <tentativa ativa> --not-posted`. Verificar que B é recusado, que o MP4 de trabalho continua existindo e que A termina e registra `posted` normalmente. Repetir com `AppBackend.resolve` no processo B. NOT_RUN.
- **Lock liberado depois:** depois que o processo externo solta o lock, repetir o `resolve` e verificar que ele funciona. NOT_RUN.

### 7.2 Casos normais e regressão
- `resolve` com lock livre para `'unknown'` e para `'claimed'` abandonada, nas duas resoluções. NOT_RUN.
- Tentativa inexistente ou já resolvida: mensagens atuais mantidas. NOT_RUN.
- Lock liberado após erro dentro do `resolve` (por exemplo, resolução inválida). NOT_RUN.
- Modo demonstração: `resolve` usa `demo.lock`. NOT_RUN.
- Suíte completa: `ruff check .`, `mypy stories.py stories_app/` e `pytest` (`.github/workflows/ci.yml:34-42`). NOT_RUN.

Os testes de concorrência devem usar `subprocess` ou processos separados, e não só threads, porque o cenário real é entre processos. Usar tempo limite nos testes para não travar a suíte.

## 8. Riscos
- **Lock adquirido no lugar errado:** se o lock ficar no núcleo usando `cfg.state_dir`, o modo demonstração e os testes com `lock_path` próprio podem passar a disputar o lock real.
- **Aquisição dupla:** se o lock for adquirido no ponto de entrada e de novo dentro da função chamada, a segunda aquisição falha com `Timeout`, porque instâncias diferentes de `FileLock` para o mesmo arquivo não são reentrantes entre si (observado com `filelock` 4.5.1 instalado no ambiente de verificação; o `requirements.txt` pede `filelock>=3.16,<4`). O `resolve` passaria a ser sempre recusado.
- **Mensagem técnica vazando:** se `Timeout` não for capturado, a CLI mostra `ERRO: The file lock '...' could not be acquired.` (`stories.py:574-576`), e a interface mostra o texto da exceção pelo worker (`stories_app/ui/workers.py:26-27`).
- **Cópia antiga em `pipeline.py`:** se algum PR aberto voltar a usá-la, ela precisa da mesma proteção.
- **Mudança de linhas:** a estrutura mudou com o PR #19; conferir o código atual antes de implementar.
- **Lock preso:** não se espera lock preso após queda, porque o bloqueio do sistema é liberado quando o processo termina. Ainda assim, o teste de liberação do item 7.1 ajuda a confirmar.

## 9. Arquivos provavelmente afetados na implementação
- `stories.py` (despacho de `resolve` e/ou função `resolve`)
- `stories_app/ui/backend.py` (`AppBackend.resolve`)
- `stories_app/engine.py` (`resolve_attempt`, se o lock for colocado ali)
- `stories_app/core/publish.py` (só se a implementação centralizar no núcleo, recebendo `lock_path`)
- Testes novos ou existentes em `tests/` (por exemplo `tests/test_core_service.py`, `tests/test_pipeline.py`, `tests/test_v1_contract.py`)
