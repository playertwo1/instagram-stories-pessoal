# Design · Stories Pessoal para Windows

## Direção visual
Painel compacto e escuro; cabeçalho discreto, agrupamentos claros e contraste alto. **Próximo**, **Fila**, **Histórico** no topo. Rosa suave para a única ação primária, âmbar para atenção, verde para mídia verificada. Referências: fundo #11121B, superfícies #171823/#202031, texto #F4F3F9, texto secundário #A7A6B8, primária #FFD0E3, atenção #FBD69A. Usar tipografia do sistema, foco visível, teclado, Narrador e texto junto à cor. Sem copiar interface ou marca do Instagram. Janela adaptável a DPI 100/150/200%. Use rolagem ou empilhamento quando estreita.

## Fluxos V1
- **Bandeja:** abrir painel, atualizar fila e sair. Fechar janela pode minimizar; sair do painel não muda a agenda. Não mostrar conta/arquivo na notificação por padrão.
- **Próximo:** prévia vertical local e botão **Ver vídeo** separado de **Publicar agora**. Mostrar nome da conta, arquivo, posição, data da leitura e checagem. O diálogo final confirma especificamente esses dados. Ao mudar mídia ou destino, invalida a autorização.
- **Fila:** respeitar ordem da rodada e indicar indisponíveis; não reordenar, escolher outro ou prometer horário incerto.
- **Histórico:** diferenciar publicado, falha antes do envio, pendente e incerto. Em resultado incerto, explicar o motivo e pedir verificação manual no app oficial. Não oferecer retry como primeira ação. Uma notificação só quando há ação necessária; fechar aviso não resolve.
- **V2:** adicionar pausa e prévia 9:16. Mostrar área do recorte; **Gerar cópia local** nunca envia. Após gerar, conferir a cópia e confirmar separadamente a publicação.

Compare [mockups](docs/referencias/README.md); conceito, não código ou teste visual real.
