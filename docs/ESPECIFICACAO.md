# Especificação técnica revisada — Stories automático para Instagram pessoal

Data: 2026-11-19 | Status: decisão arquitetural consolidada + protótipo offline testado | Proposta de repositório GitHub, ainda não publicado.

## Decisões imutáveis para o MVP

| Decisão | Escolha |
|---|---|
| Tipo de Instagram | **Pessoal**; não converter para Business |
| Integração com Instagram | **instagrapi**, biblioteca open source, via API privada e não oficial |
| Código principal | Aplicação Python própria que utiliza instagrapi como dependência |
| Fonte de vídeos | Google Drive `InstagramStories/Entrada` |
| Sincronização | `rclone` somente Drive -> cache Windows |
| Rotação | Aleatória por rodada, sem repetição antes de esgotar a rodada |
| Arquivos novos | Entram na próxima rodada |
| Frequência | Uma publicação/dia, horário configurável, fuso America/Sao_Paulo |
| Máquina | Windows, Agendador de Tarefas |
| Persistência | SQLite |
| Interface | CLI inicialmente |
| Serviços pagos | Nenhum obrigatório; possíveis custos de armazenamento/conexão próprios |

**Não usar em nenhuma etapa** Graph API, tokens de Meta Developers, conta Business, Página do Facebook, Facebook Login, ig-publish como motor oficial, rupload oficial nem App Review. O `instagrapi` ainda faz requisições aos servidores do Instagram/Meta, mas sem o programa de API oficial.

## Dependências e repositórios

- `instagrapi`: https://github.com/subzeroid/instagrapi — usar `Client`, `load_settings`, `login`, `dump_settings` e `video_upload_to_story`.
- Exemplo de Story: https://github.com/subzeroid/instagrapi/blob/master/examples/upload_story.py
- Documentação de Stories: https://subzeroid.github.io/instagrapi/3.2.0/usage-guide/story/
- `rclone`: https://github.com/rclone/rclone — sincronização de diretório Google Drive.
- Documentação do Drive: https://rclone.org/drive/ — OAuth próprio do Google recomendado; acesso de leitura.
- FFmpeg: https://ffmpeg.org/ — extrair miniaturas e, numa próxima fase, normalizar mídia.

Requisito Python >= 3.11. A biblioteca `instagrapi==3.2.18` estava publicada em 18/11/2026, mas deve ser revalidada antes da instalação definitiva.

## Arquitetura

```text
Google Drive: InstagramStories/Entrada
       |
       v
rclone.exe (autenticação no Google, somente leitura)
       |
       v
data/cache/ (MP4 temporários; nunca arquivos pessoais)
       |
       v
inventory / SHA-256 --> videos (SQLite)
       |
       v
rotation / SystemRandom.shuffle (permutação congelada no SQLite)
       |
       v
scheduler / Agendador do Windows (1 por dia)
       |
       v
publisher / instagrapi (conta pessoal)
       |
       v
state.sqlite3 / session.json / work/ / conferência de status
```

Separar `DriveSync`, `Inventory`, `RotationEngine`, `InstagramPrivatePublisher`, `ScheduleService`, `PublicationJournal` e `Reconciliation`. O protótipo inicial coloca a maior parte desses componentes em `stories.py`; modularizar depois dos primeiros testes é recomendado.

## Requisitos funcionais

- **RF01:** sincronizar todos os MP4 elegíveis do Drive sem modificar os arquivos de origem.
- **RF02:** deduplicar por SHA-256, ignorando diferenças somente de nome.
- **RF03:** criar novo ciclo quando não houver ciclo aberto; embaralhar a lista elegível com `SystemRandom().shuffle` uma única vez por ciclo e salvar a ordem no SQLite.
- **RF04:** cada mídia elegível aparece no máximo uma vez por ciclo; novos vídeos entram somente na rodada seguinte.
- **RF05:** se um vídeo for removido antes do envio, marcá-lo indisponível; não refazer rodada por isso.
- **RF06:** publicar no máximo 1 Story confirmado por data local e 1 tentativa automática diária; se PC desligado, não acumular filas de dias anteriores.
- **RF07:** autenticar com username/senha em armazenamento local seguro; salvar e reutilizar sessão; exigir intervenção humana se o Instagram pedir desafio/2FA.
- **RF08:** publicar mídia por `video_upload_to_story`. Salvar ID retornado; não presumir sucesso só porque o upload foi iniciado.
- **RF09:** quando a falha ocorrer após iniciar a operação, marcar `unknown` e interromper até reconciliação manual, sem tentativa automática de novo upload.
- **RF10:** logs/eventos devem excluir senhas, sessões e tokens; cache de trabalho não deve ser incluído no controle de versão.

## Modelo de banco

```sql
CREATE TABLE videos (
  id INTEGER PRIMARY KEY,
  sha256 TEXT UNIQUE NOT NULL,
  filename TEXT NOT NULL,
  active INTEGER NOT NULL,
  first_seen_at TEXT NOT NULL
);
CREATE TABLE cycles (
  id INTEGER PRIMARY KEY,
  started_at TEXT NOT NULL,
  completed_at TEXT NULL
);
CREATE TABLE cycle_items (
  cycle_id INTEGER REFERENCES cycles(id),
  video_id INTEGER REFERENCES videos(id),
  position INTEGER NOT NULL,
  status TEXT NOT NULL CHECK(status IN ('pending','claimed','posted','skipped')),
  posted_at TEXT,
  PRIMARY KEY(cycle_id, video_id)
);
CREATE TABLE attempts (
  id INTEGER PRIMARY KEY,
  local_day TEXT NOT NULL,
  cycle_id INTEGER NOT NULL,
  video_id INTEGER NOT NULL,
  status TEXT NOT NULL CHECK(status IN ('claimed','posted','failed','unknown')),
  started_at TEXT NOT NULL,
  finished_at TEXT,
  story_pk TEXT,
  error TEXT
);
```

No protótipo as tabelas são criadas automaticamente. Em evolução, separar migrações, gerar relatórios e logs estruturados. Manter backup consistente do arquivo SQLite e `session.json` de forma privada.

## Máquina de estados

```text
PENDING -> CLAIMED -> POSTED
                   -> FAILED -> PENDING (futura tentativa autorizada)
                   -> UNKNOWN [bloqueio até verificação manual]
                               -> POSTED (confirmado no Instagram)
                               -> FAILED (confirmado NÃO publicado)
```

Um erro ou timeout pode ocorrer depois que o Instagram efetivamente publicou. Sem idempotência oficial, não é tecnicamente possível garantir "exactly once" em todos os cenários. O comportamento seguro do MVP é **bloquear e pedir verificação**; não afirmar certeza falsa.

## Estrutura de repositório de destino após modularização

```text
instagram-stories-pessoal/
  README.md
  pyproject.toml
  .env.example
  .gitignore
  src/storycycle/
    cli.py
    settings.py
    credentials.py
    drive_sync.py
    inventory.py
    rotation.py
    schedule.py
    publisher_instagrapi.py
    reconciliation.py
    database.py
    runner.py
  scripts/
    run_daily.ps1
    register_task.ps1
  tests/
    test_rotation.py
    test_schedule.py
    test_instagrapi_adapter_mock.py
    test_reconciliation.py
    test_drive_sync_mock.py
  docs/
    ESPECIFICACAO.md
    INSTALACAO_WINDOWS.md
    RISCOS_E_OPERACAO.md
  data/cache/              # ignorado no Git
  state/work/              # ignorado no Git
  state/session.json       # ignorado no Git
  state/stories.sqlite3    # ignorado no Git
```

No pacote experimental, a execução está centralizada em `stories.py`, pois a prioridade é validar a integração antes de investir em camadas e interface.

## Fases de implementação e gates

1. **Gate A — Ambiente Windows:** instalar Python, rclone, FFmpeg e dependências; rodar testes offline com `unittest`.
2. **Gate B — Drive:** configurar OAuth Google (não Meta), conexão read-only e sincronia; provar que exclusões afetam apenas cache.
3. **Gate C — Rotação:** testar com 30 vídeos e simular 60 datas; duas rodadas completas sem repetição interna; novos vídeos apenas no próximo ciclo.
4. **Gate D — Autenticação privada:** salvar senha no Gerenciador de Credenciais; fazer login numa conta de teste; verificar reaproveitamento da sessão sem erros.
5. **Gate E — Story real:** um teste manual com vídeo MP4 válido, checar que aparece no Instagram, ID retornado e histórico SQLite.
6. **Gate F — Falhas:** testar erro antes do upload, timeout depois do upload, logout, desafio de segurança e reinício durante a operação.
7. **Gate G — Agendamento:** configurar tarefa diária e confirmar uma publicação automática num dia de teste, notebook ligado.
8. **Gate H — Piloto:** sete dias supervisionados, registrar atrasos e interrupções, não permitir publicações duplicadas. Só então considerar uso contínuo.

## Riscos e tratamento

| Risco | Consequência | Resposta operacional |
|---|---|---|
| Conta restringida / challenge | Login ou publicação falha | Suspender automação, resolver na interface oficial do Instagram; não contornar controles |
| Atualização do Instagram | API privada deixa de funcionar | Pinar versão testada do instagrapi e reavaliar atualizações; sem garantia de correção |
| Sessão comprometida | Acesso não autorizado | Proteger Windows e `session.json`; não enviar credenciais a terceiros/GitHub |
| Falha após publicação | Upload pode ter concluído sem resposta | `unknown`, bloquear fila e conferir manualmente |
| Drive offline / token Google revogado | Cache não atualiza | Não publicar com inventário parcialmente sincronizado |
| Notebook desligado | Dia sem Story | Não acumular posts; retomar um por dia |
| MP4 inválido ou não compatível | Upload falha | No protótipo, falha controlada; implementar ffprobe + normalização na próxima fase |
| Google OAuth client compartilhado | Possível descontinuidade em 2026 | Criar client ID OAuth próprio do Google, com escopo de leitura |

## Critérios de aceite

- [x] Algoritmo da fila testado offline com seis casos, sem autenticação Instagram ou Drive.
- [ ] OAuth Google e sincronização real em Windows.
- [ ] Login real no Instagram pessoal e sessão estável, com teste humano.
- [ ] Um Story real publicado e confirmado, com registro correto do ID.
- [ ] Recuperação de falhas end-to-end e testes com mock do adaptador.
- [ ] Uma semana de execução agendada monitorada.

**Nota final:** o protótipo oferece uma base funcional testada apenas na lógica local, não um publicador Instagram já comprovado em ambiente real. Não expandir para dashboard/rede de contas antes de comprovar o Gate E.
