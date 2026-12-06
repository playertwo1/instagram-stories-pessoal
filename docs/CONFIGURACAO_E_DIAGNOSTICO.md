# Configuração e Diagnóstico no painel

Duas abas novas no `StoriesPessoal.exe` (e no menu da bandeja: **Configuração…** e **Testar se está tudo ok**).

## Configuração
Edita o `.env` ao lado do executável sem abrir o Bloco de Notas: usuário (sem `@`), Drive ligado/desligado, pasta do Drive (`remoto:pasta`), horário diário (`HH:MM`) e fuso.
- Valida antes de gravar; se algo estiver inválido, o arquivo não é tocado.
- Grava de forma atômica e preserva comentários e chaves que o app não conhece.
- A **senha** vai direto ao Gerenciador de Credenciais do Windows e nunca ao `.env`; depois de guardada, só aparece "Guardada no cofre".
- O painel passa a usar os valores na hora. A tarefa agendada lê o `.env` na próxima execução; ao mudar o horário, o app já troca o horário da tarefa `InstagramStoriesPessoal` no Agendador (se não conseguir, diz como fazer).

## Diagnóstico
**Testar tudo** confere, só lendo: `.env`, usuário, horário, fuso, ffmpeg/ffprobe/rclone (instalados e executando), bibliotecas, pastas graváveis, senha no cofre, sessão salva, integridade do banco, vídeos no cache, tarefa agendada do Windows, leitura de um vídeo do cache e listagem da pasta do Drive (`rclone lsf`).
Cada item mostra **Ok / Aviso / Refazer / Pulado**, com o que fazer e, quando é configuração, o botão **Ir para Configuração**. O resumo no topo diz "Tudo certo" ou o que precisa ser refeito; a aba ganha ⚠ se há algo a refazer, e o app roda a checagem local ao abrir.

### Consertos com um clique
- **ffmpeg / ffprobe / rclone ausentes → Instalar**: baixa e instala pelo winget (`Gyan.FFmpeg`, `Rclone.Rclone`) e já reconhece a ferramenta, sem reiniciar o app. **Como fazer** mostra o passo a passo manual e abre a página de download.
- **Acesso ao Drive falhou → Conectar Drive**: cria (ou renova) o remoto do rclone com escopo `drive.readonly`, abrindo o navegador para você autorizar.
- **Sem sessão → Entrar**, **cache vazio → Atualizar fila**, itens de configuração → **Configurar**.

O app relê o PATH do Windows e as pastas do winget ao abrir e a cada teste: uma ferramenta instalada depois que a bandeja abriu não aparece mais como ausente.
Erros que derrubariam o painel ficam em `logs/painel_erros.log`.

**Testar login no Instagram…** é um botão separado, com confirmação, porque faz login real (não publica). Pede 2FA/verificação? O resultado diz o passo seguro (CLI ou app oficial); o app não tenta contornar nada.

Nada nesta tela publica, baixa vídeos, grava no Drive ou altera mídia. No `--demo` as abas funcionam com `.env` e cofre simulados e sem testes de rede.
