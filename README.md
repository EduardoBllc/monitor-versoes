# monitor-versoes

Ferramenta CLI-first para montar e auditar branches de versão de release. Responde a uma
pergunta só: _"esta versão está com **todos** os commits que deveria?"_.

A dificuldade é que versões são montadas por cherry-pick, e cherry-pick troca o hash —
comparar hashes não responde nada. O `monitor-versoes` cruza três fontes:

| Fonte | Representa |
| --- | --- |
| **rastreador de tasks** (plugin da config, ou lista manual) | o que _deveria_ estar na versão |
| **estado** (SQLite) | o que a ferramenta _declarou_ ter colocado |
| **git** (trailer do `cherry-pick -x`) | o que está _de fato_ aplicado |

A versão só fica verde quando as três concordam. O porquê de cada decisão está em
[docs/decisoes/](docs/decisoes/README.md).

## Premissas

A ferramenta assume um fluxo de release específico — se o seu for diferente, ela não serve
sem adaptação:

- **Uma versão é uma branch;** ao ser liberada, recebe uma tag criada pelo processo de
  release (a ferramenta só lê). O padrão é a branch e a tag com o número puro (`1.2.0`) e a
  principal `main`; os três nomes se trocam pela config.
- **Esquema de versão:** o padrão é o `semver` (`X.Y.0` sai da principal, `X.Y.Z` da
  `X.Y.(Z-1)` se existir, senão da `X.Y.0`); outro esquema se escolhe pela config.
- **Atribuição:** o padrão é a `exata` (o alvo de `V` são as tarefas marcadas em `V`); a
  `composta` puxa também as abertas menores e as liberadas após o corte.
- **Commits citam a task** na mensagem pelo padrão de referência (por exemplo `ch<num>`).
- **Build está fora:** a ferramenta monta e verifica, não constrói.

## Pré-requisitos

| Ferramenta | Para quê | Instalação |
| --- | --- | --- |
| [uv](https://docs.astral.sh/uv/) | dependências e Python 3.14 (o `uv` baixa o Python se faltar) | Linux e macOS: o `install.sh` instala se faltar (à mão: `curl -LsSf https://astral.sh/uv/install.sh \| sh`); Windows: o `install.ps1` instala se faltar |
| git | os repositórios auditados | Debian/Ubuntu: `sudo apt install git`; macOS: `xcode-select --install`; Windows: `winget install --id Git.Git -e` ou [Git for Windows](https://git-scm.com/download/win) (o `install.ps1` confere e, sem o git, para e diz isso) |

## Instalação

No Linux e no macOS, em um terminal (não precisa clonar o repositório):

```bash
curl -fsSL https://raw.githubusercontent.com/EduardoBllc/monitor-versoes/main/install.sh | sh
```

O script confere o git (sem ele, para e diz como instalar), instala o `uv` se faltar e o motor
na última release, e abre o `monitor-versoes configurar` (veja "Configurar no terminal"). Já
instalado, ele roda o `atualizar-motor`, que preserva os plugins e o extra; numa instalação
sem esse comando (v0.2.0) ou de origem local, ele reinstala o motor e lista os plugins que
precisam ser reinstalados com `plugin instalar`. Sem terminal, ele pula o `configurar` e diz
para rodá-lo depois. Opções:

```bash
curl -fsSL https://raw.githubusercontent.com/EduardoBllc/monitor-versoes/main/install.sh | sh -s -- --sem-configurar
curl -fsSL https://raw.githubusercontent.com/EduardoBllc/monitor-versoes/main/install.sh | sh -s -- --desinstalar
```

No Windows, veja "Windows" (o `install.ps1`). À mão, pelo `uv`, com as versões do lock
([048](docs/decisoes/048-instalacao-com-as-versoes-do-lock.md)):

```bash
v=v0.12.0 # x-release-please-version
uv tool install -c https://raw.githubusercontent.com/EduardoBllc/monitor-versoes/$v/restricoes.txt git+https://github.com/EduardoBllc/monitor-versoes@$v
```

O primeiro uso cria o estado e as tabelas: não há banco a subir nem migração a rodar (veja
"Estado").

Com a sugestão de resolução por IA (provedor `anthropic`, veja "Sugestão de resolução por IA"):

```bash
v=v0.12.0 # x-release-please-version
uv tool install -c https://raw.githubusercontent.com/EduardoBllc/monitor-versoes/$v/restricoes.txt "monitor-versoes[anthropic] @ git+https://github.com/EduardoBllc/monitor-versoes@$v"
```

Plugins e atualizações passam pelo próprio motor. Um plugin vem por nome publicado ou por URL
git (`https://…` ou `git@…`, inclusive de repositório privado, com a sua credencial), com
`@<ref>` opcional no fim para uma tag ou um commit, e `#subdirectory=<pasta>` para um pacote
dentro do repo. Uma pasta local também vale: ela é instalada como está, sem tag, e toda
reinstalação a reconstrói dela, então a pasta tem de continuar no lugar (uma pasta editável é
recusada). O `[tool.uv.sources]` de um plugin não entra na instalação, então uma dependência
que ele só acha por `path` ou `workspace` precisa vir publicada ou por URL. Os plugins do próprio repo do motor, como o Jira, ficam na tag do motor: o
`plugin listar` os mostra como "repo do motor", sem aviso próprio, e só o `atualizar-motor`
os move:

```bash
monitor-versoes plugin instalar https://github.com/voce/meu-plugin.git
monitor-versoes plugin instalar ~/projetos/meu-plugin                 # pasta local
monitor-versoes plugin instalar "git+https://github.com/voce/repo#subdirectory=plugins/x"
monitor-versoes plugin listar                # por grupo: pacote, versão, origem e versão nova
monitor-versoes plugin atualizar [<pacote>]  # sem pacote, todos os de fora
monitor-versoes plugin remover <pacote>      # o pacote, como o `plugin listar` mostra
monitor-versoes atualizar-motor              # motor e plugins na versão mais nova, se houver
```

O plugin por git vai para a tag `v*` mais nova ou, num repo sem tags, para o último commit
da branch padrão. Cada comando preserva o extra e os outros plugins, parte do que o
`uv tool` registrou (inclusive uma instalação feita à mão com `--with`) e, ao reinstalar,
fixa cada origem git numa tag ou num commit: nada muda de versão sem pedido. Uma origem
ainda solta, de instalação antiga, é fixada na próxima reinstalação; "tudo em dia" não
reinstala. Um commit à frente da última tag conta pela versão do pacote e não volta para a
tag: atualizar nunca rebaixa. No fim, ele diz o que
mudou e reinicia o daemon que roda em segundo plano; parado, ele continua parado, e um
`daemon rodar` aberto no terminal se reinicia à mão. As mudanças de cada versão
estão no [CHANGELOG.md](CHANGELOG.md).

Com o daemon rodando como serviço, o aviso de versão nova na web tem um botão que agenda essa
mesma atualização. Do agendamento até o fim, uma trava global recusa as operações nos repos
(Verificar, Atualizar, Criar…) na web, na TUI e na CLI, e também os comandos que reinstalam
(`atualizar-motor`, `plugin instalar|atualizar|remover`, `configurar` ao instalar plugin); as
inscrições vencidas não falham, ficam para a vez seguinte. Uma reinstalação feita no terminal
segura a mesma trava enquanto roda. O porquê está na
[047](docs/decisoes/047-atualizacao-agendada-pela-web.md).

No máximo uma vez por dia, sem atrasar o comando, o motor confere se há versão nova do motor
e dos plugins por git. O aviso sai no stderr ao fim dos comandos, no `diagnostico`, na TUI e
na web, com o comando a rodar. Plugin por nome publicado não é conferido. Para desligar a
checagem e os avisos, no `config.toml` central:

```toml
[atualizacoes]
checar = false
```

O porquê: [040](docs/decisoes/040-instalacao-pelo-registro-do-uv.md) e, para a pasta local e
os plugins do repo do motor, [042](docs/decisoes/042-instalador-e-daemon-no-login.md).

### Configurar no terminal

```bash
monitor-versoes configurar
```

O assistente (precisa de terminal) pergunta, com setas, a fonte de tarefas e o host de PR, e
grava só `[tarefas] fonte` e `[prs] fonte` no `config.toml` central: as outras chaves e os
comentários ficam. Ao reconfigurar, cada pergunta vem com o valor atual marcado; "Lista
manual" e "Nenhuma" removem a chave. Escolher um plugin que não está instalado o instala (o
Jira, na tag do motor), e "Outro plugin" aceita caminho ou URL. As demais chaves de cada
plugin se editam na web ou no arquivo.

Ele também pergunta se o daemon deve iniciar no login (padrão Sim na primeira configuração e,
depois, o estado atual; Não quando "nunca iniciar no login" está salvo). Sim sobe o daemon,
liga o início no login e apaga o "nunca"; Não só desliga o início no login, sem parar o daemon.
As peças são do seu usuário, sem root, e rodam pelo executável do `uv`. O `diagnostico`
mostra a peça "Daemon". Ao fechar, o assistente roda o `diagnostico` e só oferece abrir o
navegador se o daemon responde. O porquê: [042](docs/decisoes/042-instalador-e-daemon-no-login.md)
e [045](docs/decisoes/045-daemon-processo-e-login-separados.md).

### Desinstalar

```bash
curl -fsSL https://raw.githubusercontent.com/EduardoBllc/monitor-versoes/main/install.sh | sh -s -- --desinstalar
```

No Windows, pelo PowerShell (veja "Windows"):

```powershell
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/EduardoBllc/monitor-versoes/main/install.ps1))) -Desinstalar
```

Ele remove o daemon e o início no login, o timer antigo das inscrições (no Windows, a tarefa manual), a
ferramenta e os plugins. Config, estado, inscrições e cache ficam, e os caminhos são
impressos; ele só os apaga se você responder sim (padrão não, e sem terminal ficam sempre).
Sem o motor, ou com ele quebrado, o script ainda remove os serviços e mantém os dados. À
mão: `uv tool uninstall monitor-versoes`.

Versões antigas instalavam o executável como `motor`; hoje ele é só `monitor-versoes`. Quem
agenda o `inscricao rodar` à mão (veja "Sem o daemon") deve conferir o caminho absoluto do
executável depois de atualizar.

Quem quer contribuir com o código clona o repositório; veja o [CONTRIBUTING.md](CONTRIBUTING.md).

### Windows

O motor roda nativo no Windows: CLI, TUI, daemon e inscrições. No Windows PowerShell 5.1 ou no
PowerShell 7, sem administrador (precisa do git; sem ele o script para e diz como instalar):

```powershell
irm https://raw.githubusercontent.com/EduardoBllc/monitor-versoes/main/install.ps1 | iex
```

O script instala o `uv` se faltar e o motor na última release, e abre o `monitor-versoes configurar`.
Já instalado, ele roda o `atualizar-motor`, como o `install.sh`. Sem terminal interativo, pula o
`configurar`. Opções:

```powershell
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/EduardoBllc/monitor-versoes/main/install.ps1))) -SemConfigurar
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/EduardoBllc/monitor-versoes/main/install.ps1))) -Desinstalar
```

Como arquivo: `powershell -ExecutionPolicy Bypass -File install.ps1` (a política padrão recusa o
`-File` puro). O arquivo é UTF-8 sem BOM, então no 5.1 o `-File` mostra os acentos trocados; pelo
`irm … | iex` eles saem certos. Alternativa manual: instale o git e o `uv` e rode o mesmo
`uv tool install` dos outros sistemas, trocando a primeira linha por `$v = 'vX.Y.Z'`.

Os caminhos mudam:

| O quê | Windows | Linux e macOS |
| --- | --- | --- |
| `config.toml` central | `%APPDATA%\monitor-versoes\config.toml` | `~/.config/monitor-versoes/config.toml` |
| estado, inscrições, versões previstas | `%LOCALAPPDATA%\monitor-versoes\` | `~/.local/share/monitor-versoes/` |

`XDG_CONFIG_HOME`, se definida, vale também no Windows. No TOML, escreva caminhos do Windows
entre aspas simples, `caminho = 'C:\repos\app'`: entre aspas duplas, `\` é escape.

O daemon em segundo plano é a tarefa `monitor-versoes-daemon` do Agendador de Tarefas, do seu
usuário, e o início no login é a tarefa `monitor-versoes-login`. Enquanto ativada, a do daemon se
repete a cada minuto (sem nova instância se já roda), então um daemon que cai volta em até 1
minuto; o `daemon parar` a desativa. Não tem limite de tempo nem condição de bateria. Roda sem
janela de console e grava o log em `serve.log`, na pasta de estado, truncado a cada subida. O
`plugin instalar|remover|atualizar`, o `atualizar-motor` e o `configurar` (ao instalar um plugin)
entregam a reinstalação a um ajudante fora do ambiente, que encerra o daemon, roda o `uv`, sobe o
daemon de novo se ele rodava e mostra o resultado no console; o comando sai antes. Depois de
instalar um plugin pelo `configurar`, rode-o de novo para gravar a fonte. O porquê:
[043](docs/decisoes/043-reinstalacao-no-windows-por-ajudante.md) e
[045](docs/decisoes/045-daemon-processo-e-login-separados.md).

Sem o daemon, o disparo automático das inscrições é uma tarefa agendada criada à mão. Ela
chama o `monitor-versoes-inscricoes.exe`, que roda o mesmo que `monitor-versoes inscricao rodar`
sem abrir janela de console. Com o daemon não crie a tarefa: se ela existir, o daemon a encerra
e apaga ao subir (e avisa), porque os dois disparariam em dobro. No Prompt de Comando (`cmd`),
ache o executável e crie a tarefa com o caminho que o `where` mostrar:

```bat
where monitor-versoes-inscricoes
schtasks /create /tn monitor-versoes-inscricoes /sc minute /mo 1 /it /tr "\"C:\Users\voce\.local\bin\monitor-versoes-inscricoes.exe\""
```

`/it` roda a tarefa só com você logado: fora da sessão não há onde mostrar a notificação. Para
remover: `schtasks /delete /tn monitor-versoes-inscricoes /f`.

Alternativa: rodar no WSL como no Linux; o systemd e a notificação desktop dependem
de como o WSL está configurado.

### Configurar o ambiente

Banco e as credenciais das fontes de tarefas e de PR ficam na tabela `[ambiente]` do
`config.toml` central (`~/.config/monitor-versoes/config.toml`, ou
`$XDG_CONFIG_HOME/monitor-versoes/config.toml`), no topo do arquivo. Cada chave é o nome de uma
variável de ambiente, e o motor a exporta no início de todo comando:

```toml
[ambiente]
# Arquivo do estado (opcional; padrão ~/.local/share/monitor-versoes/estado.db)
# DATABASE_SQLITE_PATH = "..."

# Credenciais do host de PR, se houver `[prs] fonte`. O plugin `bitbucket` lê estas
# (escopos do token no README do plugin, plugins/bitbucket/README.md):
# BITBUCKET_TOKEN = "..."
# BITBUCKET_EMAIL = "..."

# Chave do provedor de sugestão `anthropic` (só ele a lê; veja "Sugestão de resolução por IA"):
# ANTHROPIC_API_KEY = "..."

# Token do provedor de sugestão `claude-code`, de `claude setup-token` (opcional: sem ele vale
# o login do Claude Code):
# CLAUDE_CODE_OAUTH_TOKEN = "..."

# Worktrees de versão mantidas em disco entre operações (padrão 3). Mantendo as últimas
# usadas, o comando seguinte na mesma versão reusa o diretório. 0 = descarta a cada run.
WORKTREES_MANTIDAS = 3

# Credenciais da fonte de tarefas, com os nomes que o plugin dela documenta. Dispensáveis
# se você só usar `--task-source manual`.
```

Valor texto é exportado como está e inteiro vira o texto do número; outro tipo é erro.
Chave presente com valor vazio também conta como definida e vence as outras fontes: deixe
comentada a chave que você define no `.env` ou no shell. A
tabela só vale no topo: `[repos.<nome>.ambiente]` é erro.

Um `.env` no diretório atual, com os mesmos nomes (`WORKTREES_MANTIDAS=3`), continua
valendo como alternativa. Para cada variável vence a primeira fonte que a define:

| Ordem | Fonte |
| --- | --- |
| 1 | `[ambiente]` do config central |
| 2 | `.env` do diretório atual (`.env.development` com `--env development`) |
| 3 | variável já exportada no shell (ou no cron/timer, sem o daemon) |

O `[ambiente]` vence também o `.env.development`: com ele definido, `--env development` não
leva a outro banco.

### Estado

O estado mora num arquivo SQLite local, `~/.local/share/monitor-versoes/estado.db`, ou no
caminho de `DATABASE_SQLITE_PATH`. O primeiro uso cria o arquivo e as tabelas. Depois de
atualizar o motor, `monitor-versoes migrar` leva um estado já existente à revisão nova; o
`monitor-versoes diagnostico` avisa quando falta.

### Configurar por projeto

Um só arquivo TOML, `~/.config/monitor-versoes/config.toml` (ou
`$XDG_CONFIG_HOME/monitor-versoes/config.toml`), em duas camadas mescladas chave a chave: o
topo vale para todos os repos e cada `[repos.<nome>]` o sobrescreve. O `<nome>` é o que você
passa em `--repo`. Banco e credenciais ficam no `[ambiente]` (veja "Configurar o ambiente"). Exemplo:

```toml
[repos.meu-repo]
caminho = "~/Projetos/meu-repo"   # obrigatório: o clone; `~` é expandido
[repos.meu-repo.versao]
piso = "13.0.0"   # menor versão cujas tarefas são buscadas e que aparece na lista; só vale na seção, sem ele nada é cortado

[versao]
# esquema = "semver"     # esquema de versão (entry point instalado)
# atribuicao = "exata"   # política de atribuição: exata ou composta

[tarefas]
fonte = "minha-fonte"   # fonte de tarefas (entry point instalado); sem ela, só a lista manual
# sistema = 7           # demais chaves: do plugin da fonte, que as documenta

[prs]
# fonte = "bitbucket"   # host de PR (entry point instalado); sem ela, os commits saem só do grep

# Nomes: cada chave é opcional; sem ela vale o que o esquema declara, senão o padrão.
# [liberacao]
# tag = "v{versao}"         # tag que libera a versão; padrão: o critério do esquema ou `{versao}`
# [branches]
# versao = "release/{versao}"   # branch da versão; padrão `{versao}`
# principal = "main"            # branch principal; padrão `main`

[referencia]
# padrao = "ch{id}"   # como a tarefa aparece no commit; o tracker propõe um, a config sobrescreve
```

As chaves abaixo do topo também valem dentro de `[repos.<nome>]` (por exemplo
`[repos.meu-repo.tarefas]`), vencendo o topo. Os templates têm exatamente um `{versao}`. Esquema e política são lidos só quando um comando
os usa, e o `piso` é validado pelo esquema: config inválida não impede `atualizar --abort`.
O porquê: [026](docs/decisoes/026-esquema-e-atribuicao-plugaveis.md).

A fonte de tarefas é um plugin, como o esquema e a atribuição: o nome de um entry point do
grupo `monitor_versoes.tarefas` ou um `modulo:Classe`. O núcleo
não traz fonte própria: sem `fonte`, a primeira busca de tarefas falha pedindo a chave (ou
`--task-source manual --lista <arquivo>`). Fora `fonte`, as chaves de `[tarefas]` são do
plugin, que as recebe como estão e as cobra na primeira busca. O plugin só é carregado
quando um comando busca tarefas ou precisa da referência: fonte inválida não impede
`atualizar --abort`, e `reconstruir-estado` roda sem fonte se houver `[referencia] padrao`.
O porquê: [027](docs/decisoes/027-fonte-de-tarefas-plugavel.md).

Há plugins para o Jira Cloud ([`monitor-versoes-jira`](plugins/jira/README.md)), o GitHub Issues ([`monitor-versoes-github`](plugins/github/README.md)) e o GitLab Issues ([`monitor-versoes-gitlab`](plugins/gitlab/README.md)).

O host de PR também é plugin: `[prs] fonte` é um entry point do grupo `monitor_versoes.prs`
ou um `modulo:Classe`. Há plugins para o Bitbucket Cloud
([`monitor-versoes-bitbucket`](plugins/bitbucket/README.md)), o GitHub
([`monitor-versoes-github`](plugins/github/README.md), o mesmo pacote da fonte de tarefas)
e o GitLab ([`monitor-versoes-gitlab`](plugins/gitlab/README.md), idem),
instalados à parte como os de tarefas. Não há padrão: sem `fonte`, os commits
saem só do grep na branch principal. Fora `fonte`, as chaves de `[prs]` são do plugin. Como
na fonte de tarefas, o plugin e as credenciais só são cobrados na primeira busca de commits.
Trocar de host zera o que o estado guardou das PRs do repo e a próxima varredura percorre o
histórico inteiro. O porquê: [036](docs/decisoes/036-fonte-de-pr-plugavel.md).
Os repos na config: [029](docs/decisoes/029-repos-na-config-central.md).

#### Vindo de uma versão antiga

Para cada repo que já está no banco, crie `[repos.<nome>]` com o mesmo nome que ele tem lá e
mova para a seção as chaves do antigo `.monitor-versoes.toml` (o `piso` vai para
`[repos.<nome>.versao]`). Um `[versao] piso` no topo do `config.toml` também precisa ir para
as seções: no topo ele é erro de leitura e impede qualquer comando. Quem buscava commits por
PR com `BITBUCKET_TOKEN` instala o [plugin do Bitbucket](plugins/bitbucket/README.md) e adiciona
`[prs] fonte = "bitbucket"`: o token sozinho não liga mais
nada, e as flags `--bitbucket-token`/`--bitbucket-email` saíram (use o `[ambiente]`). Confira com
`monitor-versoes diagnostico`. Inscrições antigas são descartadas com um aviso: inscreva de novo com o
nome da seção.

O `padrao` é um template com exatamente um `{id}`; o resto é literal e a caixa é ignorada.
O alfabeto do id (que caracteres ele pode ter) vem do adapter do tracker e a config não o
muda: a fonte pode propor um (por exemplo, só dígitos); sem proposta, valem letras, dígitos, `_` e `-`, com o id
começando por letra ou dígito.

- `padrao = "{id}"` puro pede id com formato distintivo (como `PAY-123`): sem prefixo, a
  primeira palavra de qualquer mensagem vira id (`Merge branch` extrairia `Merge`).
- A lista manual não propõe padrão: sem `padrao` na config, os comandos que precisam dele
  falham pedindo a chave. Com `padrao = "ch{id}"` ela usa o alfabeto padrão, e
  `ch254473-fix` extrai `254473-fix` (com uma fonte que propõe só dígitos, `254473`).

## Verificar que funcionou

1. O CLI responde e diz a versão instalada:

   ```console
   $ monitor-versoes --version
   monitor-versoes X.Y.Z
   $ monitor-versoes --help
   usage: monitor-versoes [-h] [--version] [--env {development,production}]
                          comando ...
   ...
   ```

2. A instalação está íntegra — o diagnóstico checa variáveis, banco, migração, os repos
   configurados e credenciais, e sai com código 1 se alguma peça falhar:

   ```console
   $ monitor-versoes diagnostico
   OK  Variáveis: configuração do estado aceita
   OK  SQLite: conexão funciona
   OK  Migração: revisão e50b3d6e40a1
   OK  Repos: 1 repo(s) configurado(s)
   OK  Tarefas: credenciais aceitas
   não configurado  Fonte de PR: sem [prs] fonte no config.toml central
   ```

   Cada `FALHA` traz a correção na própria linha. Migração pendente se corrige com
   `monitor-versoes migrar` (`monitor-versoes --env development migrar` no desenvolvimento).

## Uso

```bash
monitor-versoes verificar 13.34.0 --repo meu-repo             # verde? tasks, faltantes
monitor-versoes verificar 13.34.0 --repo meu-repo --auditar   # versão liberada, sem escrever
monitor-versoes consulta  13.34.0 --repo meu-repo             # snapshot salvo, sem recalcular
monitor-versoes criar     13.35.0 --repo meu-repo             # cria a branch e compõe
monitor-versoes atualizar 13.35.0 --repo meu-repo             # aplica os commits faltantes
monitor-versoes atualizar 13.35.0 --repo meu-repo --continue  # após resolver conflito
monitor-versoes atualizar 13.35.0 --repo meu-repo --abort
monitor-versoes apagar    13.35.0 --repo meu-repo             # apaga do origin, do clone e do estado (ver Apagar uma versão)
monitor-versoes reconstruir-estado 13.35.0 --repo meu-repo    # regenera o estado a partir do git
monitor-versoes orfaos    13.35.0 --repo meu-repo             # commits sem referência de tarefa e o julgamento
monitor-versoes julgar-orfao 13.35.0 <hash> --repo meu-repo --chamado 123 --motivo "..."  # ou --nenhum
monitor-versoes sem-entrega 13.35.0 --repo meu-repo           # chamados sem commits e a marca de sem entrega
monitor-versoes marcar-sem-entrega 13.35.0 123 --repo meu-repo --motivo "..."  # deixa de cobrar chamado sem commit
monitor-versoes desmarcar-sem-entrega 13.35.0 123 --repo meu-repo
monitor-versoes tui                                           # interface interativa
monitor-versoes daemon iniciar                                # interface web local (ver Interface web)
monitor-versoes inscricao adicionar 13.35.0 --repo meu-repo   # atualizar periodicamente (ver Inscrições)
```

Todos os comandos de versão aceitam `--repo` (o nome de uma seção `[repos.<nome>]`),
`--debug`, `--sem-progresso`, `--task-source` e `--lista`. `monitor-versoes <comando> -h` lista
o resto.

### Apagar uma versão

Para desfazer uma versão criada por engano ou da base errada: `apagar` na CLI, a tecla `x` na TUI
ou **Apagar versão** na página da versão, na web. Saem a branch no `origin` e no clone, a worktree
(com o cherry-pick aberto, se houver), o que o motor guarda dela e a inscrição. Depois disso, o
mesmo número pode ser criado do zero.

A confirmação mostra o que se perde, inclusive os commits que só existem nesta versão. Se a branch
está no `origin` ou tem commit próprio, é preciso digitar o número. Versão liberada não se apaga.
Se a operação parar no meio, repita: ela continua de onde parou. O porquê em
[decisão 050](docs/decisoes/050-apagar-versao.md).

### Interface web

A interface web é servida por um daemon local, que ouve só em `127.0.0.1` (porta padrão
**8765**). O `--env` global vale como nos outros comandos.

```bash
monitor-versoes daemon iniciar     # sobe em segundo plano
monitor-versoes daemon parar       # para o de segundo plano
monitor-versoes daemon reiniciar   # para e sobe de novo
monitor-versoes daemon estado      # se roda, o endereço, se inicia no login e onde ver o log
monitor-versoes daemon rodar       # em primeiro plano, no terminal, e abre o navegador
```

- `iniciar`, com o daemon parado e sem início no login, pergunta se ele também deve iniciar no
  login; se não, oferece salvar a escolha e não perguntar mais. `--iniciar-login` liga sem
  perguntar; `--nunca-iniciar-login` desliga e salva o "nunca" (`[daemon] nunca_iniciar_login`
  no `config.toml` central), que só o `configurar` desfaz.
- `parar` pergunta se também deve parar de iniciar no login (padrão não); `--parar-login` para
  sem perguntar.
- `--sem-perguntas`, em `iniciar` e `parar`, não pergunta nada e deixa o login como está; sem
  terminal, é o que acontece.
- `--porta`, em `iniciar` e `reiniciar`, muda a porta e a salva em `[daemon] porta`; em `rodar`,
  vale só daquela vez. Sem ela, vale a salva.
- `rodar --sem-navegador` sobe sem abrir o navegador. Com um daemon rodando no terminal,
  `iniciar`, `parar` e `reiniciar` recusam: feche-o antes.

O porquê das peças de cada sistema: [045](docs/decisoes/045-daemon-processo-e-login-separados.md).

A interface tem uma página por nível: **Início** (versões em aberto, o que precisa de você,
inscrições e a execução em curso), **repositório** (versões abertas e liberadas, inscrições e
Nova versão) e **versão** (veredito, ações do estado, chamados, inscrição e histórico). A
trilha no topo volta um nível, e **⌘K** (Ctrl+K fora do macOS) busca repo, versão ou chamado.

As operações seguem rodando se a aba fechar. O porquê em
[decisão 030](docs/decisoes/030-front-end-web-spa-com-dist-versionado.md).

Um pick bloqueado por conflito se resolve de dois jeitos, inclusive misturados:

- **Resolver na web**, no painel do bloqueio: para cada arquivo, o editor mostra, como o
  Merge Editor do VS Code, theirs (o commit aplicado) e ours (o alvo) lado a lado e, embaixo,
  o resultado (que parte do que está em disco), com destaque de sintaxe e o que fica fora
  dos conflitos recolhido. Cada conflito tem "Aceitar theirs" e "Aceitar ours" no painel de
  cada lado e, no resultado, "Ambos" e, quando o bloco traz a base, "Usar base"; o
  resultado também se edita à mão, e o Ctrl+Z desfaz. A edição só vai para o disco em
  **Marcar resolvido**, que fica desabilitado enquanto restar marcador. Modify/delete se
  resolve com "Manter arquivo" ou "Apagar arquivo"; binário, rename, add/add sem texto e
  submódulo ficam para o editor local. "Reabrir" desfaz a resolução de um arquivo e volta os marcadores.
- **No seu editor**, na worktree que o painel mostra.

Quando a web resolve um arquivo (**Marcar resolvido**, **Manter arquivo** ou **Apagar
arquivo**), a tela abre o próximo não resolvido na ordem da lista, voltando ao início; um
arquivo que só se resolve no editor local abre com essa instrução. Se não sobrar nenhum
pendente, a web dispara o **Continuar** sozinha. Depois de resolver no editor local, o
**Continuar** é manual. Em qualquer front-end (CLI, TUI e web), o continuar recusa se algum
arquivo ainda não mesclado tiver marcador de conflito no disco, e aponta arquivo e linha. As
regras do conflito estão na [decisão 013](docs/decisoes/013-conflito-e-checkpoint.md).

Se a resolução não deixou alteração nenhuma no alvo, o continuar para e pede confirmação:
**Registrar vazio** (na CLI, `atualizar --continue --allow-empty`) entra com um commit vazio,
com o trailer `-x`, e o commit conta como aplicado; **Abortar** (`--abort`) o descarta.

#### Sugestão de resolução por IA

No editor de conflito, um modelo pode propor o conteúdo de cada bloco aberto. Para ligar,
instale o extra (`monitor-versoes[anthropic]`, veja "Instalação") e configure, no topo do
`config.toml` central (não vale em `[repos.<nome>]`):

```toml
[sugestao]
provedor = "anthropic"
# modelo = "claude-opus-5-5"   # padrão
```

A chave vai no `[ambiente]` como `ANTHROPIC_API_KEY`; outras credenciais da máquina não são
usadas. Sem `[sugestao] provedor`, ou sem o extra, a interface fica como antes.

Para usar a assinatura do Claude no lugar da chave da API, o provedor é o `claude-code`, que
roda o Claude Code (`claude -p`) e não precisa do extra:

```toml
[sugestao]
provedor = "claude-code"
# modelo = "claude-opus-5-5"   # padrão
```

Vale o login já feito no Claude Code ou um `CLAUDE_CODE_OAUTH_TOKEN` (de `claude setup-token`)
no `[ambiente]`, e o uso entra no limite do plano. Para o uso não sair do plano, o `claude` roda
sem `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, `ANTHROPIC_BASE_URL` e
`CLAUDE_CODE_USE_BEDROCK`/`_VERTEX`/`_FOUNDRY`. O `claude` é procurado no `PATH` e em `~/.local/bin`; o
`diagnostico` acusa quando não o acha.

Em arquivo pendente do tipo `conteudo`, o botão **Sugerir blocos abertos** pede uma proposta
para cada bloco do resultado ainda aberto, e a lente **Sugerir** de um bloco pede só a dele.
A proposta aparece numa faixa abaixo do bloco, com o conteúdo e o "Por quê:", e não muda o
resultado até o **Aplicar**, que vale como decisão do bloco (o Ctrl+Z o desfaz).
**Descartar** some com a faixa. Nada é gravado até o **Marcar resolvido**.

| Vai ao provedor | Não vai |
| --- | --- |
| caminho do arquivo | qualquer outro arquivo do repo |
| os lados (base, ours e theirs) de cada bloco pedido | blocos não pedidos e o trecho que mesclou sem conflito |
| mensagem do commit aplicado | histórico e diff de outros commits |
| identificador da tarefa que a mensagem cita (sem tarefa, não vai) | dados da fonte de tarefas além do identificador |
| só no `claude-code`: o bloco de ambiente do Claude Code (pasta temporária, sistema, shell) e o e-mail da conta logada | `CLAUDE.md`, hooks, MCP e configuração da máquina |

O porquê em [decisão 038](docs/decisoes/038-sugestao-de-resolucao-por-ia.md) e, para o
`claude-code`, na [046](docs/decisoes/046-sugestao-pela-assinatura-do-claude.md).

### Editar a configuração pela interface

Na TUI, a tecla `g` abre a tela de configuração; na web, a página `/config`, com link no cabeçalho. As
duas editam o `config.toml` central (geral, por repo e `[ambiente]`), preservam os comentários
do arquivo e validam antes de gravar. Mudanças no `[ambiente]` valem sem reiniciar. Salvar não
consulta o lock do clone: edite por um lugar de cada vez. O porquê:
[033](docs/decisoes/033-config-editavel-pelas-interfaces.md).

Na web, as seções ficam numa lateral por assunto, e os campos de um plugin, na seção que o
escolhe (os do provedor de sugestão, que não tem seção, em Avançado). A barra no topo mostra
o que falta (um repo com caminho, a fonte de PR e a de tarefas), e **Continuar** leva à
próxima pendência; a fonte que você não usa pode ser pulada neste navegador. **Testar**, nas fontes e em cada repo, roda a checagem do `diagnostico` sobre o
formulário, sem gravar nada.

#### Para autores de plugin

Para a tela mostrar as chaves do seu plugin (esquema, atribuição, fonte de tarefas, host de PR
ou provedor de sugestão), declare `campos_config` na classe, uma tupla de `Campo`:

```python
from motor.config import TABELA_AMBIENTE
from motor.config_edicao import Campo, Escopo, TipoCampo


class MinhaFonte:
    campos_config = (
        Campo(
            Escopo.GERAL,
            "tarefas",
            "sistema",
            TipoCampo.INTEIRO,
            "Sistema",
            descricao="Id do sistema no tracker",
            exemplo="7",
        ),
        Campo(
            Escopo.AMBIENTE,
            TABELA_AMBIENTE,
            "MINHA_FONTE_TOKEN",
            TipoCampo.TEXTO,
            "Token",
            segredo=True,
        ),
    )
```

No `[ambiente]`, `tabela` é `TABELA_AMBIENTE`; `segredo=True` esconde o valor na tela.
O atributo `campos_config` é opcional e plugin que falha ao carregar é ignorado; na TUI, a
aba Plugins só aparece quando algum plugin declara campos. Opcionais do `Campo`: `descricao`
(o tooltip da web), `padrao` (o valor sem a chave, mostrado ao lado do campo), `exemplo` (o placeholder da
web), `aviso_vazio` (aviso na tela enquanto o campo está vazio; num segredo, enquanto não está definido) e `backend` (o campo só aparece com aquele `DATABASE_BACKEND`).

Um host de PR implementa a porta `HostPr` (`motor/ports.py`): `prs_mergeadas(desde)`, as PRs
mergeadas desde a data (`None` = histórico inteiro), e `commits_da_pr(pr_id)`, os commits da
PR sem merge commits. O resto (varredura incremental, casamento com a referência, cache e
filtro pela principal) é do núcleo. O construtor recebe só nomeados (`prs`, o `[prs]`
mesclado; `arquivos`, os arquivos lidos; `remote_url`, uma função que devolve a URL do
`origin`) e não faz I/O: credencial e URL se cobram na primeira chamada. Registre a classe no
grupo `monitor_versoes.prs`.
`commits_da_pr` pode ser chamada de várias threads ao mesmo tempo, então estado mutável do
plugin precisa de trava.

Fonte de tarefas e host de PR podem oferecer `verificar_credenciais()`, opcional, que o
`diagnostico` usa: devolve `None` quando verificou, ou o motivo de não ter verificado (a linha
vira "não verificada"). Também podem oferecer `fechar()`, opcional, para liberar conexões
(não deve levantar exceção): o `diagnostico` o chama depois de verificar e, no host de PR, o
núcleo o chama ao fim de cada busca.

### Fontes de tasks e de commits

- **Tasks:** a `[tarefas] fonte` da config por padrão. Sem ela, `--task-source manual --lista arquivo.txt` lê um
  id de task por linha (`#` comenta).
- **Commits:** com `[prs] fonte`, os commits de cada task vêm das PRs mergeadas no host
  (o plugin `bitbucket` usa `BITBUCKET_TOKEN` e `BITBUCKET_EMAIL` do `[ambiente]`; o
  plugin `github`, o `GITHUB_TOKEN`; o plugin `gitlab`, o `GITLAB_TOKEN`); o grep
  pela referência em `origin/<principal>` fica como fallback. Sem `fonte`, só o grep.

### Chamado sem commits que não teve desenvolvimento

Um chamado marcado na versão sem nenhum commit deixa a versão com pendência. Quando isso é
proposital (o chamado foi resolvido em outro, por exemplo), marque-o como **sem entrega**,
com o motivo: pela CLI (`marcar-sem-entrega`), pela TUI (tecla `s`) ou pela web (expanda o
chamado na página da versão e use **Ignorar**). A marca vale para o repo, em todas as
versões em que o chamado está, e aparece com o motivo na lista de chamados. Chamado com
commit não pode ser marcado; se ganhar commit depois, a marca deixa de valer. O veredito
muda no próximo Verificar.

### Versões previstas

Um sistema externo, como o rastreador de tarefas, pode avisar o daemon de que uma versão
vai existir antes de alguém criar a branch dela. A versão prevista gera uma notificação
desktop e aparece no Início e na página do repositório com o botão **Criar**, que abre a
criação com o número preenchido. Nada é criado sozinho. O porquê:
[049](docs/decisoes/049-versoes-previstas-por-aviso-externo.md).

| Rota | Efeito |
| --- | --- |
| `POST /api/repos/{repo}/versoes/previstas/{numero}` | registra e notifica; repetir não notifica de novo; versão que já existe é ignorada |
| `DELETE /api/repos/{repo}/versoes/previstas/{numero}` | retira; retirar a que não existe não é erro |
| `GET /api/repos/{repo}/versoes/previstas` | lista as previstas do repo |

`POST` e `DELETE` respondem `204`. Repo fora da config ou sem checkout local responde `404`
nas três rotas. Número inválido responde `422` no `POST` e no `DELETE`, e número abaixo do
piso responde `422` no `POST`. Depois que a versão
passa a existir, a prevista sai da lista na próxima listagem de versões com fetch (a web já a
esconde antes). Elas ficam em `previstas.json`, no diretório de dados (ver [Windows](#windows)).

O daemon só aceita o cabeçalho `Host: 127.0.0.1:<porta>` (ou `localhost:<porta>`). De um
container no Docker Desktop ou no Colima, chame `http://host.docker.internal:<porta>` e mande
esse `Host`, por exemplo `curl -X POST -H 'Host: 127.0.0.1:8765'
http://host.docker.internal:8765/api/repos/meu-repo/versoes/previstas/17.3.0`. No Docker Engine
do Linux, o daemon escutando só em `127.0.0.1` não é alcançável do container
([#285](https://github.com/EduardoBllc/monitor-versoes/issues/285)).

### Worktrees mantidas em disco

Cada operação levanta a versão numa worktree em `<repo>-worktrees/`. `WORKTREES_MANTIDAS`
(default **3**) diz quantas ficam em disco para o próximo comando reusar em vez de refazer o
checkout; `0` descarta a cada run.

A eviction é por uso mais recente e nunca leva trabalho embora: worktree com alteração não
commitada ou cherry-pick pendente (um `atualizar` esperando `--continue`) é pulada.

### Inscrições

Uma inscrição pede ao motor que rode `atualizar` numa versão de tempos em tempos (aplica os
faltantes e faz push). Ficam num arquivo local, `~/.local/share/monitor-versoes/inscricoes.json`;
o porquê: [028](docs/decisoes/028-inscricoes-fora-do-estado.md).

```bash
monitor-versoes inscricao adicionar 13.35.0 --repo meu-repo --intervalo 1h  # Nm ou Nh, padrão 30m
monitor-versoes inscricao listar                                            # clone, intervalo, última execução
monitor-versoes inscricao remover 13.35.0 --repo meu-repo
monitor-versoes inscricao rodar                                             # dispara as vencidas agora
```

A identidade é o nome do repo mais a versão; reinscrever só troca o intervalo.
Com o daemon de pé, as inscrições vencidas rodam sozinhas (o daemon confere a
cada minuto); o porquê: [041](docs/decisoes/041-disparo-das-inscricoes-pelo-daemon.md). Ao subir,
o daemon remove o timer do systemd ou o LaunchAgent que versões antigas instalaram. Dois daemons
disparam em dobro: mantenha um só.
A execução não depende de diretório e não lê `.env`, nem quando o daemon a dispara: o filho usa
o `[ambiente]` do config central ou o ambiente que o daemon herdou.
Também dá para gerenciar na TUI (tecla `i`) e na web (na página da versão se inscreve; a lista aparece no Início e na página do repositório).

`rodar` executa as inscrições vencidas, uma por processo, e a falha de uma não impede as
outras. O desfecho da última execução aparece no `listar`:

| Desfecho | Significa |
| --- | --- |
| `aplicou` | commits aplicados e push feito |
| `nada` | nada a aplicar |
| `bloqueada` | conflito: checkpoint aberto, sem push |
| `pulada` | cherry-pick pendente na versão (nada roda até `atualizar --continue` ou `--abort`), ou repo ocupado por outra operação do motor (roda de novo na próxima vez que vencer) |
| `encerrada` | versão liberada; a inscrição é removida |
| `erro` | falha, com a mensagem; o processo que morre sem gravar resultado também vira `ERRO` |

#### Sem o daemon

Sem o daemon, agende você mesmo o `inscricao rodar` a cada minuto, com o caminho absoluto
do executável (`which monitor-versoes`). **Não use junto com o daemon** (vale para cron,
systemd e Windows): os dois disparariam em dobro (no Windows, o daemon apaga a tarefa manual ao subir). Com cron:

```cron
* * * * * /caminho/absoluto/monitor-versoes inscricao rodar
```

Ou com um par de unidades de usuário do systemd (`~/.config/systemd/user/`), que chamam o mesmo
comando:

```ini
# monitor-versoes-manual.service
[Service]
Type=oneshot
ExecStart=/caminho/absoluto/monitor-versoes inscricao rodar

# monitor-versoes-manual.timer
[Timer]
OnCalendar=minutely
[Install]
WantedBy=timers.target
```

Ative com `systemctl --user enable --now monitor-versoes-manual.timer`. O disparo
roda sem o agente SSH nem o `PATH` da sua sessão (push por SSH via agente pode falhar e virar
`erro`); no Linux, o timer de usuário só roda fora de uma sessão com `loginctl enable-linger`;
no macOS, a notificação desktop pode falhar num Python fora de um app empacotado (a falha vai
para o log).

Notificações desktop (via `desktop-notifier`; falha ao notificar vai para o log e não muda o
desfecho):

- **aplicou commits:** quantos e de quais chamados;
- **bloqueou:** commit, arquivos em conflito e chamados culpados;
- **item vermelho novo:** tarefa ambígua, tarefa sem commits, commit sumido ou conflitante que
  não estava na execução anterior (na primeira, todos);
- **erro:** só o primeiro de uma sequência; `PULADA` no meio não o repete;
- **encerrada:** versão liberada, inscrição removida.

## Problemas comuns

| Sintoma | Causa e saída |
| --- | --- |
| Pedir a sugestão dá erro de chave | Falta `ANTHROPIC_API_KEY` no `[ambiente]`. O erro aparece ao pedir, e o `monitor-versoes diagnostico` aponta a correção. |
| O botão **Sugerir blocos abertos** não aparece e o `diagnostico` pede `monitor-versoes[anthropic]` | O provedor `anthropic` está configurado, mas o extra não está instalado. Reinstale com o extra, como em "Instalação". |
| `ERROR: banco inacessivel: unable to open database file. Confira DATABASE_SQLITE_PATH ...` | O motor não abre o arquivo do estado. Confira o caminho de `DATABASE_SQLITE_PATH` e as permissões do arquivo e do diretório. |
| `ERROR: o suporte a Postgres no estado foi removido ...` | A configuração ainda tem `DATABASE_BACKEND=postgres` ou as cinco `DATABASE_HOST/PORT/NAME/USER/PASSWORD` ([decisão 035](docs/decisoes/035-estado-local-em-sqlite.md)). Antes de tirá-las, leve o estado para o SQLite com a última versão que tinha Postgres: `uvx --from git+https://github.com/EduardoBllc/monitor-versoes@7e95ad4abcf7ae99013a025ee434bbd28ea06616 motor migrar-estado --de postgresql://<usuario>:<senha>@<host>:<porta>/<banco> --para sqlite:///$HOME/.local/share/monitor-versoes/estado.db`. Depois, tire `DATABASE_BACKEND` e as `DATABASE_*` do `[ambiente]` (ou do `.env`). |
| `ERROR: faltando [tarefas] fonte em ...; ou use --task-source manual --lista <arquivo>` | Nenhuma fonte de tarefas na config. Defina `[tarefas] fonte` no `config.toml` central, ou use a lista manual. |
| `ERROR: .../config.toml: repo 'meu-repo' sem seção [repos.meu-repo] (existentes: ...)` | `--repo` não é o nome de uma seção. Crie `[repos.meu-repo]` no `config.toml` central ou use um nome da lista (`(nenhuma)` se o arquivo não existe). |
| `ERROR: .../config.toml: [repos.meu-repo] caminho é obrigatório` | A seção não tem `caminho`. Aponte para o clone. |
| `ERROR: .../config.toml: [repos.meu-repo] caminho '...' não é um diretório` | O `caminho` não existe. Confira o valor; `monitor-versoes diagnostico` checa todas as seções. |
| `ERROR: repo meu-repo ocupado por outra operação (pid N)` | Outro processo do motor (CLI, TUI, daemon ou inscrição) está criando, atualizando ou verificando nesse clone. Espere terminar; `consulta` e `verificar --auditar` rodam assim mesmo. O lock some com o processo, então não há arquivo para apagar. |
| `error: argument --repo: use um nome simples, sem caminho` | `--repo` recebeu um path. Passe só o nome da seção. |
| ``ERROR: o monitor-versoes não está instalado como `uv tool` ...`` | `plugin instalar`, `remover`, `atualizar` ou `atualizar-motor` rodado num checkout de desenvolvimento ou com `uv run`. Ali, plugins e atualização são pelo git e pelo `uv sync`; o `plugin listar` funciona. |
| `A reinstalação falhou (o erro do uv está acima). Para tentar à mão: ...` | O `uv` não conseguiu reinstalar (rede, credencial, conflito de dependência), e a instalação anterior continua como estava. No Windows, o ajudante encerra sozinho o daemon em segundo plano e mostra o resultado; um processo do motor vivo (a TUI ou um `daemon rodar`) trava a troca, então feche-os e rode a linha impressa no terminal. Com uma inscrição em andamento, a reinstalação recusa: tente quando ela terminar. |

## Próximos passos

- [docs/decisoes/](docs/decisoes/README.md) — o porquê de cada decisão do projeto.
- [CONTRIBUTING.md](CONTRIBUTING.md) — ambiente de desenvolvimento, verificações e fluxo de PR.
- Licença: [MIT](LICENSE).
