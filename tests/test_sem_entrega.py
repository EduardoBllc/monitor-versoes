"""Marcar chamado sem commits como "sem entrega" pelo caso de uso."""

from __future__ import annotations

import pytest

from motor.adapters.commitsource.fake import FakeCommitSource
from motor.adapters.estado.fake import FakeEstado
from motor.adapters.git.fake import FakeGit
from motor.adapters.tasksource.fake import FakeTaskSource
from motor.domain.types import (
    Atribuicao,
    CommitRef,
    JulgamentoOrfao,
    RepoInfo,
    VersaoInfo,
)
from motor.engine.deps import Deps
from motor.engine.sem_entrega import (
    ChamadoSemCommits,
    desmarcar_sem_entrega,
    listar_sem_entrega,
    marcar_sem_entrega,
)
from motor.errors import ErroDeEntrada, NaoEncontrado
from tests.fontes_falsas import REFERENCIA_CH
from tests.versionamento import ESCALONADO_COMPOSTA

VERSAO = "13.34.0"
OUTRA = "13.35.0"


def _estado() -> FakeEstado:
    estado = FakeEstado(repos={"r": RepoInfo(nome="r")})
    for numero in (VERSAO, OUTRA):
        estado.registrar_versao(
            "r", VersaoInfo(numero=numero, base_ref="13.33.0", base_commit="base")
        )
    estado.substituir_atribuicoes(
        "r",
        VERSAO,
        [
            Atribuicao(chamado="100", estado="aplicado", commits=["a1"]),
            Atribuicao(chamado="200"),
            Atribuicao(chamado="300"),
        ],
    )
    return estado


def _deps(
    estado: FakeEstado,
    fonte: FakeCommitSource | None = None,
    git: FakeGit | None = None,
) -> Deps:
    return Deps(
        versionamento=ESCALONADO_COMPOSTA,
        git=git or FakeGit(),
        tasks=FakeTaskSource(),
        estado=estado,
        repo="r",
        commit_source=fonte or FakeCommitSource(),
        referencia=lambda: REFERENCIA_CH,
    )


def test_listar_traz_so_os_chamados_sem_commit_com_o_motivo_da_marca():
    estado = _estado()
    estado.marcar_sem_entrega("r", "300", "resolvido no 200")

    assert listar_sem_entrega(_deps(estado), VERSAO) == [
        ChamadoSemCommits("200", None),
        ChamadoSemCommits("300", "resolvido no 200"),
    ]


def test_marcar_grava_o_motivo_aparado_e_busca_o_origin():
    estado = _estado()
    git = FakeGit()

    marcar_sem_entrega(_deps(estado, git=git), VERSAO, "200", "  resolvido no 300 ")

    assert estado.sem_entrega("r") == {"200": "resolvido no 300"}
    assert git.fetched == ["origin"]


def test_marcar_recusa_motivo_vazio_sem_ir_a_rede():
    git = FakeGit()

    with pytest.raises(ErroDeEntrada, match="motivo"):
        marcar_sem_entrega(_deps(_estado(), git=git), VERSAO, "200", "  ")

    assert git.fetched == []


def test_marcar_recusa_chamado_fora_da_versao():
    with pytest.raises(ErroDeEntrada, match="999"):
        marcar_sem_entrega(_deps(_estado()), VERSAO, "999", "m")


def test_marcar_recusa_chamado_com_commit_no_snapshot():
    estado = _estado()

    with pytest.raises(ErroDeEntrada, match="commit"):
        marcar_sem_entrega(_deps(estado), VERSAO, "100", "m")

    assert estado.sem_entrega("r") == {}


def test_marcar_recusa_chamado_que_ganhou_commit_na_fonte():
    # O snapshot da versao pode estar velho: a fonte e consultada na hora.
    estado = _estado()
    fonte = FakeCommitSource(por_chamado={"200": [CommitRef(hash_origem="b1")]})

    with pytest.raises(ErroDeEntrada, match="commit"):
        marcar_sem_entrega(_deps(estado, fonte), VERSAO, "200", "m")

    assert estado.sem_entrega("r") == {}


def test_marcar_recusa_chamado_com_orfao_julgado_como_dele():
    estado = _estado()
    estado.julgar_orfao("r", JulgamentoOrfao("d1", OUTRA, "200", "era dele"))

    with pytest.raises(ErroDeEntrada, match="commit"):
        marcar_sem_entrega(_deps(estado), VERSAO, "200", "m")

    assert estado.sem_entrega("r") == {}


def test_desmarcar_apaga_a_marca():
    estado = _estado()
    estado.marcar_sem_entrega("r", "200", "m")

    desmarcar_sem_entrega(_deps(estado), VERSAO, "200")

    assert estado.sem_entrega("r") == {}


def test_desmarcar_chamado_nao_marcado_levanta():
    with pytest.raises(NaoEncontrado):
        desmarcar_sem_entrega(_deps(_estado()), VERSAO, "200")
