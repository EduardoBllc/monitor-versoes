"""Marcar chamado sem commits como "sem entrega": o operador reconhece que o
chamado não teve desenvolvimento (ex.: resolvido em outro chamado), e o
`reconciliar` deixa de cobrá-lo.

A marca é por repo, não por versão: os commits de um chamado são os mesmos
em todas as versões. Chamado com commit nunca é marcado — a fonte é
consultada na hora, porque o snapshot da versão pode estar velho.
"""

from __future__ import annotations

from dataclasses import dataclass

from motor.engine.deps import Deps
from motor.errors import ErroDeEntrada
from motor.progresso import Progresso


@dataclass(frozen=True)
class ChamadoSemCommits:
    chamado: str
    motivo: str | None  # None = não marcado: segue cobrado como sem commits


def linha_sem_commits(c: ChamadoSemCommits) -> str:
    """A mesma linha na CLI e na TUI."""
    marca = "sem commits" if c.motivo is None else f"sem entrega: {c.motivo}"
    return f"{c.chamado} [{marca}]"


def listar_sem_entrega(deps: Deps, versao: str) -> list[ChamadoSemCommits]:
    """Chamados da versão sem commit no snapshot, com o motivo da marca."""
    versao = deps.versionamento().esquema.validar(versao)
    marcados = deps.estado.sem_entrega(deps.repo)
    return [
        ChamadoSemCommits(a.chamado, marcados.get(a.chamado))
        for a in deps.estado.atribuicoes(deps.repo, versao)
        if not a.commits
    ]


def marcar_sem_entrega(deps: Deps, versao: str, chamado: str, motivo: str) -> None:
    # O que não lê a rede vem antes do fetch: erro de digitação não paga rede.
    if not motivo.strip():
        raise ErroDeEntrada("o motivo é obrigatório")
    versao = deps.versionamento().esquema.validar(versao)
    atribuicao = next(
        (a for a in deps.estado.atribuicoes(deps.repo, versao) if a.chamado == chamado),
        None,
    )
    if atribuicao is None:
        raise ErroDeEntrada(f"chamado {chamado} não está na versão {versao}")
    if atribuicao.commits or any(
        j.chamado == chamado for j in deps.estado.julgamentos_orfao(deps.repo)
    ):
        raise _tem_commit(chamado)

    # Fetch antes da fonte (docs/decisoes/022-fetch-origin-em-todo-entry-point.md):
    # commit empurrado de outra máquina tem de recusar a marca.
    deps.progresso(Progresso("buscando refs do origin"))
    deps.git.fetch("origin")
    if deps.commit_source is None:
        raise AssertionError("Deps.commit_source nao montado")
    deps.progresso(Progresso("procurando commits do chamado"))
    if deps.commit_source.resolve([chamado]).get(chamado):
        raise _tem_commit(chamado)

    deps.estado.marcar_sem_entrega(deps.repo, chamado, motivo.strip())


def desmarcar_sem_entrega(deps: Deps, versao: str, chamado: str) -> None:
    deps.versionamento().esquema.validar(versao)
    deps.estado.desmarcar_sem_entrega(deps.repo, chamado)


def _tem_commit(chamado: str) -> ErroDeEntrada:
    return ErroDeEntrada(
        f"chamado {chamado} tem commit: só chamado sem commit pode ficar sem entrega"
    )
