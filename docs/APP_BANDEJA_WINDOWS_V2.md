# Stories na bandeja do Windows: V2

**Escopo:** pausa com data de retorno e enquadramento vertical com prévia. Esta proposta depende dos contratos e testes da [V1](https://github.com/playertwo1/instagram-stories-pessoal/pull/1); não substitui nem duplica a fila, o histórico ou a publicação confirmada. Revisar a spec agora; só iniciar implementação após a base da V1. Não altera o agendamento atual neste PR.

**Tecnologia:** Python (motor e interface), PySide6/Qt (bandeja e painel Windows), SQLite (estado persistente) e FFmpeg/ffprobe (render e validação local). A UI usa o mesmo motor e lock que a CLI e a tarefa do Windows; não migrar para Rust nem criar daemon.

## Referência visual

Exemplo de pausa até uma data e vídeo horizontal encaixado numa prévia vertical; gerar cópia local não publica. A imagem é conceitual, com dados fictícios.

![Referência visual da versão 2](referencias/stories-windows-v2.svg)

## Pausa até uma data

- No menu da bandeja e no painel, oferecer **Pausar até…**. Exibir a data e a próxima execução efetivamente elegível antes da confirmação, em horário de Brasília. Definir início do dia selecionado como fim da pausa; a publicação só volta no próximo disparo normal a partir daí. Mostrar **Pausado até DD/MM** e **Retomar agendamento**.
- Gravar a pausa por perfil no SQLite. O Agendador continua ativo, mas o motor verifica a pausa sob o lock antes de reservar ou publicar; pular o disparo não consome vídeo nem cria uma tentativa fictícia. Um disparo que começou a enviar antes da pausa não é interrompido. Remover/expirar a pausa não publica por si só. Nenhum envio atrasado em lote; preservar rodada, ordem e limite diário.
- Durante a pausa, permitir um envio manual somente mediante confirmação explícita de que a pausa continuará valendo depois. Continuam valendo bloqueios de sessão, mídia e resultado incerto; não oferecer atalho que os contorne. Reiniciar Windows, a bandeja ou o motor não apaga a pausa.

## Enquadramento com prévia

- Para vídeo não vertical, oferecer **Encaixar** (mostrar o vídeo inteiro com fundo sólido discreto) e **Preencher** (cortar, com ajuste de posição). Mostrar os limites de 9:16 e a área que será cortada. Nada se aplica sozinho, nenhum texto ou borda obrigatória. Reaproveitar a análise de orientação real da V1, inclusive rotação indicada pelo arquivo.
- Ao aplicar, renderizar uma cópia temporária local com FFmpeg em segundo plano, com progresso/cancelamento. Preservar original, áudio e proporção; validar o arquivo resultante com ffprobe e as regras do motor. Se não houver espaço, a renderização falhar ou o arquivo for trocado, apresentar motivo sem publicar. Limpar cópias abandonadas com política limitada; proteger as referenciadas por envio em andamento.
- Confirmar vendo a **cópia renderizada** e a conta de destino. Vincular aprovação à versão original, posição e rodada e ao hash da cópia final. Não trocar mídia, recorte ou conta sem nova confirmação. O vídeo renderizado não é outro item na fila: uma publicação confirmada consome o item original. A tarefa agendada não deve escolher recorte nem reutilizar cópia automaticamente.

## Aceite

- [ ] Agendamento falso durante/depois da pausa, virada de dia e retomada manual: nenhuma reserva nos disparos pulados, nenhuma publicação na retomada em si, mesma ordem de fila.
- [ ] Pausa e retomada concorrentes com envio manual/agenda, incluindo bloqueio por resultado incerto. Somente uma reserva elegível e nenhum envio duplicado.
- [ ] Encaixar e preencher em clips fictícios horizontal, quadrado e vertical, incluindo metadado de rotação e clip com áudio. Spot-check visual e validação de dimensões, duração e áudio.
- [ ] Render cancelado, disco cheio, fonte substituída, cópia adulterada e reinício entre prévia e envio: nada é publicado sem nova confirmação válida; original intacto.
- [ ] Smoke com relógio e adaptador simulados, sem login, upload real ou mudança da tarefa instalada.
