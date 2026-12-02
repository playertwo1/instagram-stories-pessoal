# Contrato proposto · UI, motor e SQLite

## Separação
A bandeja consulta um snapshot estruturado e sem efeitos colaterais (por exemplo, CLI dedicada com JSON versionado ou serviço in-process Python). O controlador converte este modelo em UI. Não fazer parsing de stdout legado. Consultas ao Agendador servem só para indicar previsão; nunca disparam a tarefa.

- Snapshot: versão, instante de leitura, estado de atualização, rodada, vídeo candidato, paginação do histórico, agenda lida e motivo sanitizado de bloqueio.
- Identidade do candidato: conta, rodada, posição, ID, SHA-256 do original. ID de cópia mais hash final na V2. Qualquer troca invalida a confirmação.
- Publicação manual: leitura + prévia; autorização explícita; lock partilhado; validação de identidade, dia e bloqueios; reserva atômica; validação da cópia fora da UI; adaptador do motor; resultado durável. Não substituir candidato. O Agendador continua com o motor e os controles existentes.
- Estados atuais: `claimed`, `posted`, `failed`, `unknown`. Cancelar antes da reserva não cria histórico; falha anterior à chamada comprovadamente sem envio admite nova confirmação; eventual publicação ambígua bloqueia até conciliação manual. Não usar exit code ou ausência de Story expirado para concluir sucesso/falha.
- Separar início, publicação observada (com evidência) e confirmação. Persistir referências em UTC e comparar dias em `America/Sao_Paulo`. Se o processo cruza meia-noite e a data real de eventual publicação não é conhecida, não liberar nova tentativa em nenhum dia plausível até verificar. Não usar carimbo de encerramento como prova da hora de publicação.
- V2 pausa: estado durável em SQLite, aplicado dentro do lock antes de reserva automática; expiração/retomada não envia e não recupera horário antigo. Envio manual durante pausa exige confirmação explícita; regras de elegibilidade continuam iguais.
