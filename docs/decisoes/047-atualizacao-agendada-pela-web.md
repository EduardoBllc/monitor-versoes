# Atualização agendada pela web

- **Status:** aceita
- **Data:** 2026-12-03
- **Depende de:** [032](032-lock-por-repo-entre-processos.md), [040](040-instalacao-pelo-registro-do-uv.md),
  [041](041-disparo-das-inscricoes-pelo-daemon.md), [043](043-reinstalacao-no-windows-por-ajudante.md),
  [045](045-daemon-processo-e-login-separados.md)

A web só mostrava o aviso de versão nova ([040](040-instalacao-pelo-registro-do-uv.md)); quem
queria atualizar ia ao terminal. O botão agenda o mesmo `atualizar-motor`. A reinstalação troca o
código e reinicia o daemon: com uma operação no meio de um clone, ela a mataria. Daí a trava global.

**Duas travas globais, cada uma com um dono.** `atualizacao-agendada.lock` é do daemon e vale do
clique até ele ver o desfecho (ou cancelar antes do lançamento); lançar o executor não a solta.
Como o agendamento vive em memória, se o daemon morre a trava some com ele. `reinstalacao.lock` é
de quem reinstala (o executor, a CLI ou, no Windows, o ajudante) e cobre o que o daemon não cobre:
o reinício dele pela própria reinstalação, a reinstalação feita pela CLI e o ajudante do Windows.
Duas travas porque o dono muda no meio: quando o daemon cai, o lock de quem reinstala já está de
pé, sem janela.

**A conferência é por lock compartilhado.** `travar()` toma o lock do clone ([032](032-lock-por-repo-entre-processos.md))
e depois confere as duas travas globais com `flock` compartilhado, sem tomá-las: conferências não
se excluem, só o dono (exclusivo). A ordem importa: conferir antes deixaria uma operação pegar o
repo depois que o daemon o viu livre. No Windows o lock é exclusivo, então a conferência tenta de
novo antes de concluir que há dono, e os donos insistem por mais tempo para não perder a vez.

**A recusa é subclasse de `RepoOcupado`.** `AtualizacaoPendente` herda o tratamento que já
existe (inscrição `PULADA`, CLI sai com 1) sem ramificar em cada chamador; a API a distingue pelo
tipo `atualizacao`, para a web explicar o motivo.

**O agendamento espera o que está em curso.** Com a trava agendada tomada, nada novo começa; o
daemon lança o executor só quando estão livres as inscrições, os repos (pelo lock do clone e, para
a auditoria, que roda sem ele, pelas execuções do próprio daemon), a trava de reinstalação e o
ajudante do Windows ainda pendente de uma reinstalação feita no terminal. A vista lista o que
aguarda. Cancelar vale só antes do lançamento.

**Executor destacado, por sistema.** O `atualizacao-executar` precisa sobreviver ao reinício do
daemon que ele mesmo provoca. No Linux sobe pelo `systemd-run --user`, fora do cgroup da unit; no
macOS, em sessão própria; no Windows, pelo trampolim e fora do job, para o `schtasks /end` não
matar o ajudante. Sem como destacar no Windows não há fallback, porque o ajudante morreria com o
daemon.

**No Windows, o estado `entregue`.** O executor entrega o comando ao ajudante
([043](043-reinstalacao-no-windows-por-ajudante.md)) e sai: o `uv` ainda vai rodar, num processo
que mata o daemon. O resultado fica `entregue`, o ajudante grava o desfecho dele, e quem lê o
resolve a partir dali, com prazo para o ajudante que nunca tomar o lock. Há uma janela entre a
saída do executor e o lock do ajudante; o daemon a cobre pelo `comando.json` sem resultado.

**Resultado em arquivo, notificação única.** O desfecho é um `resultado.json` (gravado
atomicamente) e a saída do executor e do `uv` vai para o `saida.log`: o daemon pode ter morrido e
renascido, e o executor não tem terminal. O processo que viu o desfecho primeiro notifica e grava
`notificado`; a web lê o mesmo arquivo e dispensa pelo `dispensado`. Cada daemon tem uma
`instancia`, e a web recarrega quando a vê mudar, que é como ela sabe que voltou na versão nova.
Falha traz a cauda do `saida.log`, para o erro do `uv` aparecer.

**`PATH` ampliado.** Sob o `systemd` ou o `launchd` o ambiente não tem o `PATH` do shell, e o `uv`
não é achado. O executor acrescenta os diretórios padrão do instalador do `uv`; se ele estiver em
outro lugar, o erro diz que não o achou, em vez de falhar calado.

**Só com o daemon como serviço.** Agendar exige serviço ativo e novidade a exibir; um `daemon
rodar` no terminal não tem quem o religue.

**Limites aceitos.** Um executor que trava sem morrer (um `uv` pendurado) segura a trava até
alguém matar o processo; não há prazo que o derrube. Um `daemon rodar` noutra porta, com o serviço
ativo, mostra o botão, mas quem reinicia é o serviço: a web dessa porta desiste no prazo e mostra o
comando.
