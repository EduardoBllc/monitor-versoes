"""Apagar uma versao por completo: `origin`, clone e estado
(docs/decisoes/050-apagar-versao.md)."""

from __future__ import annotations

from dataclasses import dataclass, field

from motor.domain.types import CommitRef, SituacaoDaBranch
from motor.engine.atualizar import versao_liberada
from motor.engine.criar import ARQUIVO_VERSAO, mensagem_do_versao
from motor.engine.deps import Deps
from motor.errors import NaoEncontrado, RecusaDeInvariante
from motor.progresso import Progresso


@dataclass(frozen=True)
class PreviaApagar:
    """O que se perde ao apagar, para a confirmacao."""

    # Volta no `apagar`: e o que a confirmacao aprovou. "" = nao esta no origin.
    tip_remoto: str = ""
    pick_aberto: bool = False
    alteracoes_pendentes: bool = False
    # Commits que so existem nesta versao, fora o do `VERSAO` feito pelo `criar`.
    proprios: list[CommitRef] = field(default_factory=list)
    # A interface pede para digitar o numero em vez de so confirmar.
    exige_numero: bool = False


def previa_apagar(deps: Deps, versao: str) -> PreviaApagar:
    branch, situacao = _alvo(deps, versao)
    principal = deps.versionamento().principal
    proprios = [
        c
        for c in deps.git.commits_proprios(f"origin/{principal}", branch)
        if not _feito_pelo_criar(deps, versao, c)
    ]
    return PreviaApagar(
        tip_remoto=situacao.tip_remoto,
        pick_aberto=situacao.pick_aberto,
        alteracoes_pendentes=situacao.alteracoes_pendentes,
        proprios=proprios,
        exige_numero=bool(situacao.tip_remoto or proprios),
    )


def apagar(deps: Deps, versao: str, tip_remoto: str) -> None:
    """`tip_remoto` e o da previa que o operador confirmou.

    O `origin` vai primeiro: e o unico passo que outro pode recusar, e a recusa
    nao deixa nada pela metade. Os seguintes ignoram o que ja saiu, entao
    repetir depois de uma falha conclui.
    """
    branch, situacao = _alvo(deps, versao)
    if situacao.tip_remoto != tip_remoto:
        raise RecusaDeInvariante(
            f"a branch {branch} mudou no origin depois da confirmacao - "
            "confira a previa de novo"
        )
    if tip_remoto:
        deps.progresso(Progresso("apagando a branch no origin"))
        deps.git.apagar_branch_remota("origin", branch, tip_remoto)
    deps.progresso(Progresso("apagando a branch e a worktree do clone"))
    deps.git.apagar_branch_local(branch)
    deps.estado.apagar_versao(deps.repo, versao)


def _alvo(deps: Deps, versao: str) -> tuple[str, SituacaoDaBranch]:
    """A branch e a situacao dela, com as recusas que valem para as duas operacoes."""
    if versao_liberada(deps, versao):
        raise RecusaDeInvariante(f"versao {versao} ja liberada - nao pode ser apagada")
    branch = deps.versionamento().branch(versao)
    situacao = deps.git.situacao_da_branch(branch)
    existe = (
        situacao.tip_remoto
        # Inclui a ref de rastreamento que sobrou de branch ja apagada no origin.
        or branch in deps.git.listar_branches()
        or deps.estado.versao(deps.repo, versao) is not None
    )
    if not existe:
        raise NaoEncontrado(f"versao {versao} nao existe em {deps.repo}")
    if situacao.presa_em:
        raise RecusaDeInvariante(
            f"a branch {branch} esta em checkout em {situacao.presa_em} - "
            "troque de branch la antes de apagar"
        )
    return branch, situacao


def _feito_pelo_criar(deps: Deps, versao: str, c: CommitRef) -> bool:
    return c.msg.strip() == mensagem_do_versao(versao) and deps.git.changed_files(
        c.hash_origem
    ) <= {ARQUIVO_VERSAO}
