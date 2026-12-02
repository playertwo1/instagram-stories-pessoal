# Roadmap · app de bandeja do Windows

| Etapa | Entrega | Verificação antes de avançar |
| --- | --- | --- |
| M0 | Inspeção do motor, esquema, bloqueios, CLI/agendamento e testes atuais; isolar fixtures. | Mapear quais operações são somente leitura e fixar SHA. |
| M1 (V1) | Painel PySide6 opcional, bandeja, três abas e dados fictícios; nada publica. | Navegar, fechar/voltar e testar ausência de bandeja, teclado e DPI. |
| M2 (V1) | Contrato de leitura real, prévia/verificação local, histórico e avisos. | Nenhuma consulta escreve no SQLite; offline preserva leitura; log e alerta sem segredos. |
| M3 (V1) | Confirmação vinculada a mídia/rodada/conta, publicador compartilhado e recuperação. | Testes simulados de mídia substituída, timeout e concorrência, incluindo meia-noite. |
| M4 (V1) | Smoke autorizado no Windows com mídia fictícia e tarefa inerte. | Sem login real, upload ou alterações nas tarefas existentes, salvo autorização separada. |
| M5 (V2) | Pausa durável até data e reativação sem reposição; enquadramento com cópia local. | Disparo atrasado da época de pausa não repõe; originais intactos; revisão da cópia após render. |

Primeiro recorte: M0 + M1. Não colocar V2 no mesmo PR de implementação de V1. Depois de aprovar o piloto simulado, avaliar empacotamento do aplicativo e eventual piloto real, separadamente.
