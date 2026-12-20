# Spec: remover o ZIP antigo do kit e o MANIFESTO_SHA256.txt defasado

- Repositório: `playertwo1/instagram-stories-pessoal`
- Base conferida: `main` em `3200a0db4fd3df1ce7a7457d15faf6339fa5ed9f` (20/12/2026, horário de Brasília)
- Origem: auditoria somente leitura de 19/12/2026 (item "cortar")
- Aprovação do Rafael para abrir esta spec: 20/12/2026, "Sim, abrir PR com spec no instagram-stories-pessoal para remover Instagram-Stories-Windows-Kit.zip e MANIFESTO_SHA256.txt defasado"
- Tipo: limpeza de documentação. Sem mudança de código, motor, interface, Agendador ou release.
- Status: proposta. A implementação fica para quem pegar esta spec; este PR só adiciona este arquivo.
- Testes da suíte do repositório: **NOT_RUN**

## 1. Problema

O repositório guarda dois artefatos de preparação da implementação do app de bandeja que já não servem para nada:

1. `docs/kit-stories-windows/Instagram-Stories-Windows-Kit.zip` (491.204 bytes) reúne specs, mockups e material de apoio das propostas V1 (#1) e V2 (#2). Foi adicionado pelo commit `94a1fce` (01/12/2026, "docs: adiciona kit de implementação da bandeja Windows", mesclado no PR #3). O app de bandeja já foi entregue e a versão atual é a 2.1.0 (PR #33).
2. `MANIFESTO_SHA256.txt`, na raiz (2.851 bytes), lista os hashes SHA-256 de 32 arquivos com o cabeçalho "SHA256 dos arquivos originais deste ZIP". Ele veio do commit `879f5eb` (20/11/2026) e nunca foi atualizado. Hoje 10 dos 32 hashes não batem com os arquivos da `main`.

Um manifesto com hashes errados passa a impressão de integridade sem conferir nada, e o ZIP duplica documentação que já está em `docs/` numa versão mais antiga.

## 2. Evidências conferidas na `main` 3200a0db

### 2.1 Conteúdo da pasta `docs/kit-stories-windows/`

A pasta tem só dois arquivos:

| Arquivo | Tamanho | Observação |
|---|---|---|
| `docs/kit-stories-windows/Instagram-Stories-Windows-Kit.zip` | 491.204 bytes | 16 arquivos, todos datados de 01/12/2026 |
| `docs/kit-stories-windows/README.md` | 790 bytes | Só descreve o ZIP e tem o link "Baixar Instagram-Stories-Windows-Kit.zip" |

Os 16 arquivos dentro do ZIP, comparados com a árvore atual da `main`:

| Arquivo no ZIP | Situação no repositório |
|---|---|
| `docs/APP_BANDEJA_WINDOWS.md` | Igual a `docs/APP_BANDEJA_WINDOWS.md` |
| `docs/APP_BANDEJA_WINDOWS_V2.md` | Igual a `docs/APP_BANDEJA_WINDOWS_V2.md` |
| `docs/CONTRATO.md` | Igual a `docs/CONTRATO.md` |
| `docs/TESTES.md` | Igual a `docs/TESTES.md` |
| `docs/referencias/stories-resultado-incerto.svg` | Igual a `docs/referencias/stories-resultado-incerto.svg` |
| `docs/referencias/stories-windows-v1.svg` | Igual a `docs/referencias/stories-windows-v1.svg` |
| `docs/referencias/stories-windows-v2.svg` | Igual a `docs/referencias/stories-windows-v2.svg` |
| `ROADMAP.md` | Igual a `docs/ROADMAP_BANDEJA.md` |
| `fixtures/cenarios.json` | Igual a `tests/fixtures/cenarios.json` |
| `README.md` | Diferente do `README.md` da raiz (README do kit) |
| `DESIGN.md` | Diferente de `docs/DESIGN_BANDEJA.md`: é a versão antiga do design (painel escuro, destaque rosa), substituída pela direção visual atual |
| `AGENTS.md` | Não existe no repositório (regras de trabalho do kit) |
| `docs/INICIO.md` | Não existe no repositório (roteiro da primeira entrega M0/M1) |
| `docs/referencias/README.md` | Não existe no repositório (índice das referências visuais) |
| `docs/referencias/stories-windows-v1.png` | Não existe no repositório (versão PNG do SVG que continua em `docs/referencias/`) |
| `docs/referencias/stories-windows-v2.png` | Não existe no repositório (versão PNG do SVG que continua em `docs/referencias/`) |

Ou seja, 9 arquivos do ZIP já estão no repositório com o mesmo conteúdo, 1 é versão antiga substituída, e 6 só existem dentro do ZIP: material de instrução do kit e os dois PNGs dos mockups. Esse conteúdo não se perde de fato, porque continua no histórico do git (ver seção 5).

### 2.2 `MANIFESTO_SHA256.txt`

`sha256sum -c MANIFESTO_SHA256.txt` na `main` 3200a0db: 22 arquivos conferem e 10 falham. Nenhum dos 32 arquivos listados está ausente.

Arquivos com hash defasado (10):

- `.gitignore`
- `README.md`
- `docs/OPERACAO_E_FALHAS.md`
- `scripts/configurar_drive.ps1`
- `scripts/register_task.ps1`
- `scripts/run_daily.ps1`
- `scripts/verificar.ps1`
- `stories.py`
- `tests/test_cycle.py`
- `tests/test_preflight.py`

### 2.3 Referências

`rg -n --hidden -i 'MANIFESTO_SHA256|kit-stories-windows|Instagram-Stories-Windows-Kit'` no checkout da `main`, fora de `.git`, encontra uma única ocorrência: o link na linha 3 de `docs/kit-stories-windows/README.md`. Nenhum script, teste, workflow (`.github/workflows/ci.yml`), `pyproject.toml` ou outro documento cita o manifesto ou o ZIP.

PRs abertos hoje (#35, #36, #39, #40 e #41) mexem só em `stories_app/` e `tests/`, então não há conflito esperado com esta remoção.

## 3. Mudança proposta

### 3.1 Arquivos a remover (exatamente estes três)

1. `docs/kit-stories-windows/Instagram-Stories-Windows-Kit.zip`
2. `docs/kit-stories-windows/README.md`
3. `MANIFESTO_SHA256.txt`

Com isso a pasta `docs/kit-stories-windows/` fica vazia e deixa de existir no git. A recomendação é remover a pasta inteira, porque o `README.md` dela só serve para descrever e baixar o ZIP e ficaria com um link quebrado se o ZIP saísse sozinho.

Não recriar o manifesto com hashes novos. Nada no repositório usa esse arquivo, e um manifesto mantido à mão voltaria a ficar defasado.

### 3.2 Fora do escopo

- Qualquer alteração em código Python, scripts, testes, workflow de CI ou empacotamento.
- Os arquivos atuais em `docs/`, `docs/referencias/` e `tests/fixtures/cenarios.json`, que ficam como estão.
- `DEPENDENCIAS.json`, que é outro arquivo (manifesto de instalação) e não faz parte desta limpeza.
- Extrair para o repositório os arquivos que só existem dentro do ZIP. Se o Rafael quiser guardar `AGENTS.md`, `docs/INICIO.md`, `docs/referencias/README.md` ou os PNGs no repositório, isso é outra decisão e outro PR.

## 4. O que não fazer

- **Não reescrever o histórico do git.** Nada de `git filter-repo`, `git filter-branch`, BFG, rebase ou force push para tirar o ZIP ou o manifesto dos commits antigos. A remoção é um commit normal na frente da `main`, e os arquivos continuam recuperáveis nos commits `94a1fce` e `879f5eb`.
- Não mesclar sem revisão.
- Não apagar outros arquivos além dos três listados.

## 5. Recuperação, se precisar

- ZIP e README da pasta: `git show 94a1fce:docs/kit-stories-windows/Instagram-Stories-Windows-Kit.zip`
- Manifesto original: `git show 879f5eb:MANIFESTO_SHA256.txt`
- O conteúdo de um arquivo dentro do ZIP, por exemplo: `git show 94a1fce:docs/kit-stories-windows/Instagram-Stories-Windows-Kit.zip > /tmp/kit.zip && unzip -l /tmp/kit.zip`

## 6. Critérios de aceite

1. `docs/kit-stories-windows/Instagram-Stories-Windows-Kit.zip`, `docs/kit-stories-windows/README.md` e `MANIFESTO_SHA256.txt` não existem mais na árvore.
2. A pasta `docs/kit-stories-windows/` não existe mais.
3. Nenhum outro arquivo foi alterado, adicionado ou removido no commit de implementação.
4. Nenhum arquivo do repositório aponta para o ZIP, para a pasta ou para o manifesto (sem referências quebradas).
5. O histórico do git não foi reescrito: o commit de implementação tem a `main` como pai e os commits antigos continuam acessíveis.
6. A suíte de testes e a CI continuam com o mesmo resultado de antes (mudança só de documentação).

## 7. Verificação

Rodar na branch de implementação, depois da remoção:

```bash
# 1. Os três arquivos e a pasta sumiram
test ! -e docs/kit-stories-windows && echo "pasta removida"
git ls-files docs/kit-stories-windows MANIFESTO_SHA256.txt   # deve sair vazio

# 2. Só os três arquivos mudaram
git diff --stat origin/main...HEAD   # deve listar só os 3 arquivos, todos como deleted

# 3. Nenhuma referência quebrada
rg -n --hidden -i 'MANIFESTO_SHA256|kit-stories-windows|Instagram-Stories-Windows-Kit' --glob '!.git' .   # deve sair vazio
rg -n -i 'manifesto' --glob '!.git' .   # só deve sobrar DEPENDENCIAS.json ("Manifesto de instalacao"), que fica

# 4. Histórico preservado
git log --format='%h %s' -- docs/kit-stories-windows MANIFESTO_SHA256.txt   # continua mostrando 94a1fce e 879f5eb
git merge-base --is-ancestor origin/main HEAD && echo "sem reescrita"

# 5. Suíte do repositório (NOT_RUN nesta spec)
python -m pytest
```

Resultado da verificação nesta spec: as conferências de leitura foram feitas na `main` 3200a0db (listagem do ZIP, `sha256sum -c`, busca de referências e PRs abertos). A remoção não foi feita e a suíte de testes do repositório está **NOT_RUN**.
