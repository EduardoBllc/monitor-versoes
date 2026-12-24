# Decisões

Uma decisão por arquivo, `NNN-slug.md`, em prosa livre. Cada arquivo abre com o
status (`aceita` ou `substituída por NNN`) e a data, e linka as decisões de que
depende.

Aqui fica o porquê do sistema. Estrutura (schema, assinaturas, comandos) não está
aqui — essa o código responde melhor e sem apodrecer. Uso: [README.md](../../README.md).

## Ordem de leitura

Uma linha por decisão, na ordem em que a narrativa se encadeia.

1. [001](001-problema-completude-de-commits.md) — o problema: cherry-pick troca o hash; o escopo é completude de commits.
2. [002](002-oraculo-tres-fontes.md) — presença cruza fonte de tarefas, estado e git; verde só quando os três concordam.
3. [003](003-definicao-de-presente.md) — "presente" em três níveis: ancestral, trailer `-x`, patch-id legado.
4. [004](004-estado-descartavel.md) — o estado é projeção recuperável mais julgamento humano que só existe no banco.
5. [005](005-alvo-distribuicao-entre-versoes.md) — política `composta`: tarefa marcada em `V` vale para as abertas maiores e para liberadas após o corte.
6. [006](006-match-exato-no-dominio.md) — a busca traz candidatos; o match por word-boundary é do domínio.
7. [007](007-tarefa-em-duas-abertas.md) — tarefa em duas abertas pinta vermelho mas não aborta.
8. [008](008-autenticacao-tickio.md) — Tickio por credencial, cobrada na primeira busca; o erro chega tarde.
9. [009](009-inferencia-de-base.md) — esquema `vendabem`: base inferida pelo número; o commit gravado é o ponto de corte.
10. [010](010-travas-publicada-e-liberada.md) — `publicada` trava o rebuild; `liberada` congela.
11. [011](011-congelamento-no-banco.md) — o congelamento é trigger de banco mais recusa no adapter.
12. [012](012-divergencia-entre-fontes.md) — o que fazer em cada divergência entre as três fontes.
13. [013](013-conflito-e-checkpoint.md) — conflito: `rerere` com `autoUpdate`, nunca auto-resolve, checkpoint resumível.
14. [014](014-ordem-de-aplicacao-pelo-grafo.md) — o lote se aplica na ordem do grafo; data não entra.
15. [015](015-estado-regravado-ao-final-do-lote.md) — o estado é regravado uma vez, ao final do lote.
16. [016](016-multi-projeto-premissas.md) — multi-projeto barato (o ponto "sem config por projeto" foi revogado pela [024](024-config-por-projeto.md)).
17. [017](017-corte-por-projeto-na-fonte.md) — o Tickio já separa o alvo por projeto; o nome do repo vem do path.
18. [018](018-portas-e-adaptadores.md) — portas-e-adaptadores com núcleo puro e fakes fiéis.
19. [019](019-montagem-no-front-end.md) — `motor/montagem.py` monta os adapters, sem I/O.
20. [020](020-contrato-de-erro-por-tipo.md) — adapter só levanta `MotorError`; o contrato é por tipo.
21. [021](021-motor-nao-interativo.md) — o motor nunca pergunta: retorna um valor.
22. [022](022-fetch-origin-em-todo-entry-point.md) — todo entry point faz `git fetch origin` antes de ler refs.
23. [023](023-onde-nao-se-abstrai.md) — sem clock, sem cache de tag, sem trigger em `versao` (o "sem config por projeto" foi revogado pela [024](024-config-por-projeto.md) e o "sem clock" pela [025](025-reaproveitamento-da-verificacao.md)).
24. [024](024-config-por-projeto.md) — config por projeto em duas camadas (global e repo), piso sem padrão, import path só no central.
25. [025](025-reaproveitamento-da-verificacao.md) — `atualizar` reaproveita a verificação de até 5 minutos se tip e impressão não mudaram; o carimbo é cache.
26. [026](026-esquema-e-atribuicao-plugaveis.md) — esquema de versão e política de atribuição plugáveis; liberada e nomes de branch em camadas (config > esquema > padrão), com `semver`, `exata`, `main` e tag `{versao}` como padrão.
27. [027](027-fonte-de-tarefas-plugavel.md) — fonte de tarefas plugável e sem padrão no núcleo, carregada só no uso; `sistema` e `piso` saem do banco e ficam só na config.
28. [028](028-inscricoes-fora-do-estado.md) — inscrições num arquivo local fora do estado (o clone é da máquina); um processo por inscrição isola o ambiente (o "sem lock contra um `atualizar` manual" foi substituído pela [032](032-lock-por-repo-entre-processos.md)).
29. [029](029-repos-na-config-central.md) — repos são seções `[repos.<nome>]` do `config.toml` central, com `caminho`; saem `.monitor-versoes.toml`, aliases e `PROJECTS_DIR`; a linha `repo` nasce no primeiro uso.
30. [030](030-front-end-web-spa-com-dist-versionado.md) — `motor serve`: daemon local em `127.0.0.1` e SPA React/TS com build versionado (instalar não exige Node) e contrato tipado pelo OpenAPI (o lock de uma operação por repo dentro do daemon foi substituído pela [032](032-lock-por-repo-entre-processos.md)).
31. [031](031-ambiente-na-config-central.md) — banco e credenciais na tabela `[ambiente]` do `config.toml` central, só no topo; precedência central > `.env` > shell; inscrição sem diretório (o `motor init` saiu com a [035](035-estado-local-em-sqlite.md)).
32. [032](032-lock-por-repo-entre-processos.md) — um lock por clone (`flock` fora do clone) entre todos os processos do motor, pela operação inteira de quem escreve no clone; o segundo não espera: recusa com o pid, e a inscrição sai `PULADA`.
33. [033](033-config-editavel-pelas-interfaces.md) — TUI e web editam o `config.toml` central: plugins declaram `campos_config`, escrita com `tomlkit` preserva o arquivo, `[ambiente]` reaplicado sem reiniciar; salvar não consulta o lock do clone.
34. [034](034-julgamento-de-orfao.md) — o julgamento de órfão tem registro próprio, por versão; o `reconstruir-estado` e o `verificar` o aplicam como commit da tarefa do alvo, sem pôr tarefa no alvo, e a exclusão vence; listar e julgar não tomam o lock do clone.
35. [035](035-estado-local-em-sqlite.md) — o estado é local e mora só em SQLite; configuração antiga com Postgres dá erro, e a saída é o `migrar-estado` de um commit fixado.
36. [036](036-fonte-de-pr-plugavel.md) — host de PR plugável em `[prs] fonte`, sem padrão (sem ela, só o grep); o plugin só fala com o host e o pipeline de PR fica no núcleo; o estado de PR é por host e trocar de host o zera (o ponto "o Bitbucket vem no pacote" foi substituído pela [044](044-plugins-por-host.md)).
37. [037](037-teste-da-config-em-subprocesso.md) — a web testa uma peça da config sobre o rascunho não salvo num subprocesso com `XDG_CONFIG_HOME` temporário, para a credencial digitada não entrar no ambiente do daemon; timeout de 30 s, correção citando o `config.toml` real.
38. [038](038-sugestao-de-resolucao-por-ia.md) — a web pede à IA uma proposta por bloco aberto e o operador aplica ou descarta (só o **Marcar resolvido** grava); provedor plugável sem padrão em `[sugestao]`, `anthropic` como extra opcional com a chave só do `[ambiente]`; pedido sem lock (o provedor pela assinatura, que envia também o ambiente e o e-mail da conta, veio com a [046](046-sugestao-pela-assinatura-do-claude.md)).
39. [039](039-versionamento-por-tag.md) — versão pelos commits convencionais (squash merge, título do PR convencional), num PR de release que cria a tag `vX.Y.Z` e a Release; sem PyPI até o nome definitivo; checagem de atualização por `git ls-remote --tags`; `0.x` até a renomeação.
40. [040](040-instalacao-pelo-registro-do-uv.md) — `plugin` e `atualizar-motor` reconstroem a instalação do registro do `uv`, sem lista paralela; toda origem fixada em tag ou commit; checagem de versão nova por `git ls-remote` fora do caminho do comando, com cache de 24 h, nunca falha no `diagnostico`; a web só mostra; plugin por nome sem checagem.
41. [041](041-disparo-das-inscricoes-pelo-daemon.md) — com o `serve` de pé, uma thread dispara as inscrições vencidas a cada 60 s; o motor não instala mais agendador do SO (quem não usa o daemon agenda o `inscricao rodar`); filho em sessão própria e sem o `.env` do `serve`.
42. [042](042-instalador-e-daemon-no-login.md) — `install.sh` fino com o assistente em Python (`configurar`, questionary); `serve` no login como serviço de usuário, sem root; plugins do repo do motor na tag dele; pasta local como exceção à fixação da 040 (a peça única do login e o reinício em toda reinstalação foram substituídos pela [045](045-daemon-processo-e-login-separados.md)).
43. [043](043-reinstalacao-no-windows-por-ajudante.md) — no Windows o `uv` roda num ajudante destacado, fora do ambiente (um processo vivo dele quebra a troca); espera com prazo, serviço encerrado e religado, `pos-reinstalar` no ambiente novo (religar só o que estava ativado veio com a [045](045-daemon-processo-e-login-separados.md)).
44. [044](044-plugins-por-host.md) — o núcleo não conhece host: o Bitbucket vira `plugins/bitbucket`; os pacotes em `plugins/` são por host e registram os grupos que atendem, ligados pela `fonte` de cada seção; sem migração automática.
45. [045](045-daemon-processo-e-login-separados.md) — o daemon tem duas peças por sistema, o processo e o login, dirigidas pelo comando `daemon`; no Windows o login é a ação da tarefa de logon (`iniciar` ou `parar`), não uma marca de boot; a reinstalação só religa o daemon que rodava; `serve --sem-navegador` fica como ponte das peças antigas; as perguntas são da CLI (021 intacta).
46. [046](046-sugestao-pela-assinatura-do-claude.md) — provedor `claude-code`: roda `claude -p` isolado (sem ferramentas, MCP, configuração nem skills, em pasta temporária; sem `--bare`, que recusa OAuth) com a credencial do Claude Code; envia também o bloco de ambiente e o e-mail da conta; o filho roda sem `ANTHROPIC_API_KEY` nem o que troca destino ou backend; `claude` no `PATH` ou em `~/.local/bin`.
47. [047](047-atualizacao-agendada-pela-web.md) — a web agenda o `atualizar-motor`; duas travas globais (agendada, do daemon; reinstalação, do executor) recusam as operações dos repos por `AtualizacaoPendente`, conferidas por lock compartilhado após o lock do repo; executor destacado por sistema, `entregue` no Windows, resultado em arquivo, uma só notificação e `PATH` ampliado.
48. [048](048-instalacao-com-as-versoes-do-lock.md) — o `uv tool install` ignora o lock: instaladores e `comando_reinstalar` passam o `restricoes.txt` da ref de destino do motor em `--constraints`; vale para o ambiente inteiro; ref do GitHub sem o arquivo falha antes de trocar o ambiente.
49. [049](049-versoes-previstas-por-aviso-externo.md) — um sistema externo avisa o daemon das versões previstas (`POST`/`DELETE` em `/versoes/previstas/{numero}`), em vez de o daemon consultar a fonte de tarefas a cada ciclo; arquivo local fora do estado; o `POST` confere pelas refs locais, sem fetch (exceção à 022), e a listagem com fetch retira as que viraram versão.
50. [050](050-apagar-versao.md) — apagar uma versão por completo, inclusive a branch no `origin`: a confirmação mostra o que se perde e só vale para o commit que ela viu; `origin` primeiro, para a recusa dele não deixar nada pela metade; liberada nunca.
