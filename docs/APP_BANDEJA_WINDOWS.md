# Stories na bandeja do Windows

**Status:** proposta de implementação e testes. Base inspecionada: `879f5ebbfa98790a4d1bb630d8e6e6a96e8f01f0`. Manter a conta pessoal e a pasta de origem atuais. Aprovar este PR não é aprovar um upload real, login, instalação no PC ou mudança na tarefa agendada.

## Tecnologia decidida

**Python + PySide6/Qt** para a interface e bandeja do Windows; manter **Python** no motor e na CLI, **SQLite** para a fila, histórico e tentativas, e **FFmpeg/ffprobe** para vídeo. O Agendador continua acionando o mesmo motor. PySide6 é dependência opcional da interface. Não reescrever em Rust, não adicionar daemon e não criar outra fila.

## Referência visual

Painel Próximo, exemplos de fila e histórico e um estado alternativo do menu da bandeja. Os exemplos são independentes; um envio incerto bloqueia a publicação real. A imagem é conceitual, com dados fictícios.

![Referência visual da versão 1](referencias/stories-windows-v1.svg)

## O que Rafael quer fazer

Abrir o ícone da bandeja do Windows, conferir qual vídeo é o próximo, ver o restante da fila, revisar o histórico e publicar o vídeo escolhido para aquela posição sem abrir PowerShell. Não trocar o reprodutor/ordem do Instagram pelo histórico local: a tela mostra operações deste projeto, não Stories publicados fora dele.

## O que já existe e o que precisa mudar

- [Motor atual](https://github.com/playertwo1/instagram-stories-pessoal/blob/879f5ebbfa98790a4d1bb630d8e6e6a96e8f01f0/stories.py#L59-L103): SQLite, inventário por SHA-256, rodada embaralhada persistida, reserva transacional e estados `claimed`, `posted`, `failed`, `unknown`. [Operação atual](https://github.com/playertwo1/instagram-stories-pessoal/blob/879f5ebbfa98790a4d1bb630d8e6e6a96e8f01f0/docs/OPERACAO_E_FALHAS.md): rclone somente do Google Drive para o cache, FFmpeg/ffprobe, CLI e agendamento do Windows. O último relatório do repositório não comprova autorização/login nem envio real atual.
- A consulta `status` mostra só as últimas cinco tentativas e chama `ensure_cycle`; atualizá-la de minuto em minuto pela UI pode iniciar uma rodada. Para o painel criar uma **consulta estruturada e sem escrita**; manter a CLI legada. Se não existir rodada, mostrar “Ordem da próxima rodada ainda não definida”, sem embaralhar ao abrir a janela.
- **Risco reproduzido com dois MP4 fictícios:** a prévia mostrou B; o arquivo B saiu do cache, o inventário foi atualizado e a função atual de reserva escolheu A. Isso acontece porque `post` volta a sincronizar antes de reservar a cabeça. O botão visual nunca deve enviar outro vídeo silenciosamente: vincular a aprovação à conta, rodada, posição, ID e hash vistos na prévia. [Seleção e reserva](https://github.com/playertwo1/instagram-stories-pessoal/blob/879f5ebbfa98790a4d1bb630d8e6e6a96e8f01f0/stories.py#L181-L226) · [Publicação atual](https://github.com/playertwo1/instagram-stories-pessoal/blob/879f5ebbfa98790a4d1bb630d8e6e6a96e8f01f0/stories.py#L286-L329).

## MVP da interface

**Bandeja:** um ícone, menu “Abrir painel”, “Atualizar fila” e “Sair”. Fechar a janela só minimiza; Sair encerra a interface e não desliga o agendamento existente. Se a bandeja não estiver disponível, manter a janela acessível. O menu não tem publicação por um clique. Estados curtos: Pronto, Sem vídeos, Sem conexão, Aguardando verificação e Em envio. Não expor título ou conta no balão por padrão.

| Tela | Conteúdo e ações |
| --- | --- |
| **Próximo** | Conta de destino, miniatura local, arquivo, duração, posição/rodada, elegibilidade e última atualização. “Ver vídeo” abre a cópia local em um player sem publicar. “Publicar agora” abre confirmação com o vídeo e a conta; cancelar não escreve tentativa. “Atualizar fila” é separado e não publica. |
| **Fila** | Próximos vídeos da rodada em ordem; restante, indisponíveis e novas mídias que só entram na próxima rodada. Sem reordenar, furar fila ou publicar em lote no MVP. Horário como previsão, não promessa; sem datas inventadas se agenda estiver desligada, PC inativo ou houver bloqueio. |
| **Histórico** | Lista paginada, mais recentes primeiro, filtro por data e situação: Publicado, Falhou antes do envio, Resultado incerto e Em andamento; expor origem Manual/Agendada quando registrada, “Legado” para antigas sem essa informação. Histórico é local e sobrevive a reiniciar. Mostrar horário local e não mostrar segredos/tracebacks. |
| **Estado do agendamento** | Mostrar tarefa existente, última execução, próxima hora e eventual divergência de fuso, sem registrar, habilitar ou alterar agenda automaticamente. “Iniciar app com o Windows” é separado do job e fica desligado por padrão. |

Em falha de rede, manter a fila em cache com sua data e indicação de desatualização. Mostrar “Possivelmente publicado; confira no Instagram” e permitir **Confirmar que apareceu** / **Confirmar que não apareceu** somente após verificação explícita, para o ID correto. Fechar alerta, janela ou app não resolve a tentativa.

## Prioridades da primeira versão

### Status e avisos da bandeja
- O ícone e o texto devem dizer se o Story de hoje foi **Publicado às HH:mm**, se há **Próximo previsto às HH:mm** ou se **Precisa de atenção**. “Publicado” exige confirmação registrada; o retorno do Agendador sozinho não basta. Ler a agenda real sem alterá-la, e marcar dados desatualizados quando não for possível consultar. Não mostrar uma previsão em caso de bloqueio.
- Notificar somente quando é preciso agir: sessão expirada confirmada, fila realmente vazia ou resultado de envio incerto. Um aviso por incidente, mesmo após reiniciar; um novo incidente pode avisar novamente. Silenciar rotina e sucesso. O clique abre a seção relevante, sem publicar ou resolver nada. Com a interface fechada, o painel mostra o estado pendente na próxima abertura; sem serviço de notificações novo no MVP.

### Checagem da mídia antes de enviar
- Mostrar miniatura local e duração; indicar dimensões, orientação e formato detectados. Usar o ffprobe e a validação do motor, fora da thread da interface e sobre arquivo local. Mostrar checagem pendente, aviso ou bloqueio com motivo. Se o vídeo for horizontal, avisar e exibir a prévia sem recorte; não editar automaticamente na V1. Arquivo ilegível/incompatível ou validação que falhou bloqueiam o envio.
- Revalidar identidade e mídia na cópia que realmente vai ao motor. Alteração após a prévia invalida a aprovação, mesmo com o mesmo nome. Nenhum upload, alteração do original ou alteração de ordem pela checagem.

### Recuperação de falhas
- Separar **Publicado**, **Não enviado** (falha comprovada antes do upload), **Não foi possível confirmar** e **Em andamento**. Mostrar vídeo, hora, origem e próximo passo; não exibir logs brutos. Sessão expirada pede revisão da sessão pelo fluxo oficial; mídia inválida pede correção; só oferecer nova tentativa manual se o motor confirmar que não houve envio e o alvo ainda for elegível, com nova confirmação.
- Em timeout, crash após o ponto em que o envio pode ter começado ou resposta inconclusiva, não avançar a fila nem repetir automaticamente. Orientar a conferir o Story/arquivo no Instagram e registrar a decisão explícita com data e ID da tentativa. A ausência de um Story vencido não prova que ele nunca foi publicado. Se não der para confirmar, manter como incerto. Nem reiniciar, nem mudar o dia, nem fechar o aviso remove o bloqueio.

**Fora da V1:** pausa temporária da publicação agendada e ajuste de enquadramento com render de uma cópia ficam para a V2.

## Arquitetura e ordem de implementação

1. **Contrato do motor e clonagem de testes:** criar funções/JSON versionado, por exemplo `dashboard --json`, com leitura sem efeitos colaterais, fila e histórico paginados, configuração não sensível e diagnóstico com códigos seguros. Não fazer parsing de prints. Usar SQLite existente; se uma migração aditiva se mostrar necessária, validar backup, reabertura e preservar rodadas/tentativas antigas. Não criar outra fila.
2. **MVP de bandeja offline:** Python do projeto, janela com abas Próximo, Fila e Histórico. Adotar [QSystemTrayIcon do PySide6](https://doc.qt.io/qtforpython-6/PySide6/QtWidgets/QSystemTrayIcon.html) para a bandeja, isolado como dependência opcional/testada no Windows; a CLI não passa a depender do Qt. Usar um subprocesso com argumentos, sem shell e sem bloquear a interface, para operações demoradas. Empacotamento/atalho do Windows só depois do smoke. Uma instância visual por perfil, estado não sensível, DPI 100/150/200% e navegação por teclado.
3. **Envio confirmado pelo mesmo motor:** o processo do app, a CLI e o Agendador compartilham o mesmo lock de escrita existente. Após eventual sync, validar sob lock o vídeo aprovado e o limite diário antes de reservar; se mudou, liberar, atualizar prévia e pedir confirmação nova, sem substituição. Verificar SHA-256 na cópia de trabalho antes do upload. A UI não autentica por conta própria nem abre uma sessão paralela. Separar sucesso confirmado, preparação falha e resultado incerto; não confiar no exit code atual como confirmação de publicação. Registrar tentativa e, quando houver, origem e identificador retornado; confirmar visualmente o Story em teste autorizado.
4. **Proteções do fluxo:** manter até um Story confirmado por dia local do projeto, sem repetições na rodada, sem recuperar dias em lote. Ordenar disputa entre manual/agenda pelo lock e reserva, sem dois uploads. Se autorização expirar, 2FA ou plataforma bloquear: parar o envio e orientar ação no app oficial, sem contornar nada. A conta é pessoal, e a rota já existente usa API não oficial; a [documentação pública da Meta](https://developers.facebook.com/documentation/instagram-platform/content-publishing) descreve publicação para contas profissionais. Não converter a conta ou tornar os vídeos públicos para uma API. Quando o envio não estiver disponível, permitir somente abrir/exportar a cópia local para publicação manual no app oficial, sem marcar como publicado automaticamente. Sem upload real em CI.

## Checklist de aceite

- [ ] Abrir, fechar para bandeja, voltar e sair; abrir duas janelas sem duplicar instância. O agendamento atual continua controlado pelo Windows.
- [ ] Consultar várias vezes (e offline) sem criar rodada, baixar arquivos nem publicar; restart mantém ordem, estado e histórico. Mesmo arquivo com outro nome não duplica item; arquivo novo entra só na próxima rodada.
- [ ] Prévia A, sincronização muda o primeiro para B: nenhuma tentativa/upload de B sem nova aprovação. Mesmo nome, bytes diferentes também invalida. Vídeo ausente, inválido ou credencial sem sessão não publica.
- [ ] Disparar agendamento e manual concorrentes usando adaptador falso; no máximo uma reserva publicável na data. Cancelar confirmação não reserva.
- [ ] Reiniciar perto da meia-noite de Brasília; respeitar data local e não publicar atrasados em lote.
- [ ] Simular crash antes/depois do upload, timeout sem resposta, erro de login e sucesso com ID. Resultado incerto bloqueia outro upload até resolução manual; nenhum retry automático.
- [ ] Confirmar que histórico lista mais de cinco itens sem vazar senha, token, cookie, conteúdo de sessão, ou logs brutos. Não diagnosticar presença/ausência de Story publicado fora do app.
- [ ] Validar status publicado/previsto/bloqueado; desconectar, reabrir e simular incidente repetido sem novos avisos. Confirmar que o clique leva ao item, sem envio.
- [ ] MP4 vertical, horizontal sem recorte, arquivo inválido, ffprobe ausente e troca do arquivo sob o mesmo nome: só mídia checada e confirmada pode chegar ao adaptador falso.
- [ ] Falha antes do envio permite ação explícita quando elegível; falha incerta sobrevive a reinício/mudança de data e não repete. Fechar aviso não registra resolução.
- [ ] Rodar `python -m unittest discover -s tests -v` e os novos testes de contrato/concorrência. Smoke local Windows com MP4 fictício, sem rclone remotamente configurado, sem postar. Qualquer primeiro Story real e a habilitação de agenda exigem aprovação separada.

**Validação da proposta:** os 10 testes originais passaram isolados, com Drive desativado. A troca de candidato após remoção do primeiro foi reproduzida com o código real de fila e SQLite temporário, sem upload. Interface, login, execução real e janela no Windows não testados.
