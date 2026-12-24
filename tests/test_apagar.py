"""Testes de apagar versão: `origin` primeiro, depois o clone, depois o estado."""

from __future__ import annotations

import datetime

import pytest

from motor.adapters.commitsource.fake import FakeCommitSource
from motor.adapters.estado.fake import FakeEstado
from motor.adapters.git.fake import FakeGit
from motor.adapters.tasksource.fake import FakeTaskSource
from motor.domain.types import RepoInfo, TipsDaBranch, VersaoInfo
from motor.engine.apagar import apagar, previa_apagar
from motor.engine.criar import criar
from motor.engine.deps import Deps
from motor.errors import MotorError, NaoEncontrado, RecusaDeInvariante
from tests.versionamento import ESCALONADO_COMPOSTA

D = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
VERSAO = "13.7.0"


class _OriginRecusa(FakeGit):
    def apagar_branch_remota(self, remote: str, branch: str, tip: str, /) -> None:
        raise MotorError("protegida no servidor")


class _LocalFalhaUmaVez(FakeGit):
    falhou = False

    def apagar_branch_local(self, branch: str, /) -> None:
        if not self.falhou:
            self.falhou = True
            raise MotorError("arquivo em uso")
        super().apagar_branch_local(branch)


def _git(classe: type[FakeGit] = FakeGit) -> FakeGit:
    g = classe()
    g.add_commit("m0", "", "raiz", D)
    g.set_branch("master", "m0")
    g.remote_refs["master"] = "m0"
    g.set_branch("13.6.0", "m0")
    return g


def _deps(git: FakeGit) -> Deps:
    return Deps(
        versionamento=ESCALONADO_COMPOSTA,
        git=git,
        tasks=FakeTaskSource(chamados={}),
        estado=FakeEstado(repos={"r": RepoInfo(nome="r")}),
        repo="r",
        commit_source=FakeCommitSource(por_chamado={}),
    )


def _com_versao(
    classe: type[FakeGit] = FakeGit, *, publicada: bool = False
) -> tuple[Deps, FakeGit]:
    """A versão como o `criar` a deixa, com o commit do `VERSAO` por cima da base."""
    git = _git(classe)
    git.add_commit("v0", "m0", f"Atualiza VERSAO para {VERSAO}", D)
    git.file_changes["v0"] = frozenset({"VERSAO"})
    git.set_branch(VERSAO, "v0")
    git.use_worktree(VERSAO)
    deps = _deps(git)
    deps.estado.registrar_versao("r", VersaoInfo(numero=VERSAO, base_commit="m0"))
    if publicada:
        git.push_branch("origin", VERSAO)
        git.remote_refs[VERSAO] = "v0"
    return deps, git


def _existe(deps: Deps, git: FakeGit) -> tuple[bool, bool, bool]:
    """(no origin, no clone, no estado)"""
    return (
        VERSAO in git.origin_tips,
        VERSAO in git.listar_branches(),
        deps.estado.versao("r", VERSAO) is not None,
    )


@pytest.mark.parametrize("publicada", [True, False])
def test_apaga_do_origin_do_clone_e_do_estado(publicada):
    deps, git = _com_versao(publicada=publicada)

    apagar(deps, VERSAO, previa_apagar(deps, VERSAO).tips)

    assert _existe(deps, git) == (False, False, False)


def test_depois_de_apagar_o_mesmo_numero_e_criado_do_zero():
    deps, git = _com_versao()
    git.add_commit("m1", "m0", "novo na principal", D)
    git.branches["13.6.0"] = "m1"
    apagar(deps, VERSAO, previa_apagar(deps, VERSAO).tips)

    criar(deps, VERSAO)

    versao = deps.estado.versao("r", VERSAO)
    assert versao is not None and versao.base_commit == "m1"


def test_previa_mostra_o_que_se_perde_e_nao_muda_nada():
    deps, git = _com_versao(publicada=True)
    git.add_commit("h0", "v0", "hotfix direto", D)
    git.branches[VERSAO] = "h0"
    git.add_commit("p0", "m0", "tarefa", D)
    git.conflict_on["p0"] = True
    git.cherry_pick_x("p0")

    previa = previa_apagar(deps, VERSAO)

    assert previa.tips == TipsDaBranch(local="h0", remoto="v0")
    assert previa.pick_aberto
    # O commit do `VERSAO` é do próprio motor: recriar a versão o refaz.
    assert [c.hash_origem for c in previa.proprios] == ["h0"]
    assert previa.exige_numero
    assert _existe(deps, git) == (True, True, True)


def test_commit_do_versao_feito_por_outro_conta_como_proprio():
    deps, git = _com_versao()
    git.add_commit("c0", "v0", f"pipeline. Atualiza VERSAO para {VERSAO}", D)
    git.file_changes["c0"] = frozenset({"VERSAO"})
    git.branches[VERSAO] = "c0"

    assert [c.hash_origem for c in previa_apagar(deps, VERSAO).proprios] == ["c0"]


def test_versao_so_local_e_sem_commit_proprio_dispensa_digitar_o_numero():
    deps, _ = _com_versao()

    assert not previa_apagar(deps, VERSAO).exige_numero


def test_versao_liberada_e_recusada_e_nada_muda():
    deps, git = _com_versao(publicada=True)
    git.tags[VERSAO] = True

    with pytest.raises(RecusaDeInvariante):
        previa_apagar(deps, VERSAO)
    with pytest.raises(RecusaDeInvariante):
        apagar(deps, VERSAO, TipsDaBranch("v0", "v0"))

    assert _existe(deps, git) == (True, True, True)


def test_origin_que_recusa_deixa_tudo_como_estava():
    deps, git = _com_versao(_OriginRecusa, publicada=True)

    with pytest.raises(MotorError):
        apagar(deps, VERSAO, TipsDaBranch("v0", "v0"))

    assert _existe(deps, git) == (True, True, True)


def test_push_depois_da_previa_faz_recusar():
    deps, git = _com_versao(publicada=True)
    previa = previa_apagar(deps, VERSAO)
    git.origin_tips[VERSAO] = "novo"

    with pytest.raises(RecusaDeInvariante):
        apagar(deps, VERSAO, previa.tips)

    assert _existe(deps, git) == (True, True, True)


def test_previa_mostra_o_commit_do_origin_que_a_ref_de_rastreamento_nao_tem():
    deps, git = _com_versao(publicada=True)
    git.add_commit("x0", "v0", "push de outra maquina", D)
    git.origin_tips[VERSAO] = "x0"

    assert [c.hash_origem for c in previa_apagar(deps, VERSAO).proprios] == ["x0"]


def test_commit_do_origin_que_nao_esta_no_clone_barra_a_previa():
    deps, git = _com_versao(publicada=True)
    git.origin_tips[VERSAO] = "ausente"

    with pytest.raises(NaoEncontrado):
        previa_apagar(deps, VERSAO)


def test_commit_local_depois_da_previa_faz_recusar():
    deps, git = _com_versao(publicada=True)
    previa = previa_apagar(deps, VERSAO)
    git.add_commit("h0", "v0", "feito com a confirmacao aberta", D)
    git.branches[VERSAO] = "h0"

    with pytest.raises(RecusaDeInvariante):
        apagar(deps, VERSAO, previa.tips)

    assert _existe(deps, git) == (True, True, True)


def test_publicada_depois_da_previa_faz_recusar():
    deps, git = _com_versao()
    previa = previa_apagar(deps, VERSAO)
    git.push_branch("origin", VERSAO)

    with pytest.raises(RecusaDeInvariante):
        apagar(deps, VERSAO, previa.tips)

    assert _existe(deps, git) == (True, True, True)


def test_repetir_depois_de_parar_no_meio_conclui():
    deps, git = _com_versao(_LocalFalhaUmaVez, publicada=True)
    with pytest.raises(MotorError):
        apagar(deps, VERSAO, previa_apagar(deps, VERSAO).tips)
    assert _existe(deps, git) == (False, True, True)

    apagar(deps, VERSAO, previa_apagar(deps, VERSAO).tips)

    assert _existe(deps, git) == (False, False, False)


def test_apaga_a_versao_que_so_tem_a_branch():
    deps, git = _com_versao()
    deps.estado.apagar_versao("r", VERSAO)

    apagar(deps, VERSAO, previa_apagar(deps, VERSAO).tips)

    assert _existe(deps, git) == (False, False, False)


def test_apaga_a_versao_que_so_tem_o_registro():
    deps, git = _com_versao()
    git.apagar_branch_local(VERSAO)

    apagar(deps, VERSAO, previa_apagar(deps, VERSAO).tips)

    assert _existe(deps, git) == (False, False, False)


def test_ref_velha_de_branch_ja_apagada_no_origin_sai_do_clone():
    git = _git()
    git.remote_refs[VERSAO] = "m0"
    deps = _deps(git)

    apagar(deps, VERSAO, previa_apagar(deps, VERSAO).tips)

    assert VERSAO not in git.listar_branches()


def test_versao_que_nao_existe_em_lugar_nenhum_e_nao_encontrada():
    deps = _deps(_git())

    with pytest.raises(NaoEncontrado):
        previa_apagar(deps, VERSAO)
    with pytest.raises(NaoEncontrado):
        apagar(deps, VERSAO, TipsDaBranch())


def test_branch_em_checkout_fora_do_motor_e_recusada_antes_do_origin():
    deps, git = _com_versao(publicada=True)
    git.presas[VERSAO] = "/projetos/clone"

    with pytest.raises(RecusaDeInvariante, match="/projetos/clone"):
        apagar(deps, VERSAO, TipsDaBranch("v0", "v0"))

    assert _existe(deps, git) == (True, True, True)
