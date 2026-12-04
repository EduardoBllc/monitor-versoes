from __future__ import annotations

import datetime

from motor.adapters.commitsource.fake import FakeCommitSource
from motor.adapters.estado.fake import FakeEstado
from motor.adapters.git.fake import FakeGit
from motor.adapters.tasksource.fake import FakeTaskSource
from motor.domain.types import Atribuicao, RepoInfo, VersaoInfo
from motor.engine.consultar import consultar
from motor.engine.deps import Deps
from tests.versionamento import ESCALONADO_COMPOSTA


def _deps(git: FakeGit, estado: FakeEstado) -> Deps:
    return Deps(
        versionamento=ESCALONADO_COMPOSTA,
        git=git,
        tasks=FakeTaskSource(),
        estado=estado,
        repo="r",
        commit_source=FakeCommitSource(),
    )


def _estado(atribuicoes: list[Atribuicao]) -> FakeEstado:
    estado = FakeEstado(repos={"r": RepoInfo(nome="r")})
    estado.registrar_versao("r", VersaoInfo(numero="13.34.0"))
    estado.substituir_atribuicoes("r", "13.34.0", atribuicoes)
    return estado


def test_chamado_sem_commit_marcado_traz_o_motivo():
    # Por repo: a marca aparece em toda versao em que o chamado esta.
    git = FakeGit()
    git.add_commit("a1", "", "ch9 um", datetime.datetime(2026, 1, 1))
    estado = _estado(
        [
            Atribuicao(chamado="9", commits=["a1"]),
            Atribuicao(chamado="25"),
            Atribuicao(chamado="30"),
        ]
    )
    estado.marcar_sem_entrega("r", "25", "resolvido no 9")
    # Marca velha de chamado que depois ganhou commit nao vale.
    estado.marcar_sem_entrega("r", "9", "antiga")

    chamados = consultar(_deps(git, estado), "13.34.0")

    assert {c.chamado: c.sem_entrega for c in chamados} == {
        "9": None,
        "25": "resolvido no 9",
        "30": None,
    }


def test_ordena_pelo_commit_de_origem_mais_adiante_no_grafo():
    # O repo de estado devolve por chamado (ordem alfabetica: 100, 25, 9), que
    # nao e nem a ordem numerica nem a do grafo. A consulta reordena — e a data
    # do autor, invertida de proposito (rebase), nao decide.
    git = FakeGit()
    git.add_commit("a1", "", "ch9 antigo", datetime.datetime(2026, 3, 1))
    git.add_commit("c1", "a1", "ch100 meio", datetime.datetime(2026, 2, 1))
    git.add_commit("b1", "c1", "ch25 novo", datetime.datetime(2026, 1, 1))
    estado = _estado(
        [
            Atribuicao(chamado="9", marcada="13.34.0", commits=["a1"]),
            Atribuicao(chamado="25", marcada="13.34.0", commits=["b1"]),
            Atribuicao(chamado="100", marcada="13.34.0", commits=["c1"]),
        ]
    )

    assert [c.chamado for c in consultar(_deps(git, estado), "13.34.0")] == [
        "25",
        "100",
        "9",
    ]


def test_chamado_usa_o_commit_mais_novo_que_tem():
    git = FakeGit()
    git.add_commit("a1", "", "ch9 um", datetime.datetime(2026, 1, 1))
    git.add_commit("b1", "a1", "ch25 so", datetime.datetime(2026, 3, 1))
    git.add_commit("a2", "b1", "ch9 dois", datetime.datetime(2026, 2, 1))
    estado = _estado(
        [
            Atribuicao(chamado="9", marcada="13.34.0", commits=["a1", "a2"]),
            Atribuicao(chamado="25", marcada="13.34.0", commits=["b1"]),
        ]
    )

    assert [c.chamado for c in consultar(_deps(git, estado), "13.34.0")] == ["9", "25"]


def test_commit_sem_meta_vai_para_o_fim():
    # Hash ausente no git nao tem posicao no grafo.
    git = FakeGit()
    git.add_commit("b1", "", "ch25 so", datetime.datetime(2026, 3, 1))
    estado = _estado(
        [
            Atribuicao(chamado="9", marcada="13.34.0", commits=["sumido"]),
            Atribuicao(chamado="25", marcada="13.34.0", commits=["b1"]),
        ]
    )

    resultado = consultar(_deps(git, estado), "13.34.0")

    assert [c.chamado for c in resultado] == ["25", "9"]
    assert resultado[1].commits[0].msg == "mensagem indisponível"


def test_commits_do_chamado_saem_na_ordem_do_grafo():
    # O estado guarda os hashes em ordem alfabetica e a data do autor contraria
    # o grafo (rebase, ch257911): nenhuma das duas pode decidir.
    git = FakeGit()
    git.add_commit("z-pai", "", "ch9 pai", datetime.datetime(2026, 5, 1))
    git.add_commit("a-filho", "z-pai", "ch9 filho", datetime.datetime(2026, 1, 1))
    estado = _estado(
        [
            Atribuicao(chamado="9", marcada="13.34.0", commits=["a-filho", "z-pai"]),
        ]
    )

    [chamado] = consultar(_deps(git, estado), "13.34.0")

    assert [c.hash_origem for c in chamado.commits] == ["z-pai", "a-filho"]
