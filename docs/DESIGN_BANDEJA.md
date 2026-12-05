# Design · Stories Pessoal para Windows

## Direção visual
Linguagem inspirada nas diretrizes de interface da Apple, sem copiar interface ou marca. Superfícies neutras e agrupadas (cartões de cantos arredondados, linhas finas entre itens), campos preenchidos sem contorno pesado, abas em pílula e **azul de sistema como único destaque**; cor só onde há significado (verde = ok, laranja = atenção). O tema segue o modo claro/escuro do Windows (`STORIES_THEME=light|dark` força um deles). Tokens em `stories_app/ui/theme.py`: claro `#F2F2F7` / cartão `#FFFFFF` / destaque `#007AFF`; escuro `#0E0E10` / cartão `#1C1C1E` / destaque `#0A84FF`. Tipografia do sistema (SF Pro quando existir, senão Segoe UI Variable), foco visível, teclado, Narrador e texto junto à cor (cada estado tem palavra, não só ponto colorido). Janela adaptável a DPI 100/150/200%. Use rolagem ou empilhamento quando estreita.

## Fluxos V1
- **Bandeja:** abrir painel, atualizar fila e sair. Fechar janela pode minimizar; sair do painel não muda a agenda. Não mostrar conta/arquivo na notificação por padrão.
- **Próximo:** prévia vertical local e botão **Ver vídeo** separado de **Publicar agora**. Mostrar nome da conta, arquivo, posição, data da leitura e checagem. O diálogo final confirma especificamente esses dados. Ao mudar mídia ou destino, invalida a autorização.
- **Fila:** respeitar ordem da rodada e indicar indisponíveis; não reordenar, escolher outro ou prometer horário incerto.
- **Histórico:** diferenciar publicado, falha antes do envio, pendente e incerto. Em resultado incerto, explicar o motivo e pedir verificação manual no app oficial. Não oferecer retry como primeira ação. Uma notificação só quando há ação necessária; fechar aviso não resolve.
- **V2:** adicionar pausa e prévia 9:16. Mostrar área do recorte; **Gerar cópia local** nunca envia. Após gerar, conferir a cópia e confirmar separadamente a publicação.

Compare [mockups](docs/referencias/README.md); conceito, não código ou teste visual real.
