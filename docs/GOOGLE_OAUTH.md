# Configuração Google Drive — rclone e OAuth próprio (2026)

**Importante:** NÃO se trata da API oficial do Instagram. Trata-se apenas de autenticação **Google Drive**, necessária para ler seus vídeos na pasta privada. O `rclone` informa que seu client ID compartilhado está sendo desativado ao longo de 2026: criar um OAuth Client ID próprio é a opção recomendada/necessária para uso sustentável.

Referências: https://rclone.org/drive/ e https://rclone.org/drive/#making-your-own-client-id

## Passos no Google Cloud (IA prepara; usuário autentica e aprova)

1. Abra https://console.cloud.google.com/ e escolha/crie um projeto, por exemplo `stories-pessoal-drive`. Não use nome nem token que exponham dados pessoais sem necessidade.
2. Em **APIs e serviços / Biblioteca**, habilite **Google Drive API**.
3. Configure **Tela de consentimento OAuth / Google Auth Platform** conforme o console atual: público externo para conta Gmail comum, ou interno se conta Workspace e elegível. Configure dados mínimos solicitados, adicione o usuário como **test user** se o app estiver em modo Testing. A interface pode mudar. Não invente que a tela é igual para todo usuário.
4. Em **Clientes OAuth / Credenciais**, crie um **ID do cliente OAuth** do tipo **Aplicativo para computador (Desktop App)**. Guarde *client ID* e *client secret* fora do chat e fora do repositório.
5. No Windows, abra PowerShell e execute `rclone config` (ou `scripts/configurar_drive.ps1`). Crie novo remote com nome `gdrive`, tipo `drive`, insira os valores de OAuth nas perguntas locais. No escopo, selecione **`drive.readonly`** (somente leitura de metadados e conteúdo).
6. Para conta pessoal, deixe `service_account_file` vazio, normalmente. Na autorização automática, escolha abrir navegador e autorize o aplicativo conhecido pelo usuário. Talvez seja preciso adicionar o usuário de teste e repetir o consentimento.
7. Quando terminar, teste, sem revelar tokens:

```powershell
rclone lsf 'gdrive:InstagramStories/Entrada' --files-only --max-depth 1
```

8. Se a pasta ainda não existir, crie no Drive `InstagramStories` e dentro `Entrada` pelo navegador com a conta autenticada.

## Limites de segurança

- `rclone.conf` contém tokens e pode conter `client_secret`: jamais versionar, imprimir conteúdo, enviar ao chatbot, ZIP de entrega pública ou tickets.
- `rclone sync 'gdrive:InstagramStories/Entrada' 'DATA_CACHE_LOCAL'` exclui arquivos extras **no destino local**. Nosso projeto sempre fixa o destino `data/cache`; não trocar por Documents, Downloads ou Drive!
- Não usar `rclone bisync` ou `copyto` para a pasta remota; não escrever de volta no Drive.
- Se aplicativo OAuth estiver em modo de testes, o Google pode impor expiração/reautorização de tokens dependendo dos escopos, políticas e estado da aplicação. A IA deve detectar e reportar, não prometer autenticação perpétua.
