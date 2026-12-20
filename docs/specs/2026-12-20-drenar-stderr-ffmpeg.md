# Spec — drenar o `stderr` do FFmpeg e evitar deadlock em `render_framed_copy()`

- **Repositório:** playertwo1/instagram-stories-pessoal
- **Base verificada:** `main` em `3200a0db` (20/12/2026, depois do merge do PR #42)
- **Data:** 20/12/2026
- **Origem:** auditoria de 19/12 do Revisor de PR (achado 2 do `instagram-stories-pessoal`), aprovada pelo Rafael em 20/12/2026 para abrir esta spec: "Sim, abrir PR com spec no instagram-stories-pessoal para drenar o stderr do ffmpeg e evitar deadlock em render_framed_copy()".
- **Tipo:** spec para outra pessoa implementar. Este PR não altera código.
- **Testes:** NOT_RUN. A suíte do repositório (`pytest`, `ruff`, `mypy`) não foi executada. Foi feita só uma reprodução isolada, chamando `render_framed_copy()` diretamente (ver seção 2).

## 1. Problema

`render_framed_copy()` (`stories_app/framing.py:87-237`) gera a cópia temporária 1080x1920 de um vídeo horizontal ou quadrado usando o FFmpeg. Ela é chamada pela interface, no worker de renderização (`stories_app/ui/widgets.py:498`).

### 1.1 Como o processo é iniciado e lido
- O comando usa `-loglevel error`, `-progress pipe:1` e `-nostats` (`stories_app/framing.py:122-145`). O progresso sai pelo `stdout`; mensagens de erro e de decodificação saem pelo `stderr`.
- O processo é iniciado com `subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf-8', errors='replace')` (`stories_app/framing.py:147-156`).
- O laço de progresso (`stories_app/framing.py:163-185`) só lê `proc.stdout.readline()` (`:172`). A cada volta ele confere `cancel_event` (`:164`) e, quando pedido, faz `terminate()` e, se preciso, `kill()` (`:166-170`).
- Depois do laço, `rc = proc.wait()` (`:186`) espera sem timeout, e só então `stderr_text = proc.stderr.read()` (`:187`) lê o `stderr`.
- Em caso de exceção, `proc.kill()` e `out_path.unlink(missing_ok=True)` (`:188-191`). O `finally` fecha os dois pipes (`:192-196`).
- Se o FFmpeg falhar (`rc != 0`) ou a saída ficar vazia, a cópia é apagada e o erro mostra os últimos 300 caracteres do `stderr` (`:200-202`).

### 1.2 Por que trava
O pipe de cada canal tem um buffer limitado pelo sistema operacional (64 KiB típico no Linux; cerca de 4 KiB no Windows, segundo a auditoria). Enquanto ninguém lê o `stderr`, o buffer enche e o FFmpeg fica bloqueado ao tentar escrever nele. Bloqueado, ele para de escrever o progresso no `stdout`, então `proc.stdout.readline()` nunca recebe fim de arquivo. O laço fica parado, `proc.wait()` da linha 186 nunca é alcançado e o `proc.stderr.read()` da linha 187, que liberaria o FFmpeg, também não.

Consequências:
1. O render fica travado para sempre. Como o worker roda em segundo plano, a interface pode continuar "renderizando" sem fim.
2. **O cancelamento também deixa de funcionar.** A checagem de `cancel_event` (`:164`) só acontece entre uma leitura e outra do `stdout`. Se `readline()` está bloqueado, o pedido de cancelamento nunca é visto.
3. Não há limite de tempo para o render: `proc.wait()` (`:186`) não tem timeout, e o laço pode ficar preso em `readline()`.
4. Se o processo do app for encerrado à força durante a trava, a cópia parcial fica em `work_dir/framed/` até a limpeza de cópias abandonadas (`cleanup_abandoned_copies`, `stories_app/framing.py:238-278`), que só remove arquivos com mais de 24 h ou além das 5 cópias mais recentes.

O gatilho são vídeos que passam na inspeção inicial, mas geram muitos erros de decodificação: MP4 com dados corrompidos no meio do arquivo, pacotes inválidos ou muitos erros de áudio. Com `-loglevel error`, cada erro vira uma linha no `stderr`; com centenas ou milhares de linhas, o volume passa do tamanho do buffer.

## 2. Evidência

### 2.1 Auditoria de 19/12
O deadlock foi reproduzido fora do app com um MP4 corrompido que gerou 166 KB no `stderr`: travou até o limite de 90 s; lendo `stdout` e `stderr` ao mesmo tempo, terminou normalmente.

### 2.2 Reprodução isolada em 20/12 (Linux, FFmpeg 7.1.6, `main` `3200a0db`)
Foi gerado um MP4 sintético de 10 s, 640x360, com áudio, e duas versões com bytes corrompidos no meio do arquivo (`mid` e `flip`). Chamando `render_framed_copy()` direto, com limite de 60 s imposto de fora:

| Arquivo | `inspect_media_file()` | `stderr` do FFmpeg com o canal drenado | `render_framed_copy()` |
|---|---|---|---|
| original íntegro | aceito (640x360, 10 s) | 0 bytes, código 0 | OK em 1,4 s |
| `mid` (20 KB sobrescritos) | aceito (640x360, 10 s) | 31 139 bytes, código 0 | OK em 1,8 s |
| `flip` (60 KB invertidos) | aceito (640x360, 10 s) | 96 770 bytes (1 249 linhas), código 0 | **travou até o limite de 60 s**; a cópia parcial (135 KB) ficou em `framed/` |
| truncado na metade | rejeitado (`moov atom not found`, duração 0) | 263 bytes, código 183 | não chega ao FFmpeg de render (barrado em `framing.py:104-107`) |

Leitura:
- Os dois arquivos corrompidos passam pela inspeção com ffprobe, porque o cabeçalho (`moov`) continua legível. Só um arquivo truncado é barrado antes do render.
- O arquivo `mid`, com 31 KB no `stderr`, terminou; o `flip`, com 96 KB, travou. Isso é coerente com um buffer de pipe de 64 KiB no Linux. No Windows, com buffer menor, um volume como o do `mid` já pode travar.
- Com o `stderr` drenado, o FFmpeg terminou com código 0 mesmo no arquivo muito corrompido. Ou seja, depois da correção o render pode até concluir e seguir para a validação da cópia (`:208-217`); o problema é só a leitura bloqueada.

A reprodução no Windows não foi feita (NOT_RUN).

## 3. Outros usos de subprocessos no repositório

Levantamento em `stories_app/` e `stories.py` na `main` `3200a0db`:
- `stories_app/framing.py:148` é o **único** `subprocess.Popen` que lê um canal linha a linha enquanto o outro fica sem leitura.
- `stories_app/tools.py:186-202` (`_run_cancellable`, usado por winget e rclone) usa `proc.communicate(timeout=...)` em fatias, que lê `stdout` e `stderr` juntos, e tem timeout e cancelamento com `_terminate_child` (`:135-154`). Não tem o mesmo problema.
- As demais chamadas usam `subprocess.run(..., capture_output=True, timeout=...)`, que também drena os dois canais e tem timeout: `stories_app/core/media.py:76` (ffprobe), `stories_app/core/media.py:290-296` (thumbnail com FFmpeg, timeout 90 s), `stories_app/core/sync.py:55` (rclone), `stories_app/ui/demo.py:37`, `stories_app/scheduler_info.py:114` e `:189`, e `stories_app/health.py`.

Portanto, nenhum outro ponto precisa da mesma correção. Eles ficam fora do escopo.

## 4. Objetivo

Garantir que `render_framed_copy()` nunca fique travado por causa do `stderr` do FFmpeg, que tenha um limite de tempo e que responda ao cancelamento mesmo quando o FFmpeg para de mandar progresso, encerrando o processo de forma limpa e apagando a cópia temporária em erro, timeout ou cancelamento, sem mudar o comportamento dos renders normais.

## 5. Requisitos

### 5.1 Drenar o `stderr` em paralelo
- Ao iniciar o FFmpeg, começar uma thread dedicada (daemon) que leia `proc.stderr` até o fim, enquanto o laço principal continua lendo o progresso no `stdout`.
- A thread deve guardar o `stderr` com **limite de memória**. Recomendado: manter só o final (por exemplo, os últimos 64 KiB), com `collections.deque` de linhas ou de blocos, ou um buffer circular. Também é aceitável gravar o `stderr` num arquivo temporário. O final é o que importa, porque a mensagem de erro usa `stderr_text[-300:]` (`:202`).
- Usar leitura em blocos ou por linha, tolerante a texto inválido (o `Popen` já usa `errors='replace'`).
- Depois que o processo termina, esperar a thread de `stderr` terminar com um tempo curto (por exemplo, `join(timeout=5)`), e usar o texto acumulado como `stderr_text`.
- Alternativa aceitável: trocar a leitura do `stdout` por leitura não bloqueante ou por seletores que atendam os dois canais. No Windows, `select` não funciona com pipes, então a thread dedicada é a opção recomendada por ser portável.
- Não usar `proc.communicate()` no lugar do laço, porque isso perderia o progresso em tempo real e a checagem de cancelamento durante o render, a menos que o progresso e o cancelamento sejam tratados de outra forma equivalente.

### 5.2 Timeout configurável
- Adicionar um limite de tempo total para o render, por exemplo um parâmetro `timeout: float | None` em `render_framed_copy()`, com padrão definido numa constante (sugestão: 300 s, bem acima do tempo de um vídeo de até 60 s; valor a confirmar por quem implementar).
- O limite deve ser verificado dentro do laço sem depender de o `stdout` produzir linhas. Como `readline()` bloqueia, recomenda-se ler o `stdout` também numa thread (ou usar leitura com espera limitada), para que o laço principal acorde periodicamente, confira o tempo e o cancelamento.
- Ao estourar o limite: encerrar o FFmpeg de forma limpa (ver 5.3), apagar `out_path` e lançar `RuntimeError` com mensagem clara em português, por exemplo: "A renderização da cópia local passou do tempo limite e foi interrompida." Incluir o final do `stderr` quando houver.

### 5.3 Encerramento limpo
- Reaproveitar o padrão já usado no cancelamento (`:166-170`): `proc.terminate()`, `proc.wait(timeout=5)` e, se não sair, `proc.kill()`. Garantir um `wait` final depois do `kill`, para não deixar processo zumbi.
- O mesmo encerramento vale para timeout, cancelamento e exceções.
- Opcional: extrair um auxiliar comum, no estilo de `_terminate_child` de `stories_app/tools.py:135-154`, sem mudar o comportamento desse outro módulo.
- Depois de encerrar, juntar as threads leitoras e fechar os pipes no `finally`, como hoje (`:192-196`).

### 5.4 Cancelamento durante bloqueio
- O cancelamento deve ser atendido mesmo quando o FFmpeg não escreve mais no `stdout`. Com a leitura do `stdout` fora da thread principal (5.2), o laço consegue conferir `cancel_event` periodicamente.
- A mensagem de cancelamento continua "Renderização cancelada pelo usuário." (`:198`).

### 5.5 Limpeza da cópia temporária
- Em erro, timeout, cancelamento ou falha de validação, apagar `out_path` com `unlink(missing_ok=True)`, como já é feito em `:190`, `:198`, `:201` e nas validações seguintes.
- Se o arquivo estiver em uso pelo processo recém-encerrado no Windows, tentar de novo algumas vezes com pequena espera antes de desistir; a falha de limpeza não deve esconder o erro original.
- Não apagar nem alterar o arquivo original.

### 5.6 Compatibilidade
- Manter a assinatura pública atual de `render_framed_copy()`; novos parâmetros devem ser opcionais e só por nome (`*`).
- Manter `FramedCopyResult`, o progresso de 0 a 99 durante o render e 100 no fim (`:219-220`), as mensagens atuais de erro e o comportamento com arquivos válidos.
- Manter o tratamento de FFmpeg ausente (`:157-158`).
- Não mudar o comando do FFmpeg de forma que altere a saída. Em especial, não tirar `-loglevel error` nem redirecionar o `stderr` para um lugar que impeça mostrar o motivo da falha.

## 6. Critérios de aceite

1. Um vídeo corrompido que gera mais de 64 KiB no `stderr` e passa na inspeção inicial não trava `render_framed_copy()`: a função termina (com sucesso ou com `RuntimeError`) em tempo limitado.
2. O caso reproduzido em 20/12 (arquivo `flip`, 96 770 bytes no `stderr`) termina normalmente quando executado com o código corrigido.
3. O progresso continua sendo informado durante o render, e o resultado de vídeos válidos é igual ao atual (1080x1920, áudio preservado quando existe).
4. Quando o FFmpeg falha, a mensagem continua mostrando o final do `stderr`, como em `:202`.
5. O uso de memória para guardar o `stderr` fica limitado, mesmo que o FFmpeg escreva megabytes.
6. Se o render passar do tempo limite, o FFmpeg é encerrado (`terminate`, depois `kill` se preciso), a cópia temporária é apagada e é lançado `RuntimeError` com mensagem clara.
7. O cancelamento é atendido mesmo quando o FFmpeg parou de escrever progresso no `stdout`, e a cópia temporária é apagada.
8. Em erro, timeout ou cancelamento, não sobra processo FFmpeg nem thread leitora viva, e não sobra cópia parcial em `framed/`.
9. O arquivo original não é alterado (mesmo SHA-256 antes e depois).
10. Os testes existentes de enquadramento continuam passando (`tests/test_v2_features.py`, `tests/test_async_ui_workers.py`).

## 7. Testes sugeridos

A suíte do repositório não foi executada (NOT_RUN). Sugestões para quem implementar:

1. **Unitário com processo simulado:** substituir `subprocess.Popen` por um processo falso (ou por um script Python chamado como subprocesso) que escreva mais de 64 KiB no `stderr` antes de escrever `progress=end` no `stdout` e sair com código 0. Hoje esse caso trava; com a correção deve terminar. Repetir com código de saída diferente de 0 e conferir que a mensagem de erro traz o final do `stderr`.
2. **Unitário de limite de memória:** processo simulado que escreve vários MB no `stderr`; conferir que o texto guardado não passa do limite definido e contém o final.
3. **Unitário de timeout:** processo simulado que não escreve nada e não termina; com timeout curto, conferir `terminate`/`kill`, `RuntimeError` de tempo limite e remoção de `out_path`.
4. **Unitário de cancelamento bloqueado:** processo simulado que não escreve no `stdout`; marcar `cancel_event` e conferir que o render termina com "Renderização cancelada pelo usuário." em tempo curto.
5. **Integração com MP4 corrompido (precisa de FFmpeg):** gerar um clipe sintético como em `tests/test_v2_features.py` (`_gen_synthetic_clip`), corromper bytes no meio do arquivo (por exemplo, inverter 60 KB a partir de 1/4 do tamanho), confirmar que `inspect_media_file()` ainda aceita o arquivo e chamar `render_framed_copy()` com um limite externo (por exemplo, thread com espera máxima). Conferir que termina, e que em caso de erro a cópia temporária foi apagada.
6. **Regressão:** rodar os testes existentes de enquadramento real (`test_real_ffmpeg_framing_horizontal_square_and_rotated_with_audio` e os de cancelamento em `tests/test_v2_features.py`).
7. **Windows:** repetir o teste 5 no Windows, onde o buffer do pipe é menor. NOT_RUN.

## 8. Riscos

- **Threads e fechamento de pipes:** fechar `proc.stderr` enquanto a thread leitora ainda lê pode gerar `ValueError: I/O operation on closed file`. Juntar as threads antes de fechar os pipes no `finally`.
- **Espera infinita na thread leitora:** se um processo filho do FFmpeg mantiver o pipe aberto, a leitura do `stderr` pode não terminar. Usar `join` com timeout.
- **Timeout curto demais:** máquinas lentas ou vídeos de 60 s com filtros podem demorar. Escolher um padrão folgado e permitir configuração.
- **Mudança de comportamento em arquivos corrompidos:** hoje alguns arquivos corrompidos travam; depois da correção eles podem terminar com código 0 e gerar uma cópia com falhas visuais. A validação posterior (`:208-217`) confere dimensões, duração e áudio, mas não a qualidade da imagem. Isso não é regressão, mas vale registrar.
- **Windows:** `terminate()` no Windows equivale a encerrar o processo; garantir que o `kill` seja aplicado se o processo não sair, e que o arquivo de saída possa ser apagado depois.
- **Conflito com PRs abertos:** outros PRs abertos (#35, #36, #39, #40, #41) podem mudar a estrutura do código. Conferir as linhas de novo antes de implementar.

## 9. Fora de escopo

- Os outros subprocessos do repositório (seção 3), que já drenam os dois canais e têm timeout.
- Mudanças na inspeção com ffprobe para detectar corrupção antes do render. Pode ser uma melhoria futura, mas não resolve o deadlock sozinha.
- A limpeza periódica de cópias abandonadas (`cleanup_abandoned_copies`).
- Os outros achados da auditoria de 19/12 (agendamento com `run`, `resolve` sem lock, ZIP e manifesto antigos), tratados em specs separadas.
