"""Portas (interfaces) do motor.

## Contrato de erro

Adapter levanta `MotorError` ou subclasse, e **nada mais**. Exceção fora dessa
familia e tratada como bug: os services propagam em vez de degradar, e o
front-end imprime traceback.

O vocabulario esta em `motor.errors`:

- `RecusaDeInvariante` — a operacao e ilegal; o dado esta integro
- `NaoEncontrado` — o que foi pedido nao existe
- `BackendIndisponivel` — o servico nao respondeu
- `RespostaInvalida` — respondeu, fora do contrato
- `MotorError` puro — falha que o site nao sabe classificar

Assere por **tipo**, nunca por substring de mensagem: a suite e publicada, e
casar texto em portugues reprovaria um adapter correto escrito em outro idioma.

## Parametros posicionais

Toda assinatura aqui marca os parametros como posicionais (`/`). Nenhum chamador
passa por nome, e o type checker nao pega renome de parametro — marcar posicional
torna o renome explicitamente permitido em vez de um risco nao verificado.
"""

from __future__ import annotations

import datetime
from collections.abc import Iterable
from dataclasses import dataclass
from enum import IntEnum
from typing import Protocol

from motor.domain.conflito import Estagios, PedidoAoProvedor, PropostaDeBloco
from motor.domain.types import (
    Atribuicao,
    CommitRef,
    ContextoAtribuicao,
    Exclusion,
    JulgamentoOrfao,
    PrIndex,
    RepoInfo,
    SituacaoDaBranch,
    Verificacao,
    VersaoInfo,
)


class CherryPickOutcome(IntEnum):
    """Estados do cherry-pick.

    VAZIO e o terceiro estado que o git tem e o motor nao tinha: o pick nao
    deixou alteracao nenhuma (o conteudo ja esta no alvo, ou a resolucao do
    conflito o zerou). O git sai com erro e deixa CHERRY_PICK_HEAD aberto
    esperando `--skip` ou `git commit --allow-empty` — nao e conflito, e
    `--continue` nunca fecha.
    """

    APLICADO = 0
    CONFLITO = 1
    VAZIO = 2


@dataclass(frozen=True)
class MergePrediction:
    """Previsão de merge; se limpa, traz a árvore que alimenta o próximo."""

    conflita: bool
    arquivos_conflito: list[str]
    arvore_resultante: str = ""


class TaskSource(Protocol):
    """Fonte de tarefas (plugin da config, lista manual)."""

    def fetch(self, versao: str, /) -> list[str]:
        """Numeros de chamado marcados para a versao."""
        ...


class CommitSource(Protocol):
    """Fonte de commits de uma tarefa (grep na principal, PR do host).

    Recebe o lote inteiro para permitir uma varredura unica — grep com o
    --grep de todos os chamados juntos. Pode omitir chamado sem commit; a
    completude e garantida pelo TargetResolver.
    """

    def resolve(self, chamados: list[str], /) -> dict[str, list[CommitRef]]:
        """Acha os commits de cada chamado."""
        ...


class HostPr(Protocol):
    """Host de código onde vivem as PRs (plugin de `[prs] fonte`).

    So fala com o host. Varredura incremental, indice, casamento com a
    referencia, cache `PR -> commits` e filtro pela principal sao do nucleo
    (`PrCommitSource`), para que host novo herde as correcoes ja feitas
    (docs/decisoes/036-fonte-de-pr-plugavel.md).

    Opcionais, lidos so se existirem: `verificar_credenciais()`, chamado pelo
    `monitor-versoes diagnostico` (devolve `None` ao verificar, ou o motivo de
    nao ter verificado); `fechar()`, chamado pelo nucleo ao fim de cada busca
    para liberar conexoes e que nao deve levantar; e `campos_config`, as
    chaves que o plugin declara para a modal de configuracao.
    """

    def prs_mergeadas(self, desde: datetime.datetime | None, /) -> Iterable[PrIndex]:
        """PRs mergeadas com `updated_on >= desde`; None = historico inteiro.

        Titulo e branch crus. Reentregar PR ja conhecida e permitido: o indice
        faz upsert.
        """
        ...

    def commits_da_pr(self, pr_id: int, /) -> list[CommitRef]:
        """Commits da PR, sem merge commits e sem `chamado`.

        O nucleo cacheia o que vier: o filtro de merge commit tem de vir antes.
        Pode ser chamada de várias threads ao mesmo tempo.
        """
        ...


class GitRepo(Protocol):
    """Repositório Git.

    **Assimetria entre fake e adapter:** FakeGit levanta `NaoEncontrado` em
    `merge_base`, `commit_meta`, `patch_id`, `changed_files`, `resolve_ref`,
    `cherry_pick_x`, `remote_url`, `push_branch` e `read_file`.
    `GitSubprocess` funila essas mesmas condições por um `exit status` genérico
    sem classe — porque não sabe se falhou por conflito, permissão, objeto
    ausente ou bug de invocação, e adivinhar seria pior. **Não ramifique em
    `NaoEncontrado` vindo de `GitRepo`** — a divergência existe por design e
    nada (ao contrário de `EstadoRepo`) a pega automaticamente.
    """

    def merge_base(self, a: str, b: str, /) -> str:
        """Base comum de dois commits."""
        ...

    def is_ancestor(self, commit: str, branch: str, /) -> bool:
        """Verifica se commit é ancestral de branch. Commit que não existe no
        clone não é ancestral; branch inexistente é erro."""
        ...

    def search_commits(self, padroes: list[str], refs: str, /) -> list[CommitRef]:
        """Commits cuja mensagem contém algum dos termos, como texto literal e
        sem olhar caixa."""
        ...

    def commits_in_range(self, from_: str, to: str, /) -> list[CommitRef]:
        """Commits no intervalo from_ até to."""
        ...

    def commit_meta(self, hash: str, /) -> CommitRef:
        """Metadados do commit."""
        ...

    def commits_meta(self, hashes: list[str], /) -> dict[str, CommitRef]:
        """Metadados de vários commits numa varredura só.

        Ler meta commit por commit custa, num snapshot de versao inteira, um
        processo git por commit (dois, com o parent).
        Recebe o lote pelo mesmo motivo que o CommitSource recebe: deixar o
        adapter varrer uma vez.

        Hash desconhecido simplesmente falta no retorno — quem chama decide o
        fallback. Contrato igual ao de `commit_meta` no resto: mesmos campos,
        mesma data (a do committer), `parent` = primeiro pai.
        """
        ...

    def ordem_topologica(self, hashes: list[str], /) -> list[str]:
        """Os `hashes` com ancestral antes de descendente.

        E a ordem em que um lote pode ser cherry-picked: a data do autor
        sobrevive ao rebase e deixa de dizer quem depende de quem. Hash
        desconhecido falta no retorno, como em `commits_meta`.
        """
        ...

    def patch_id(self, hash: str, /) -> str:
        """ID do patch (para comparação de conteúdo)."""
        ...

    def changed_files(self, hash: str, /) -> frozenset[str]:
        """Caminhos alterados pelo commit (para o nível 4 do oráculo de presença)."""
        ...

    def patch_ids(self, hashes: list[str], /) -> dict[str, str]:
        """`patch_id` em lote, de hashes completos; desconhecido, abreviado ou sem patch falta no retorno."""
        ...

    def changed_files_lote(self, hashes: list[str], /) -> dict[str, frozenset[str]]:
        """`changed_files` em lote, de hashes completos; desconhecido ou abreviado falta no retorno."""
        ...

    def resolve_ref(self, ref: str, /) -> str:
        """Resolve uma referência para hash."""
        ...

    def use_worktree(self, branch: str, /) -> None:
        """Seleciona worktree por branch."""
        ...

    def worktree_atual(self, /) -> str:
        """Diretório da worktree do último `use_worktree`, sem I/O."""
        ...

    def cherry_pick_x(self, hash: str, /) -> CherryPickOutcome:
        """Cherry-pick de um commit."""
        ...

    def conflicted_paths(self) -> list[str]:
        """Caminhos em conflito (após cherry-pick)."""
        ...

    def pending_cherry_pick(self) -> tuple[str, bool]:
        """Cherry-pick pendente: (hash, ok)."""
        ...

    def arquivos_do_pick(self) -> dict[str, bool]:
        """Arquivos do conflito do pick pendente: caminho -> já resolvido."""
        ...

    def estagios(self, caminho: str, /) -> Estagios:
        """Base, ours, theirs e disco de um arquivo do pick, byte a byte."""
        ...

    def disco_bytes(self, caminho: str, /) -> bytes | None:
        """Bytes do arquivo na worktree; `None` se ausente, link ou não regular."""
        ...

    def resolver(self, caminho: str, conteudo: str | None, /) -> None:
        """Grava o conteúdo e marca resolvido; `None` resolve apagando."""
        ...

    def reabrir(self, caminho: str, /) -> None:
        """Desfaz a resolução e devolve o arquivo ao conflito."""
        ...

    def continue_cherry_pick(self) -> CherryPickOutcome:
        """Continua cherry-pick. VAZIO = a resolucao nao deixou alteracao e o
        pick segue aberto (nada foi commitado)."""
        ...

    def commit_pick_vazio(self) -> None:
        """Fecha o pick pendente como commit vazio, mantendo a mensagem
        original e o trailer -x."""
        ...

    def abort_cherry_pick(self) -> None:
        """Aberta cherry-pick."""
        ...

    def predict_merge(
        self, parent: str, branch_tip: str, commit: str, /
    ) -> MergePrediction:
        """Prevê merge."""
        ...

    def culpados_por_linha(
        self, base: str, parent: str, commit: str, arquivos: list[str], /
    ) -> dict[str, list[CommitRef]]:
        """Commits em base..parent que tocaram as mesmas linhas que `commit`
        altera nos `arquivos`. Atribui o conflito a quem o causou.
        """
        ...

    def worktree_add(self, branch: str, base: str, /) -> None:
        """Cria worktree."""
        ...

    def worktree_gc(self, manter: int, atual: str, nossas: list[str], /) -> list[str]:
        """Descarta worktrees de versao alem das `manter` de uso mais recente.

        `nossas` sao as branches das versoes conhecidas, da mais recente para a
        mais antiga pelo esquema: so elas e a `atual` sao candidatas, e
        worktree criada a mao fora delas nunca e tocada. `atual` sobrevive
        sempre que `manter >= 1`. Com `manter == 0` remove todas, inclusive a
        `atual`. Devolve as removidas. Nunca leva trabalho
        embora: worktree com alteracao nao commitada ou cherry-pick pendente e
        pulada.
        """
        ...

    def tag_exists(self, tag: str, /) -> bool:
        """Verifica se tag existe."""
        ...

    def remote_branch_exists(self, remote: str, branch: str, /) -> bool:
        """Verifica se branch remota existe."""
        ...

    def remote_url(self, remote: str, /) -> str:
        """URL do remoto (ex: git@host:ws/repo.git)."""
        ...

    def push_branch(self, remote: str, branch: str, /) -> None:
        """Publica branch no remoto (-u)."""
        ...

    def situacao_da_branch(self, branch: str, /) -> SituacaoDaBranch:
        """Onde a branch existe agora; consulta o `origin`. Branch que não existe
        em lugar nenhum devolve a situação vazia, não erro."""
        ...

    def commits_proprios(
        self, principal: str, branch: str, tip_remoto: str, /
    ) -> list[CommitRef]:
        """Commits que somem se a branch (local e em `origin`) for apagada.

        `tip_remoto` e o da `situacao_da_branch` ("" = nao publicada): a ref de
        rastreamento pode estar atras dele. `NaoEncontrado` se o commit nao esta
        no clone, porque a lista sairia incompleta sem ninguem saber.

        Ficam de fora os alcançáveis por outra branch ou tag e os que a
        `principal` já tem com outro hash: patch igual, ou pick (trailer -x) de
        um commit dela. Branch que não existe devolve lista vazia.
        """
        ...

    def apagar_branch_remota(self, remote: str, branch: str, tip: str, /) -> None:
        """Apaga a branch do remoto, só se ela ainda aponta para `tip`."""
        ...

    def apagar_branch_local(self, branch: str, /) -> None:
        """Apaga a branch do clone: worktree (mesmo com pick aberto), head local
        e ref de rastreamento. O que já não existe é ignorado."""
        ...

    def avancar_para_remota(self, branch: str, /) -> None:
        """Fast-forward da worktree até origin/<branch>, sem rede; no-op sem a ref."""
        ...

    def fetch(self, remote: str, /) -> None:
        """Atualiza as referencias remote-tracking (ex: origin/main), sem
        tocar em branch local nenhuma."""
        ...

    def listar_branches(self) -> list[str]:
        """Nomes curtos de refs/heads/ e refs/remotes/origin/, sem filtro,
        ordenados e sem repeticao. Quem decide o que e versao e o `Catalogo`."""
        ...

    def listar_tags(self) -> list[str]:
        """Nomes de refs/tags/, sem filtro, ordenados."""
        ...

    def read_file(self, branch: str, path: str, /) -> bytes:
        """Lê arquivo em branch."""
        ...

    def write_file(
        self, branch: str, path: str, content: bytes, mensagem_commit: str, /
    ) -> None:
        """Escreve e commita arquivo em branch. Conteudo igual ao commitado, ou
        caminho que o repo ignora, nao gera commit."""
        ...


class EsquemaVersao(Protocol):
    """Esquema de versão: o que é um número, a ordem e a base de cada versão
    (docs/decisoes/026-esquema-e-atribuicao-plugaveis.md).

    O núcleo não interpreta número de versão: valida, ordena e escolhe a
    ref-base sempre por aqui. O ponto de corte continua sendo do núcleo
    (`merge-base` entre a ref-base e a versão).

    `branch_versao` (template com `{versao}`) e `branch_principal` são a camada
    do esquema nos nomes de branch; `None` = não declara, e vale o padrão do
    núcleo. A config vence os dois.
    """

    branch_versao: str | None
    branch_principal: str | None

    def validar(self, numero: str, /) -> str:
        """O número aparado, ou `ErroDeEntrada` se o esquema não o reconhece."""
        ...

    def ordenar(self, numeros: list[str], /) -> list[str]:
        """Os números em ordem crescente."""
        ...

    def base(self, numero: str, existentes: list[str], principal: str, /) -> str:
        """A ref-base de `numero`: um nome de `existentes` (versões com branch
        ou liberadas) ou o próprio `principal`. `NaoEncontrado` se não há base."""
        ...

    def tipo(self, numero: str, /) -> str | None:
        """Rótulo livre que o núcleo grava e mostra sem interpretar; `None` = sem tipo."""
        ...

    def sugerir(self, existentes: list[str], /) -> list[str]:
        """Próximas versões sugeridas a partir das existentes (modal de criar)."""
        ...

    def liberacoes(
        self, git: GitRepo, versoes: list[str], /
    ) -> dict[str, datetime.datetime] | None:
        """Critério de liberação próprio: `{versão: data}` das `versoes` que o
        esquema dá por liberadas. `None` = não declara, e vale a tag homônima.

        A data vem do repositório, nunca do relógio: a suíte de conformidade
        (`motor.conformidade`) cobra isso.
        """
        ...


class PoliticaAtribuicao(Protocol):
    """Decide de quais versoes vem as tarefas do alvo de uma versao
    (docs/decisoes/026-esquema-e-atribuicao-plugaveis.md)."""

    def fontes(self, alvo: str, contexto: ContextoAtribuicao, /) -> list[str]:
        """As versoes cujas tarefas caem no alvo, em ordem crescente."""
        ...


class EstadoRepo(Protocol):
    """Estado persistente. Projecao materializada para versao em construcao;
    registro unico e imutavel para versao liberada.
    """

    def garantir_repo(self, nome: str, /) -> None:
        """Cria o repo no primeiro uso; idempotente."""
        ...

    def listar_repos(self) -> list[RepoInfo]:
        """Repos conhecidos, em ordem de nome."""
        ...

    def registrar_versao(self, repo: str, info: VersaoInfo, /) -> None:
        """Upsert da versao operada. Nao toca `liberada_em`."""
        ...

    def regravar_base(
        self, repo: str, versao: str, base_ref: str, base_commit: str, /
    ) -> None:
        """Troca a base gravada. So para o `criar`: a branch acabou de nascer
        dela, e a linha pode ser de uma branch apagada. NaoEncontrado se a
        versao nao existir no estado."""
        ...

    def marcar_liberadas(
        self, repo: str, liberadas: dict[str, datetime.datetime], /
    ) -> None:
        """Grava a data de liberacao das versoes que ganharam tag. Ignora
        versao ausente do estado e nao reescreve data ja gravada."""
        ...

    def versao(self, repo: str, numero: str, /) -> VersaoInfo | None:
        """A versao como esta no estado. A `base` daqui e a autoritativa —
        recomputar BaseResolver a cada run faria a base de uma X.0.0 seguir o
        tip atual da principal em vez do ponto onde a branch foi cortada."""
        ...

    def versoes(self, repo: str, /) -> list[VersaoInfo]:
        """As versoes do repo no estado, por `numero`."""
        ...

    def marcar_atualizada(
        self, repo: str, versao: str, quando: datetime.datetime, /
    ) -> None:
        """Grava quando a versao foi atualizada pela ultima vez; sobrescreve."""
        ...

    def atribuicoes(self, repo: str, versao: str, /) -> list[Atribuicao]: ...

    def substituir_atribuicoes(
        self, repo: str, versao: str, novas: list[Atribuicao], /
    ) -> None:
        """Apaga e reinsere. NaoEncontrado se a versao nao existir no estado,
        RecusaDeInvariante se ja estiver liberada."""
        ...

    def apagar_versao(self, repo: str, versao: str, /) -> None:
        """Apaga a versao e o que e so dela: atribuicoes, verificacao,
        julgamentos e exclusoes. Ausente nao e erro; liberada e
        RecusaDeInvariante. O "sem entrega" fica: e do repo."""
        ...

    def exclusoes(self, repo: str, /) -> list[Exclusion]: ...

    def sem_entrega(self, repo: str, /) -> dict[str, str]:
        """chamado -> motivo."""
        ...

    def marcar_sem_entrega(self, repo: str, chamado: str, motivo: str, /) -> None:
        """Marcar de novo substitui o motivo."""
        ...

    def desmarcar_sem_entrega(self, repo: str, chamado: str, /) -> None:
        """NaoEncontrado se o chamado nao estiver marcado."""
        ...

    def julgamentos_orfao(self, repo: str, /) -> list[JulgamentoOrfao]:
        """Julgamentos de órfão de todas as versões do repo, ordenados por
        `(versao_numero, hash_origem)`."""
        ...

    def julgar_orfao(self, repo: str, j: JulgamentoOrfao, /) -> None:
        """Upsert por `(repo, versao_numero, hash_origem)`. NaoEncontrado se a
        versão não existir no estado. Não passa pelo congelamento: grava também
        em versão liberada."""
        ...

    def commits_de_pr(
        self, repo: str, pr_ids: list[int], /
    ) -> dict[int, list[CommitRef]]:
        """Commits em cache das PRs pedidas, ordenados por data.

        PR ausente do dict = nunca consultada, e a fonte tem que ir na API.
        Lista vazia significaria "PR sem commit nenhum", e a diferenca importa:
        confundir as duas faria a PR nova nunca mais ser buscada.
        """
        ...

    def gravar_commits_de_pr(
        self, repo: str, commits: dict[int, list[CommitRef]], /
    ) -> None:
        """Guarda os commits de PRs MERGED. Upsert por (repo, pr_id, hash).

        So fato imutavel entra: PR mergeada nao ganha nem perde commit. O
        `chamado` fica de fora porque vem da busca, nao da PR — duas tarefas
        podem apontar para a mesma PR.
        """
        ...

    def prs_indexadas(self, repo: str, /) -> list[PrIndex]:
        """Indice local das PRs mergeadas, em ordem de `pr_id`.

        E o que responde "quais PRs casam com ch1234" sem ir na API.
        """
        ...

    def marca_varredura(self, repo: str, host: str, /) -> datetime.datetime | None:
        """Ate quando o indice do `host` esta completo. None = nunca varrido
        por esse host, e a proxima varredura baixa o historico inteiro."""
        ...

    def gravar_varredura(
        self, repo: str, host: str, prs: list[PrIndex], ate: datetime.datetime, /
    ) -> None:
        """Indice e marca na MESMA transacao.

        A atomicidade e o contrato, nao um detalhe: marca avancada por cima de
        indice incompleto deixa as PRs que faltaram fora de toda janela futura.

        Se a marca gravada e de outro `host`, indice e cache `PR -> commits` do
        repo sao apagados na mesma transacao: `pr_id` igual em outro host e
        outra PR, e a marca antiga faria o host novo pular o historico.
        """
        ...

    def gravar_verificacao(self, repo: str, versao: str, v: Verificacao, /) -> None:
        """Upsert do carimbo, um por versão. NaoEncontrado se a versão não
        existir no estado."""
        ...

    def verificacao(self, repo: str, versao: str, /) -> Verificacao | None:
        """O carimbo da versão; None se não há ou se está ilegível (cache:
        ilegível equivale a ausente)."""
        ...


class Notificador(Protocol):
    def notificar(self, titulo: str, corpo: str, /) -> None:
        """Mostra uma notificação ao usuário. Falha levanta MotorError."""
        ...


class ProvedorSugestao(Protocol):
    def propor(self, pedido: PedidoAoProvedor, /) -> list[PropostaDeBloco]:
        """Propõe a resolução dos blocos do pedido. Só levanta MotorError."""
        ...
