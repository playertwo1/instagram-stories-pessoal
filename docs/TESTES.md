# Testes e aceite

| Caso | Resultado esperado |
| --- | --- |
| Consulta repetida nos três painéis, online/offline | Não sincroniza, inicia rodada, reserva ou publica. |
| Prévia B, rclone/cache muda a cabeça para A | Confirmar B não envia A. Atualizar prévia e reconfirmar; verificar mesmo nome com bytes diferentes. |
| Clique cancelado, vídeo recusado, conta trocada | Nenhum upload; cancelamento pré-reserva não cria tentativa. |
| Manual e Agendador concorrentes | Uma única reserva elegível; nenhum caminho ignora lock ou limite diário. |
| Envio incerto, crash ou queda de rede pós-chamada | Sem repetição automática; bloqueio sobrevive a reiniciar, fechar aviso ou mudar o dia. |
| Começa 23:59; publicação verificada 00:01; job 09:00 BRT | O Story conta para o dia novo; sem novo upload às 09:00. Horário incerto mantém bloqueio até verificação. |
| V2 pausa, retomada, Windows fora e disparo tardio | Arquivos/rodada intactos, não gastar item, não repor disparo perdido, nenhuma publicação só por retomar. |
| V2 render: enquadrar/preencher, rotação, áudio, cancelamento e disco cheio | Original intacto; cópia só passa se validada, pré-visualizada e confirmada. |
| Interface e privacidade | Teclado, DPI, sem bandeja, mais de 5 itens de histórico, sem tokens/nomes na notificação padrão. |

**Regressão observada (simulação, não postagem):** com o código da base, relógio falso e adaptador sem rede, a reserva feita em 01/12 às 23:59 BRT recebeu a publicação em 02/12 às 00:01 BRT. Foi contabilizada em 01/12 e o job simulado de 02/12 às 09:00 conseguiu publicar uma segunda vez no mesmo dia. Usar a fixture MEIA_NOITE como teste de regressão. Não copiar a lógica atual de contabilização para a UI.

No checkout, execute `python -m unittest discover -s tests -v` se a suíte atual confirmar esse comando. Não executar `post` real. Em CI use somente banco temporário, clipes sintéticos, relógio e adaptador falsos. Smoke do Agendador só com tarefa de teste inerte, mediante autorização e sem modificar tarefas existentes.
