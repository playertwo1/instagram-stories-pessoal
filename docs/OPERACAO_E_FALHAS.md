# Operação diária, limpeza, formatos e incidentes

## Dia a dia

- Adicione MP4 no Google Drive `InstagramStories/Entrada` pelo computador ou celular. Não é necessário copiar manualmente para Windows.
- O Agendador executa `scripts/run_daily_hidden.pyw` com `pythonw.exe` (sem janela), que roda `scripts/run_daily.ps1` escondido e devolve o código de saída dele (com a bandeja aberta, em até 1 minuto aparece o aviso "Story publicado" ou "Envio automático falhou"); este chama `stories.py post --scheduled` e registra logs mensais em `logs/`.
- Antes de escolher o próximo vídeo, o motor sincroniza o Drive, calcula SHA-256, atualiza inventário e escolhe a posição congelada na rodada. Um vídeo novo só entra **na próxima** rodada.
- Um vídeo publicado com sucesso só volta a ser elegível depois que **todos** os demais itens da rodada forem concluídos. Cada ciclo recebe novo embaralhamento, inclusive podendo repetir por acaso a ordem anterior.
- Se a máquina estava desligada, não publica dias atrasados em lote. O Windows pode disparar uma tarefa atrasada quando voltar a funcionar, com no máximo uma tentativa automática por data local.
- O script controla apenas Stories feitos **por ele**, não Stories enviados manualmente no aplicativo.

## Comandos operacionais

```powershell
.\.venv\Scripts\python.exe stories.py doctor          # ambiente; nao acessa Instagram
.\.venv\Scripts\python.exe stories.py sync            # Drive -> cache; pode apagar SOMENTE cache local
.\.venv\Scripts\python.exe stories.py media-check     # inspeção; sem publicar
.\.venv\Scripts\python.exe stories.py status          # fila e ultimas tentativas
.\.venv\Scripts\python.exe stories.py preview         # proximo na fila; sem publicar
.\.venv\Scripts\python.exe stories.py login           # requer credenciais locais
.\.venv\Scripts\python.exe stories.py post            # PUBLICA de verdade; nao usar sem aprovacao
.\.venv\Scripts\python.exe stories.py post --scheduled # PUBLICA se horario permitido
.\.venv\Scripts\python.exe stories.py resolve --posted
.\.venv\Scripts\python.exe stories.py resolve --not-posted
.\scripts\backup_sqlite.ps1
.\scripts\remover_agendamento.ps1 -Confirmar
```

## Preparação de vídeos e FFmpeg

O MVP verifica com ffprobe: MP4 com vídeo H.264, proporção próxima de 9:16, duração operacional 1–60 segundos, <=100 MiB. Isso é **perfil conservador para o projeto**, não afirmação de limite universal do Instagram. Recomenda-se **1080x1920**, 30 fps, áudio AAC se houver áudio. Outros codecs podem falhar. O script **não altera arquivos originais nem corta vídeos automaticamente**.

Se um vídeo não estiver conforme, a IA pode criar versão normalizada **em pasta temporária separada** e mostrar resultado ao usuário antes de substituir uma cópia no Drive. Exemplo ilustrativo, para vídeo com até 60s e orientação correta:

```powershell
ffmpeg -i 'entrada.mp4' -vf 'scale=1080:1920:force_original_aspect_ratio=decrease,pad=1080:1920:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30' -c:v libx264 -preset medium -crf 23 -pix_fmt yuv420p -c:a aac -b:a 128k -movflags +faststart 'saida_normalizada.mp4'
```

Para vídeo com mais de 60 segundos, a IA deve pedir uma escolha entre segmentar o vídeo em vários Stories (requer evolução funcional) ou selecionar/editar o trecho. **Nunca truncar conteúdo silenciosamente.** Não alterar conteúdo autoral sem permissão.

## Tabela de incidentes

| Sintoma | Diagnóstico provável | Ação segura |
|---|---|---|
| `rclone` não encontrado | binário fora do PATH | abrir novo terminal; instalar `Rclone.Rclone` |
| erro Google OAuth | client ID próprio ausente, app em teste ou consentimento | rever `docs/GOOGLE_OAUTH.md`; titular autoriza novamente |
| `instagrapi` challenge / 2FA | Instagram exigiu verificação | pausar agendamento, titular entra no app; não contornar |
| timeout após upload | Story pode ou não ter sido publicado | status `unknown`; conferir no Instagram; usar `resolve` baseado em evidência |
| `claimed` após travamento | tarefa caiu antes de confirmar | mesmo tratamento de `unknown`; verificar antes de resolver |
| vídeo inválido | ffprobe/codec/duração | normalizar cópia após aprovação ou tirar da pasta de entrada |
| pasta vazia | vídeos não enviados ou remote incorreto | rclone lsf e `stories.py sync`; nada é publicado |
| notebook dormiu | task não executa em suspensão | ajustar energia Windows com autorização do usuário |
| sessão expirou | login negado | titular refaz login no Windows/Instagram; não entrar em loop |
| repetir Story manual | operação fora do projeto | histórico só é autoritativo para Stories do projeto |

## Recuperar a fila

1. Verificar o app Instagram **com a conta correta** e o horário/arquivo do incidente.
2. Se Story está publicado: `stories.py resolve --posted` (marca como publicado).
3. Se certeza de que não foi publicado: `stories.py resolve --not-posted` (recoloca na fila). Se dúvida, **não forçar**: o modelo não garante exactly-once num erro de rede.
4. Revalidar `stories.py status` antes de reativar tarefa.

## Suspender e voltar

- Remover tarefa: `.\scripts\remover_agendamento.ps1 -Confirmar` (não remove dados).
- Backup: `.\scripts\backup_sqlite.ps1` (salva snapshot do SQLite; não inclui sessão/senha).
- Nunca apagar `state/stories.sqlite3` para "reiniciar" sem autorização: isso descarta histórico e pode provocar repetições.
