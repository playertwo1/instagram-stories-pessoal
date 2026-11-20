# Critérios de aceite e testes antes de declarar "pronto"

## Parte automatizável / sem credenciais

- [ ] Windows 10/11 e conta local do usuário identificados sem expor dados pessoais no relatório.
- [ ] Python >=3.11, `rclone`, `ffmpeg`, `ffprobe` instalados e no PATH.
- [ ] `.venv` isolado e dependências de `requirements.txt` instaladas sem erro.
- [ ] `python -m unittest discover -s tests -v` conclui sem falhas.
- [ ] `.env` com IG_USERNAME, DRIVE_REMOTE, POST_TIME, TIMEZONE, sem senha.
- [ ] `doctor`, `status`, `preview` e `media-check` executam sem fazer upload.
- [ ] Google Drive remoto lista pasta `InstagramStories/Entrada` em modo somente leitura.
- [ ] Arquivos do Drive aparecem somente no cache local, e SHA-256 reconhece duplicatas.
- [ ] Rodadas simuladas de 3 ou 30 vídeos não repetem antes de completar; novos vídeos entram na rodada seguinte.
- [ ] Testes de falha travam upload incerto e impedem repetição automática.

## Depende de usuário e testes reais

- [ ] Usuário autorizou Google OAuth no próprio navegador.
- [ ] Usuário digitou senha do Instagram no computador; 2FA resolvido pelo titular.
- [ ] Autenticação `instagrapi` validada em conta autorizada.
- [ ] Usuário aprovou um Story de teste e inspecionou o arquivo escolhido.
- [ ] Story realmente apareceu no Instagram; ID e histórico foram gravados.
- [ ] Usuário autorizou explicitamente o agendamento diário.
- [ ] A tarefa `InstagramStoriesPessoal` executou no horário escolhido com a sessão Windows logada.
- [ ] Depois de 7 dias, relatório de confiabilidade: dias OK, erros, intervenção humana, mudanças de dependências.

## Critério de NÃO PRONTO

Qualquer erro de autenticação não resolvido, não confirmação de Story real, ausência de OAuth Google ou agendamento não testado **impede** declarar implantação concluída. Entregar relatório com a etapa faltante em vez de forçar publicação.
