# Spec: trocar `run` por `post --scheduled` no agendamento criado pela interface

- Repositório: `playertwo1/instagram-stories-pessoal`
- Base conferida: `main` em `3200a0db4fd3df1ce7a7457d15faf6339fa5ed9f` (20/12/2026)
- Origem: auditoria somente leitura de 19/12/2026 (achado 1)
- Tipo: bug · Gravidade: P
- Status: spec para implementação por outra pessoa. Este PR não altera código.
- Testes da suíte do repositório: **NOT_RUN**

## 1. Contexto

O app de bandeja permite ativar a publicação diária pelo botão "Ativar agendamento" (rodapé, aba "Próximo" e checklist de diagnóstico). Esse botão chama `HealthService.register_task()` (`stories_app/health.py:506-513`), que chama `register_windows_task()` (`stories_app/scheduler_info.py:205-271`). A função monta a ação da tarefa `InstagramStoriesPessoal` no Agendador do Windows.

O caminho antigo, por script, já está correto: `scripts/register_task.ps1:21-23` registra `pythonw.exe` com `scripts/run_daily_hidden.pyw`, que chama `scripts/run_daily.ps1`, e este executa `stories.py post --scheduled` (`scripts/run_daily.ps1:14`). O problema está só no registro feito pela interface.

Observação sobre as linhas: a auditoria de 19/12 citou `stories.py:740-771` e `stories.py:749-750`. Na `main` atual, depois dos PRs #34, #37, #38 e #42, a definição da CLI está em `stories.py:465-497` e `--scheduled` em `stories.py:475-476`. O conteúdo é o mesmo.

## 2. Causa raiz

Em `register_windows_task()`:

- **Executável (`.exe` congelado)**, `stories_app/scheduler_info.py:220-224`: usa `StoriesPessoal-CLI.exe` se estiver na mesma pasta (senão o próprio `.exe`) e define `arg = 'run'`.
- **Fora do `.exe`**, `stories_app/scheduler_info.py:225-232`: usa `scripts/run_daily_hidden.pyw` se o arquivo existir (caminho correto). Se o arquivo não existir, cai no fallback `"<raiz>\\stories.py" run` (linha 232).

`stories.py` não define o subcomando `run`. Os subcomandos são `status, sync, set-password, login, doctor, preview, media-check, post, resolve, dashboard, pause, resume, gui` (`stories.py:467-492`). O comando diário correto é `post --scheduled` (`stories.py:475-476`), que só publica depois de `POST_TIME` e no máximo uma vez por dia.

Verificação feita nesta spec: `python3 stories.py run` responde `error: argument command: invalid choice: 'run'` e sai com código 2.

Consequência: quando a tarefa é **criada pela interface** no `.exe` (ou no fallback sem `run_daily_hidden.pyw`), o Agendador chama um comando inexistente todo dia. O argparse encerra com código 2 antes de qualquer publicação, e o Story do dia não sai.

Detalhe novo: se o `.exe` da bandeja (`StoriesPessoal.exe`) for usado no lugar do CLI, a falha é a mesma. A conversão automática para `gui` só vale quando não há argumento ou o argumento é `--demo`/`--minimized` (`stories.py:494-496`); `run` segue para o argparse e é recusado. O `StoriesPessoal-CLI.exe` é gerado com `--console` (`scripts/build_release.ps1:85-87`), a partir do mesmo `stories.py`.

### Tarefa que já existe

Quando a tarefa já existe, o bloco `$existing` (`stories_app/scheduler_info.py:240-243`) só executa `Enable-ScheduledTask` e `Set-ScheduledTask -Trigger`, com o novo horário. **Ele não troca a ação nem os argumentos.** Por isso, corrigir apenas a criação não conserta as tarefas que a interface já criou com `run`: clicar de novo em "Ativar agendamento" só reativa a tarefa e ajusta o horário, e o argumento errado continua lá.

Outros pontos que afetam a migração:

- O botão "Ativar agendamento" fica escondido quando a tarefa existe e está ativa (`stories_app/ui/shell_widgets.py:131`). Uma tarefa com `run`, se estiver ativa, só é "reativada" pela interface se o usuário conseguir chegar ao botão por outro caminho, por exemplo se a tarefa estiver desativada.
- Salvar outro horário na configuração chama `update_task_time()` (`stories_app/scheduler_info.py:178-198`, usado em `stories_app/ui/app.py:155`), que também só troca o gatilho.
- `inspect_windows_task()` (`stories_app/scheduler_info.py:48-175`) lê estado, horário e último resultado, mas **não lê a ação** (programa e argumentos). Hoje a interface não tem como saber que a tarefa usa `run`.
- Depois que a tarefa falha, o diagnóstico mostra só um aviso genérico: "Ativa, mas a última execução terminou com erro" (`stories_app/health.py`, `_schedule_check`, com o código de saída no detalhe técnico).
- `scripts/register_task.ps1:19` se recusa a mexer numa tarefa que já existe. Ele não serve para migrar, mas também não quebra nada.

## 3. Proposta

### 3.1 Criação de tarefa nova

1. No `.exe` (`scheduler_info.py:224`), trocar `arg = 'run'` por `arg = 'post --scheduled'`. Manter a escolha atual do executável (`StoriesPessoal-CLI.exe` ao lado, senão o próprio `.exe`).
2. No fallback fora do `.exe` (`scheduler_info.py:232`), trocar `arg = f'"{...stories.py}" run'` por `arg = f'"{...stories.py}" post --scheduled'`.
3. Não mudar o caminho com `scripts/run_daily_hidden.pyw` (linhas 228-231), que já está correto.
4. Não adicionar um subcomando `run` à CLI só para aceitar o argumento antigo. O comando documentado continua sendo `post --scheduled`.

### 3.2 Atualização de tarefa já registrada com `run`

Quando a tarefa já existir (`scheduler_info.py:240-243`), além de reativar e ajustar o horário, corrigir a ação **somente se ela for a ação quebrada criada pela interface**:

- Ler a ação atual da tarefa existente (`$existing.Actions[0].Execute` e `.Arguments`).
- Considerar quebrada quando os argumentos, sem espaços nas pontas, forem exatamente `run`, ou terminarem em `stories.py" run` / `stories.py run`.
- Nesse caso, substituir a ação por uma nova, com o executável e os argumentos calculados do mesmo jeito que na criação (3.1) e com o mesmo diretório de trabalho, usando `Set-ScheduledTask -Action`. Manter gatilho, configurações e principal.
- Se a ação for outra (por exemplo `pythonw.exe "…\\scripts\\run_daily_hidden.pyw"`, criada por `scripts/register_task.ps1`, ou uma ação personalizada pelo usuário), **não alterar a ação**. Só reativar e ajustar o horário, como hoje.
- A correção precisa acontecer mesmo que o botão "Ativar agendamento" esteja escondido. Recomendação: incluir a mesma verificação e correção em `update_task_time()`, que roda quando o usuário salva o horário, **ou** fazer a correção uma vez na abertura do app, só se a ação for a quebrada. A escolha fica com quem implementar, mas pelo menos um caminho precisa alcançar a tarefa ativa já criada com `run`.
- Recomendação opcional: fazer `inspect_windows_task()` também devolver o programa e os argumentos da ação, para o diagnóstico avisar "A tarefa agendada usa um comando antigo" e oferecer a correção. Isso não é obrigatório para fechar o bug.

### 3.3 Mensagens

- Se a ação foi corrigida, a mensagem de sucesso pode dizer isso, por exemplo: "Agendamento diário ativado às HH:MM. O comando da tarefa foi atualizado."
- Manter as mensagens de erro atuais e a sanitização (`sanitize_text`).

## 4. Critérios de aceite

1. No `.exe`, uma tarefa nova criada por "Ativar agendamento" tem como ação `StoriesPessoal-CLI.exe post --scheduled` (ou o próprio `.exe` `post --scheduled`, se o CLI não estiver ao lado).
2. Fora do `.exe`, com `scripts/run_daily_hidden.pyw` presente, a tarefa nova continua usando `pythonw.exe` com esse script.
3. Fora do `.exe`, sem `scripts/run_daily_hidden.pyw`, a tarefa nova usa `"<raiz>\\stories.py" post --scheduled`.
4. Nenhuma tarefa criada ou atualizada pela interface fica com o argumento `run`.
5. Uma tarefa existente cuja ação seja `run` (ou `"…stories.py" run`) passa a usar o comando correto depois da ativação pela interface, e também pelo caminho extra escolhido em 3.2 quando o botão estiver escondido. O horário pedido, o estado ativado e as demais configurações são mantidos.
6. Uma tarefa existente criada por `scripts/register_task.ps1` (`run_daily_hidden.pyw`) ou com ação personalizada não tem a ação alterada.
7. `scripts/register_task.ps1` continua funcionando como hoje.
8. `post --scheduled` continua respeitando `POST_TIME`, a pausa e o limite de uma publicação por dia. Nada muda no pipeline.
9. Fora do Windows e com horário inválido, o comportamento e as mensagens atuais continuam iguais.

## 5. Testes sugeridos

### Automatizados (suíte do repositório): NOT_RUN

- Em `tests/test_setup_checklist_and_2fa.py` (`RegisterWindowsTaskTests`, que já captura o comando PowerShell com `runner=fake_run`):
  - Com `sys.frozen = True` e `StoriesPessoal-CLI.exe` ao lado, o script gerado contém `post --scheduled` e não contém `-Argument 'run'`.
  - Com `sys.frozen = True` e sem o CLI ao lado, o mesmo vale para o próprio `.exe`.
  - Sem `frozen` e sem `run_daily_hidden.pyw`, o fallback contém `"stories.py" post --scheduled`.
  - Sem `frozen` e com `run_daily_hidden.pyw`, continua usando o script oculto.
  - O ramo `$existing` contém a troca condicional da ação só para argumentos `run` / `stories.py" run`.
- Testes atuais de `register_windows_task` (fora do Windows, horário inválido, `Interactive`/`Limited`, invalidação de cache) continuam passando.

### Manuais no Windows (com o pacote `.exe` v2.1.x ou posterior): NOT_RUN

1. **Criação no `.exe`:** apagar a tarefa `InstagramStoriesPessoal` se existir, abrir `StoriesPessoal.exe` e clicar em "Ativar agendamento". Conferir com:
   `Get-ScheduledTask -TaskName InstagramStoriesPessoal | Select-Object -ExpandProperty Actions | Format-List Execute,Arguments`
   Esperado: argumentos `post --scheduled`.
2. **Execução real:** rodar `Start-ScheduledTask -TaskName InstagramStoriesPessoal` e conferir `LastTaskResult` com `Get-ScheduledTaskInfo`. Esperado: não é 2, e o log ou o histórico mostra a execução do `post --scheduled` (publicação, ou recusa esperada por horário ou pausa).
3. **Migração:** criar à mão uma tarefa com a ação antiga (`StoriesPessoal-CLI.exe run`), ativada. Acionar a correção pelo caminho escolhido em 3.2 e conferir que os argumentos viraram `post --scheduled`, com o horário mantido.
4. **Tarefa do script:** criar a tarefa com `scripts/register_task.ps1 -At HH:MM`, acionar a interface (ativação ou salvamento de horário) e conferir que a ação continua `pythonw.exe "…\\run_daily_hidden.pyw"`.
5. **CLI:** `StoriesPessoal-CLI.exe run` deve falhar com `invalid choice: 'run'` (código 2). `StoriesPessoal-CLI.exe post --scheduled --help` deve ser aceito.

## 6. Riscos

- **Trocar uma ação personalizada:** se a detecção for ampla demais, pode sobrescrever uma ação que o usuário ajustou. Por isso a troca deve valer só para argumentos exatamente iguais a `run` ou ao fallback `"…stories.py" run`.
- **Caminho do executável mudou:** se o app foi movido de pasta depois do registro, a ação regravada passa a apontar para o local atual. Isso é desejável, mas precisa ser conferido no teste manual 3.
- **Permissão:** a tarefa é do usuário atual, com `RunLevel Limited` e `LogonType Interactive`. Trocar a ação deve funcionar sem administrador, como o registro atual. Confirmar no Windows.
- **Janela de console:** o `StoriesPessoal-CLI.exe` é `--console`, então a execução diária pode abrir uma janela de console por um instante. Isso já acontece hoje com o argumento `run` e não faz parte deste bug, mas vale registrar.
- **Execução concorrente:** a tarefa usa `MultipleInstances IgnoreNew`, e o pipeline tem trava própria. A troca de comando não muda isso.
- **Aspas no PowerShell:** os argumentos `post --scheduled` não têm aspas nem espaços problemáticos. Mesmo assim, manter `_ps_quote` nos valores interpolados.

## 7. Fora do escopo

- Implementar código neste PR.
- Mudar `scripts/register_task.ps1`, `scripts/run_daily.ps1` ou `scripts/run_daily_hidden.pyw`.
- Outros achados da auditoria de 19/12 (deadlock do ffmpeg, lock em `resolve`, ZIP e manifesto antigos), que têm specs próprias.
