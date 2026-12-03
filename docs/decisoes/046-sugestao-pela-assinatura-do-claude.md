# Sugestão pela assinatura do Claude

- **Status:** aceita
- **Data:** 2026-12-03
- **Depende de:** [027](027-fonte-de-tarefas-plugavel.md), [031](031-ambiente-na-config-central.md),
  [038](038-sugestao-de-resolucao-por-ia.md)

O provedor `anthropic` da [038](038-sugestao-de-resolucao-por-ia.md) cobra por token na API,
com uma chave à parte. Quem já assina o Claude quer usar a assinatura. O token OAuth do plano
(`claude setup-token`) é do Claude Code: entregá-lo ao SDK da API, num app de terceiros, não é
uso suportado. Por isso o provedor `claude-code` não fala com a API: ele roda o próprio Claude
Code, que autentica com o login da máquina ou com `CLAUDE_CODE_OAUTH_TOKEN`.

## Isolado, mas sem `--bare`

Cada pedido roda `claude -p` sem ferramentas, sem MCP, sem configuração do usuário nem do
projeto, sem skills e sem gravar sessão, numa pasta temporária fora do repo, apagada ao fim.
Sem isso, o Claude Code carregaria `CLAUDE.md`, hooks e servidores MCP da máquina, e poderia ler
outros arquivos do repo e mandá-los ao modelo. O `--bare` isolaria com uma flag só, mas aceita
apenas chave da API e recusa OAuth, que é o motivo do provedor existir.

O pedido vai pela entrada padrão; a instrução, o esquema e a leitura da resposta são os do
`anthropic`, com o esquema validado pelo próprio Claude Code (`--json-schema`).

## O que sai da máquina a mais

Mesmo isolado, o Claude Code sempre envia o bloco de ambiente (a pasta de trabalho, que é a
temporária, o sistema operacional e o shell) e o e-mail da conta logada. Isso relaxa o "só o
necessário" da 038 para este provedor; o dono aceitou, porque a Anthropic já conhece a conta e a
pasta não identifica o repo. A tabela do README tem a linha.

## O que desviaria do plano não passa

O filho roda sem `ANTHROPIC_API_KEY` e `ANTHROPIC_AUTH_TOKEN`: com elas no ambiente, que o
`[ambiente]` exporta para o provedor `anthropic`, o Claude Code as preferiria e cobraria a API
em vez do plano, sem aviso. Pelo mesmo motivo, também sem `ANTHROPIC_BASE_URL` e
`CLAUDE_CODE_USE_BEDROCK`/`_VERTEX`/`_FOUNDRY`, que trocam o destino ou o backend e são comuns
no shell de máquina de trabalho de onde o daemon pode ter subido.

## Onde está o `claude`

No `PATH` e, se não estiver, em `~/.local/bin`, onde o instalador oficial o põe. O daemon do
login roda com `PATH` mínimo e não o acharia de outro jeito. Não há chave de config para o
caminho até alguém precisar. O diagnóstico só confere que o `claude` foi achado: rodá-lo para
testar o login gastaria o plano.
