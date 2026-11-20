# Segurança, privacidade e controle humano

1. Este projeto usa uma **API privada não oficial do Instagram** por meio da biblioteca `instagrapi`. Pode violar regras da plataforma e causar checkpoint, limitação de acesso ou suspensão. Aceitar o risco **não** significa que a automação será estável. Recomendar testes em conta secundária.
2. Nenhuma credencial acompanha o ZIP. A senha é capturada com `getpass` no terminal do usuário e armazenada pelo `keyring` (Gerenciador de Credenciais do Windows). O `.env` contém somente username, pasta e horário.
3. O arquivo `state/session.json` contém material de autenticação. Nunca enviar a GitHub, chat, logs ou serviços externos; use permissões locais de usuário e dispositivo protegido. `rclone.conf` contém credenciais Google e também é sensível.
4. Não enviar dados de outros usuários para o ZIP. Não usar automação para contornar 2FA, captcha, rate limit, proteção de dispositivo ou impedimentos da plataforma. Se houver bloqueio, parar e pedir ação humana.
5. Desabilitar a tarefa antes de trocar computador, fazer backup, restaurar banco ou alterar conta Instagram. O histórico não sincroniza automaticamente entre duas máquinas: rodar o mesmo projeto em duas ao mesmo tempo pode duplicar.
6. A IA deve pedir aprovação **específica** para enviar o primeiro Story real, habilitar a publicação diária e modificar configurações de energia ou políticas permanentes de segurança do Windows.
7. O arquivo de sessão e eventuais logs são armazenados localmente. A IA deve remover logs de depuração com cookies/tokens se ocorrerem; não postar erros verbatim em tickets de terceiros.
8. Cada chamada de upload não possui garantias idempotentes; se a resposta for perdida, interromper. A meta operacional é evitar duplicações por padrão, **não** afirmar garantia matemática de exatamente uma publicação em todos os cenários.
9. `rclone sync` remove arquivos do **destino**. O código restringe o destino a `data/cache` dentro do projeto. Nunca mude essa proteção. Os vídeos do Google Drive não são apagados pelo script.
10. Para revogar tudo: remover agendamento, revogar Google Drive OAuth nas configurações da conta Google, encerrar sessões no Instagram e apagar os arquivos locais sensíveis com o usuário ciente. Backup local ainda pode conter histórico.
