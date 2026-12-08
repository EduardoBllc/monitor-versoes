"""Testes do `atualizar`, agora contra o estado (nao ha mais lock)."""

from __future__ import annotations

import datetime
from dataclasses import dataclass, replace

import pytest

from motor.adapters.commitsource.fake import FakeCommitSource
from motor.adapters.estado.fake import FakeEstado
from motor.adapters.git.fake import FakeGit
from motor.adapters.tasksource.fake import FakeTaskSource
from motor.atribuicoes import Exata
from motor.domain.conflito import Estagios
from motor.domain.types import (
    CommitRef,
    Exclusion,
    JulgamentoOrfao,
    RepoInfo,
    Verificacao,
    VersaoInfo,
    VersionStatus,
)
from motor.engine.atualizar import (
    AtualizarStatus,
    atualizar,
    atualizar_abort,
    atualizar_continue,
    previa_atualizacao,
)
from motor.engine.deps import Deps
from motor.engine.verificar import verificar
from motor.engine.vigencia import VALIDADE_VERIFICACAO, impressao_da_verificacao
from motor.errors import ErroDeEntrada, MotorError, RecusaDeInvariante
from motor.esquemas.semver import Semver
from motor.ports import MergePrediction
from motor.services.versionamento import Versionamento
from tests.fontes_falsas import REFERENCIA_CH
from tests.versionamento import ESCALONADO_COMPOSTA

D = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
OUTRAS_ENTRADAS = "lista|grep"
ARQUIVO_DO_PICK = "a.txt"
VERSAO_DO_PICK = "13.7.0"
CHAMADO_DO_PICK = "255514"
COM_MARCADOR = "a\n<<<<<<< HEAD\nb\n=======\nc\n>>>>>>> a0\n"
D1 = D + datetime.timedelta(minutes=1)
QUANDO = datetime.datetime(2026, 3, 1, 12, tzinfo=datetime.UTC)
DEPOIS = QUANDO + datetime.timedelta(hours=1)

UM = {
    "255514": [
        CommitRef(
            hash_origem="a0",
            parent="m0",
            chamado="255514",
            commit_date=D,
            msg="ch255514 corrige logs",
        )
    ]
}
DOIS = UM | {
    "255515": [
        CommitRef(
            hash_origem="a1",
            parent="a0",
            chamado="255515",
            commit_date=D1,
            msg="ch255515 outra correcao",
        )
    ]
}


class _GitQueTagueiaNoFetch(FakeGit):
    """FakeGit em que a tag da 13.7.0 so existe DEPOIS do fetch, e em que ler
    tag antes de buscar e erro de programacao, nao resultado False.

    Espelha o git de verdade: `fetch` e o unico ponto em que a tag criada em
    outra maquina entra no ref store local. O `listar_tags` explode em vez de
    responder para a ordem ser assertada diretamente — inferir a ordem pela
    mensagem do erro que sobra depois deixaria o pin refem do texto de outro
    modulo.
    """

    def fetch(self, remote: str) -> None:
        super().fetch(remote)
        self.tags["13.7.0"] = True

    def listar_tags(self) -> list[str]:
        if not self.fetched:
            raise AssertionError("listar_tags antes de qualquer fetch")
        return super().listar_tags()


def _git(classe: type[FakeGit] = FakeGit) -> FakeGit:
    """Grafo: m0 e a raiz e a base da 13.7.0; a0 e a1 so existem no master.

    Com as versoes em m0, a0 e a1 sao faltantes de verdade na 13.7.0 — e o que
    permite afirmar que foram cherry-picked, e nao herdados da base.
    """
    g = classe()
    g.add_commit("m0", "", "raiz", D)
    g.add_commit("a0", "m0", "ch255514 corrige logs", D)
    g.add_commit("a1", "a0", "ch255515 outra correcao", D1)
    g.set_branch("master", "a1")
    g.set_branch("origin/master", "a1")
    g.set_branch("13.6.0", "m0")
    g.set_branch("13.7.0", "m0")
    return g


def _estado() -> FakeEstado:
    return FakeEstado(repos={"r": RepoInfo(nome="r")})


def _deps(
    git, estado, chamados: list[str], commits: dict[str, list[CommitRef]]
) -> Deps:
    return Deps(
        versionamento=ESCALONADO_COMPOSTA,
        git=git,
        tasks=FakeTaskSource(chamados={"13.7.0": chamados}),
        estado=estado,
        repo="r",
        commit_source=FakeCommitSource(por_chamado=commits),
        referencia=lambda: REFERENCIA_CH,
    )


def test_atualizar_aplica_tudo():
    g = _git()
    estado = _estado()

    resultado = atualizar(_deps(g, estado, ["255514"], UM), "13.7.0")

    assert resultado.status == AtualizarStatus.DONE, (
        f"status = {resultado.status!r}, quer DONE"
    )
    assert [c.hash_origem for c in resultado.aplicados] == ["a0"]
    assert g.remotes.get("13.7.0") is True, (
        "esperava push apos lote fechar sem conflito"
    )
    assert g.removed_worktrees == ["13.7.0"], (
        "esperava worktree removida apos lote fechar sem conflito"
    )
    assert "13.7.0" in g.branches, (
        "worktree_remove nao pode apagar a branch, so o checkout local"
    )
    # o verificar gravou 'pendente' (a presenca dele e de ANTES dos picks); e o
    # atualizar que regrava 'aplicado' no fim do lote.
    assert [
        (a.chamado, a.estado, a.commits) for a in estado.atribuicoes("r", "13.7.0")
    ] == [("255514", "aplicado", ["a0"])]


def test_atualizar_nao_marca_como_aplicada_tarefa_sem_commit():
    """Chamado marcado no rastreador sem commit nenhum achado nao entregou nada, e
    um lote bem-sucedido a respeito dele nao aplicou coisa alguma. Marcar tudo
    de uma vez como 'aplicado' inventaria entrega para a tarefa que ninguem
    achou.
    """
    g = _git()
    estado = _estado()

    resultado = atualizar(_deps(g, estado, ["255514", "999999"], UM), "13.7.0")

    assert resultado.status == AtualizarStatus.DONE, (
        f"status = {resultado.status!r}, quer DONE"
    )
    assert [(a.chamado, a.estado) for a in estado.atribuicoes("r", "13.7.0")] == [
        ("255514", "aplicado"),
        ("999999", "pendente"),
    ]
    # e o resultado carrega o VersionStatus que o verificar computou: 999999
    # derruba o verde e o lote e empurrado de todo jeito, entao o unico jeito de
    # o operador ficar sabendo e o resultado levar essa secao ate o terminal.
    assert resultado.status_versao is not None
    assert resultado.status_versao.tasks_sem_commits == ["999999"]
    gravada = estado.verificacao("r", "13.7.0")
    assert gravada is not None
    assert not gravada.status.verde, "o lote nao entrega o chamado sem commit"
    assert gravada.status.faltantes == []


def test_atualizar_bloqueia_com_suspeita_de_conteudo():
    """Nao pode cherry-pickar de novo um commit suspeito de ja ter sido
    aplicado manualmente (sem -x) com conteudo divergente - repetiria o
    conflito que o operador ja resolveu na mao. Supervisionado: levanta erro
    em vez de tentar sozinho.
    """
    g = _git()
    g.add_commit("alvo0", "m0", "ch255514 corrige logs", D)  # mesma msg que a0
    g.set_branch("13.7.0", "alvo0")
    g.file_changes["a0"] = frozenset({"a.txt"})
    g.file_changes["alvo0"] = frozenset({"a.txt"})
    estado = _estado()

    with pytest.raises(RecusaDeInvariante):
        atualizar(_deps(g, estado, ["255514"], UM), "13.7.0")

    assert "13.7.0" not in g.remotes, "nao esperava push com suspeita nao resolvida"


def test_atualizar_para_em_conflito():
    g = _git()
    g.conflict_on["a0"] = True
    estado = _estado()

    resultado = atualizar(_deps(g, estado, ["255514"], UM), "13.7.0")

    assert resultado.status == AtualizarStatus.BLOCKED, (
        f"status = {resultado.status!r}, quer BLOCKED"
    )
    assert resultado.blocked_commit == "a0", (
        f"blocked_commit = {resultado.blocked_commit!r}, quer a0"
    )
    assert resultado.worktree
    assert resultado.worktree == g.worktree_atual()
    assert "13.7.0" not in g.remotes, (
        "nao esperava push com lote bloqueado por conflito"
    )
    assert g.removed_worktrees == [], (
        "nao esperava remover a worktree com lote bloqueado - --continue precisa dela"
    )
    assert [a.estado for a in estado.atribuicoes("r", "13.7.0")] == ["pendente"], (
        "lote bloqueado nao pode marcar a atribuicao como aplicada"
    )
    # O retorno BLOCKED tem de carregar o status do verificar, igual ao DONE:
    # e justamente aqui que o operador mais precisa das secoes vermelhas, porque
    # o run parou no meio e ele vai decidir entre --continue e --abortar.
    assert resultado.status_versao is not None, (
        "status_versao ausente no retorno BLOCKED — imprimir_atualizacao nao tem "
        "o que mostrar e o operador decide no escuro"
    )
    assert resultado.status_versao.faltantes, (
        "status_versao do BLOCKED veio vazio; quer o status que o verificar calculou"
    )


@pytest.mark.parametrize("resolvido", [False, True], ids=["em_conflito", "resolvido"])
def test_atualizar_com_pick_aberto_devolve_o_bloqueio_dele(resolvido):
    """O pick aberto sobrevive ao processo que o abriu (o daemon reinicia e esquece
    a pendência): a prévia e o atualizar seguintes não podem quebrar no avanço da
    branch, e o atualizar devolve o mesmo bloqueio sem aplicar nada. Resolvido sem
    o continuar, ele não entra no lote: quem fecha o pick é o continuar."""
    g = _git()
    g.remote_refs["13.7.0"] = "m0"
    g.conflict_on["a0"] = True
    deps = _deps(g, _estado(), ["255514", "255515"], DOIS)
    atualizar(deps, "13.7.0")
    tip = g.branches["13.7.0"]
    if resolvido:
        for caminho in list(g.conflicted_paths()):
            g.resolver(caminho, "resolvido\n")

    previa_atualizacao(deps, "13.7.0")
    resultado = atualizar(deps, "13.7.0")

    assert (resultado.status, resultado.blocked_commit) == (
        AtualizarStatus.BLOCKED,
        "a0",
    )
    assert resultado.arquivos_conflito == g.conflicted_paths()
    assert g.branches["13.7.0"] == tip, "nada pode entrar com o pick aberto"
    assert g.pending_cherry_pick() == ("a0", True)


CULPADO_AUSENTE = CommitRef(hash_origem="c900", msg="feat: ch257056 cria o arquivo")


def _git_com_culpado_ausente(classe: type[FakeGit] = FakeGit) -> FakeGit:
    """`_git()` mais o c900 (ch257056), que nao esta em branch nenhuma da versao."""
    g = _git(classe)
    g.add_commit("c900", "m0", CULPADO_AUSENTE.msg, D)
    return g


def _culpar(g: FakeGit, commit: str, culpado: CommitRef) -> None:
    # O arquivo e o que o FakeGit devolve no conflito do pick.
    g.culpados_por_linha_por_commit[commit] = {"arquivo-conflito.txt": [culpado]}


def test_atualizar_bloqueio_aponta_o_chamado_culpado_do_commit_travado():
    g = _git_com_culpado_ausente()
    # Sem merge_predictions: a previsao nao pega o conflito, so o pick.
    g.conflict_on["a0"] = True
    _culpar(g, "a0", CULPADO_AUSENTE)

    resultado = atualizar(_deps(g, _estado(), ["255514"], UM), "13.7.0")

    assert (resultado.status, resultado.blocked_commit, resultado.culpados) == (
        AtualizarStatus.BLOCKED,
        "a0",
        ["257056"],
    )


def test_atualizar_atribui_o_commit_travado_que_nao_e_o_conflito_previsto():
    g = _git_com_culpado_ausente()
    # A simulacao para no a0, mas o pick dele sai limpo (como se o rerere o
    # tivesse resolvido) e o lote trava no a1.
    g.merge_predictions["a0"] = MergePrediction(
        conflita=True, arquivos_conflito=["arquivo-conflito.txt"]
    )
    g.conflict_on["a1"] = True
    _culpar(g, "a1", CULPADO_AUSENTE)

    resultado = atualizar(_deps(g, _estado(), ["255514", "255515"], DOIS), "13.7.0")

    assert (resultado.blocked_commit, resultado.culpados) == ("a1", ["257056"])
    assert resultado.status_versao is not None
    assert "a1" not in resultado.status_versao.conflito_causado_por, (
        "o culpado do a1 tem de vir do bloqueio, nao da simulacao"
    )


def test_atualizar_continue_atribui_o_commit_em_que_trava_de_novo():
    g = _git_com_culpado_ausente()
    g.conflict_on["a0"] = True
    g.conflict_on["a1"] = True
    _culpar(g, "a1", CULPADO_AUSENTE)
    deps = _deps(g, _estado(), ["255514", "255515"], DOIS)
    assert atualizar(deps, "13.7.0").blocked_commit == "a0"

    resultado = atualizar_continue(deps, "13.7.0")

    assert (resultado.status, resultado.blocked_commit, resultado.culpados) == (
        AtualizarStatus.BLOCKED,
        "a1",
        ["257056"],
    )


def _culpado_aplicado_pelo_lote() -> tuple[FakeGit, FakeEstado]:
    g = _git()
    g.conflict_on["a1"] = True
    _culpar(g, "a1", CommitRef(hash_origem="a0", msg="ch255514 corrige logs"))
    return g, _estado()


def _culpado_ja_no_alvo() -> tuple[FakeGit, FakeEstado]:
    g = _git()
    g.add_commit("p200", "m0", "fix: ch200 ja na versao", D)
    g.set_branch("13.7.0", "p200")
    g.conflict_on["a0"] = True
    _culpar(g, "a0", CommitRef(hash_origem="p200", msg="fix: ch200 ja na versao"))
    estado = _estado()
    # Base fixada em m0: com ela, o p200 so esta no alvo por ser ancestral dele.
    estado.registrar_versao(
        "r",
        VersaoInfo(
            numero="13.7.0",
            tipo="ajustada",
            base_ref="13.6.0",
            base_commit="m0",
        ),
    )
    return g, estado


@pytest.mark.parametrize(
    "cenario",
    [_culpado_aplicado_pelo_lote, _culpado_ja_no_alvo],
    ids=["aplicado_pelo_lote", "ja_no_alvo"],
)
def test_atualizar_bloqueio_nao_culpa_o_que_o_alvo_ja_tem(cenario):
    g, estado = cenario()

    resultado = atualizar(_deps(g, estado, ["255514", "255515"], DOIS), "13.7.0")

    assert resultado.status == AtualizarStatus.BLOCKED
    assert resultado.culpados == []


class _GitSemAtribuicao(FakeGit):
    def culpados_por_linha(
        self, base: str, parent: str, commit: str, arquivos: list[str], /
    ) -> dict[str, list[CommitRef]]:
        raise MotorError("git log -L falhou")


def test_atualizar_bloqueia_mesmo_sem_conseguir_atribuir():
    g = _git_com_culpado_ausente(_GitSemAtribuicao)
    g.conflict_on["a0"] = True

    resultado = atualizar(_deps(g, _estado(), ["255514"], UM), "13.7.0")

    assert (
        resultado.status,
        resultado.blocked_commit,
        resultado.arquivos_conflito,
        resultado.culpados,
    ) == (AtualizarStatus.BLOCKED, "a0", ["arquivo-conflito.txt"], [])


def test_atualizar_abort_remove_worktree():
    g = _git()
    g.conflict_on["a0"] = True
    deps = _deps(g, _estado(), ["255514"], UM)
    atualizar(deps, "13.7.0")

    atualizar_abort(deps, "13.7.0")

    assert g.removed_worktrees == ["13.7.0"], "esperava worktree removida apos abort"
    assert "13.7.0" in g.branches, (
        "worktree_remove nao pode apagar a branch, so o checkout local"
    )


def test_continuar_recusa_marcador_esquecido():
    g = _git()
    g.conflict_on["a0"] = True
    g.estagios_on["a0"] = {
        ARQUIVO_DO_PICK: Estagios(
            "a\n", "a\nb\n", "a\nc\n", COM_MARCADOR, binario=False
        )
    }
    deps = _deps(g, _estado(), [CHAMADO_DO_PICK], UM)
    atualizar(deps, VERSAO_DO_PICK)

    with pytest.raises(ErroDeEntrada):
        atualizar_continue(deps, VERSAO_DO_PICK)
    assert g.pending_cherry_pick() == ("a0", True), "o pick tem de continuar aberto"


def test_continuar_aceita_modify_delete_sem_marcador():
    g = _git()
    g.conflict_on["a0"] = True
    g.estagios_on["a0"] = {
        ARQUIVO_DO_PICK: Estagios("x\n", None, "y\n", "y\n", binario=False)
    }
    deps = _deps(g, _estado(), [CHAMADO_DO_PICK], UM)
    atualizar(deps, VERSAO_DO_PICK)

    assert atualizar_continue(deps, VERSAO_DO_PICK).status == AtualizarStatus.DONE


def test_atualizar_continue_conclui_o_lote():
    g = _git()
    g.conflict_on["a0"] = True
    estado = _estado()
    deps = _deps(g, estado, ["255514"], UM)
    atualizar(deps, "13.7.0")

    resultado = atualizar_continue(deps, "13.7.0")

    assert resultado.status == AtualizarStatus.DONE, (
        f"status = {resultado.status!r}, quer DONE"
    )
    assert [(a.chamado, a.estado) for a in estado.atribuicoes("r", "13.7.0")] == [
        ("255514", "aplicado")
    ]
    assert g.remotes.get("13.7.0") is True, (
        "esperava push apos o lote fechar no continue"
    )


def test_atualizar_continue_preserva_os_commits_do_lote_anterior():
    """Lote de 2 commits em que o SEGUNDO conflita. O primeiro ja foi
    cherry-picked pra branch antes do conflito. O continue nao reconstroi nada
    a mao: o `atualizar` que ele chama passa pelo `verificar`, que reprojeta o
    estado a partir do git de verdade — e os dois chamados voltam aplicados.
    """
    g = _git()
    g.conflict_on["a1"] = True
    estado = _estado()
    deps = _deps(g, estado, ["255514", "255515"], DOIS)

    resultado = atualizar(deps, "13.7.0")
    assert (resultado.status, resultado.blocked_commit) == (
        AtualizarStatus.BLOCKED,
        "a1",
    ), f"resultado inicial = {resultado!r}, quer BLOCKED em a1"

    resultado = atualizar_continue(deps, "13.7.0")

    assert resultado.status == AtualizarStatus.DONE, (
        f"status = {resultado.status!r}, quer DONE"
    )
    assert [
        (a.chamado, a.estado, a.commits) for a in estado.atribuicoes("r", "13.7.0")
    ] == [
        ("255514", "aplicado", ["a0"]),
        ("255515", "aplicado", ["a1"]),
    ], "o commit aplicado antes do conflito nao pode se perder do estado"


def test_atualizar_continue_recusa_versao_com_tag():
    """A versao ganhou tag enquanto o conflito estava aberto.

    O --continue e ponto de entrada do CLI por si (`monitor-versoes atualizar --continue`)
    e commita o pick ANTES de delegar pro atualizar. Sem a recusa aqui, o commit
    entraria na branch de uma versao congelada e so depois o run morreria
    pedindo pra remarcar a tarefa.
    """
    g = _git()
    g.conflict_on["a0"] = True
    estado = _estado()
    deps = _deps(g, estado, ["255514"], UM)
    atualizar(deps, "13.7.0")
    tip = g.branches["13.7.0"]

    g.tags["13.7.0"] = True  # liberada em outra maquina, conflito ainda aberto

    with pytest.raises(RecusaDeInvariante):
        atualizar_continue(deps, "13.7.0")

    assert g.branches["13.7.0"] == tip, (
        "nao pode commitar o pick resolvido numa versao congelada"
    )
    assert g.pending_cherry_pick() == ("a0", True), (
        "o cherry-pick pendente continua intacto para o --abort"
    )
    assert g.removed_worktrees == []


def test_atualizar_recusa_versao_com_tag():
    git = FakeGit(branches={"13.34.0": "b1"}, tags={"13.34.0": True})
    estado = FakeEstado(repos={"r": RepoInfo(nome="r")})
    deps = Deps(
        versionamento=ESCALONADO_COMPOSTA,
        git=git,
        tasks=FakeTaskSource(),
        estado=estado,
        repo="r",
        commit_source=FakeCommitSource(),
    )

    with pytest.raises(RecusaDeInvariante):
        atualizar(deps, "13.34.0")


def test_atualizar_busca_antes_de_ler_a_tag():
    """A 13.7.0 foi liberada em outra maquina: a tag so aparece no fetch.

    Pina a ORDEM, nao so o comportamento: o fake levanta AssertionError se a tag
    for lida antes do fetch, entao a ordem errada quebra o teste na hora, sem
    depender da mensagem do erro que sobraria mais adiante. Com a leitura antes
    da busca, a recusa nao dispararia e o run seguiria mexendo numa versao que
    ja saiu.
    """
    g = _git(classe=_GitQueTagueiaNoFetch)
    estado = _estado()
    estado.registrar_versao(
        "r",
        VersaoInfo(
            numero="13.7.0",
            tipo="ajustada",
            base_ref="13.6.0",
            base_commit="m0",
        ),
    )

    with pytest.raises(RecusaDeInvariante):
        atualizar(_deps(g, estado, ["255514"], UM), "13.7.0")

    assert g.fetched == ["origin"]
    assert g.removed_worktrees == [] and "13.7.0" not in g.remotes, (
        "recusa antes de qualquer efeito no git"
    )


def test_atualizar_preserva_worktree_quando_configurado_para_manter():
    """Com WORKTREES_MANTIDAS > 0 o checkout sobrevive ao lote: o proximo
    comando na mesma versao nao paga `worktree add` de novo."""
    g = _git()
    deps = replace(_deps(g, _estado(), ["255514"], UM), worktrees_mantidas=2)

    resultado = atualizar(deps, "13.7.0")

    assert resultado.status == AtualizarStatus.DONE
    assert g.remotes.get("13.7.0") is True, "o push tem de acontecer do mesmo jeito"
    assert g.removed_worktrees == []


def test_atualizar_abort_preserva_worktree_quando_configurado_para_manter():
    g = _git()
    g.conflict_on["a0"] = True
    deps = replace(_deps(g, _estado(), ["255514"], UM), worktrees_mantidas=2)
    atualizar(deps, "13.7.0")

    atualizar_abort(deps, "13.7.0")

    assert g.removed_worktrees == []


def test_atualizar_registra_pick_vazio_e_segue_o_lote():
    """Pick que nao deixa alteracao nenhuma no alvo.

    Quem disse "isso nao muda nada" foi o git, sem julgamento humano no meio:
    o lote nao para. Entra como commit vazio (com o trailer -x) em vez de
    `--skip` porque o skip deixaria o commit fora do historico e sem trailer, e
    o oraculo de presenca o devolveria como faltante em todo run seguinte.
    """
    g = _git()
    g.vazio_on["a0"] = True
    estado = _estado()

    resultado = atualizar(_deps(g, estado, ["255514", "255515"], DOIS), "13.7.0")

    assert resultado.status == AtualizarStatus.DONE, (
        f"status = {resultado.status!r}, quer DONE"
    )
    assert [c.hash_origem for c in resultado.vazios] == ["a0"]
    assert [c.hash_origem for c in resultado.aplicados] == ["a1"], (
        "o commit vazio nao pode contar como aplicado nem levar o lote junto"
    )
    _, pendente = g.pending_cherry_pick()
    assert not pendente, (
        "pick vazio deixado aberto na worktree trava o proximo commit do lote"
    )
    assert g.remotes.get("13.7.0") is True, "esperava push apos o lote fechar"


def test_atualizar_continue_com_resolucao_vazia_espera_confirmacao():
    """A resolucao do conflito nao deixou alteracao.

    Aqui quem zerou o diff foi uma pessoa, e "resolvi mantendo o alvo" e
    indistinguivel de "resolvi errado e apaguei a alteracao". O commit vazio
    marca o commit como aplicado para sempre no oraculo, entao a decisao volta
    para o operador em vez de o motor assinar por ele.
    """
    g = _git()
    g.conflict_on["a0"] = True
    g.vazio_on["a0"] = True
    estado = _estado()
    deps = _deps(g, estado, ["255514"], UM)
    atualizar(deps, "13.7.0")

    resultado = atualizar_continue(deps, "13.7.0")

    assert resultado.status == AtualizarStatus.VAZIO, (
        f"status = {resultado.status!r}, quer VAZIO"
    )
    assert resultado.blocked_commit == "a0"
    assert resultado.worktree
    assert resultado.worktree == g.worktree_atual()
    _, pendente = g.pending_cherry_pick()
    assert pendente, "o pick tem de seguir aberto: o operador ainda vai decidir"
    assert "13.7.0" not in g.remotes, "nao pode publicar sem a confirmacao"
    assert [a.estado for a in estado.atribuicoes("r", "13.7.0")] == ["pendente"]


def test_atualizar_continue_allow_empty_fecha_como_commit_vazio():
    g = _git()
    g.conflict_on["a0"] = True
    g.vazio_on["a0"] = True
    estado = _estado()
    deps = _deps(g, estado, ["255514"], UM)
    atualizar(deps, "13.7.0")

    resultado = atualizar_continue(deps, "13.7.0", allow_empty=True)

    assert resultado.status == AtualizarStatus.DONE, (
        f"status = {resultado.status!r}, quer DONE"
    )
    assert [c.hash_origem for c in resultado.vazios] == ["a0"], (
        "o commit vazio que o continue registrou nao pode sumir do relatorio - "
        "o `atualizar` que roda depois abre lote novo e nao sabe dele"
    )
    assert [(a.chamado, a.estado) for a in estado.atribuicoes("r", "13.7.0")] == [
        ("255514", "aplicado")
    ]
    assert g.remotes.get("13.7.0") is True, "esperava push apos o lote fechar"


def test_atualizar_aplica_na_ordem_do_grafo_nao_da_data_do_autor():
    """ch257911: a PR 1273 foi rebasada em cima da 1272, mas o rebase preserva a
    data do AUTOR. Por ela, o primeiro commit da 1273 (escrito dias antes) iria
    antes do commit da 1272 de que o rebase o fez depender — e conflita. O lote
    segue o grafo: ancestral antes de descendente, qualquer que seja a data.
    """
    g = FakeGit()
    g.add_commit("m0", "", "raiz", D)
    g.add_commit("p1272", "m0", "ch257911 parametro e tabelas", D1)
    g.add_commit("r1", "p1272", "ch257911 cadastro (rebasado)", D)
    g.add_commit("r2", "r1", "ch257911 controle (rebasado)", D1 + D1.resolution)
    g.set_branch("master", "r2")
    g.set_branch("origin/master", "r2")
    g.set_branch("13.6.0", "m0")
    g.set_branch("13.7.0", "m0")
    commits = {
        "257911": [
            CommitRef(
                hash_origem=c.hash,
                parent=c.parent,
                chamado="257911",
                commit_date=c.date,
                msg=c.msg,
            )
            for c in (g.commits["r1"], g.commits["p1272"], g.commits["r2"])
        ]
    }

    resultado = atualizar(_deps(g, _estado(), ["257911"], commits), "13.7.0")

    assert resultado.status == AtualizarStatus.DONE
    assert [c.hash_origem for c in resultado.aplicados] == ["p1272", "r1", "r2"]


UM_MINUTO = datetime.timedelta(minutes=1)
UM_SEGUNDO = datetime.timedelta(seconds=1)
NENHUMA_VEZ = 0
UMA_VEZ = 1


@dataclass
class _GitContado(FakeGit):
    ordenacoes: int = 0
    predicoes: int = 0
    ancestrais: int = 0

    def predict_merge(self, *args):
        self.predicoes += 1
        return super().predict_merge(*args)

    def is_ancestor(self, *args):
        self.ancestrais += 1
        return super().is_ancestor(*args)

    def ordem_topologica(self, hashes: list[str], /) -> list[str]:
        self.ordenacoes += 1
        return super().ordem_topologica(hashes)


@dataclass
class _TarefasContadas(FakeTaskSource):
    buscas: int = 0

    def fetch(self, versao: str, /) -> list[str]:
        self.buscas += 1
        return super().fetch(versao)


@dataclass
class _CommitsContados(FakeCommitSource):
    buscas: int = 0

    def resolve(self, chamados: list[str], /) -> dict[str, list[CommitRef]]:
        self.buscas += 1
        return super().resolve(chamados)


@dataclass
class _Cenario:
    git: FakeGit
    estado: FakeEstado
    tarefas: _TarefasContadas
    commits: _CommitsContados
    hora: datetime.datetime = D
    entradas: str = ""

    def buscas(self) -> tuple[int, int]:
        """Consultas à fonte de tarefas e à fonte de commits: crescem a cada varredura."""
        return self.tarefas.buscas, self.commits.buscas

    @property
    def deps(self) -> Deps:
        return Deps(
            versionamento=ESCALONADO_COMPOSTA,
            git=self.git,
            tasks=self.tarefas,
            estado=self.estado,
            repo="r",
            commit_source=self.commits,
            agora=lambda: self.hora,
            identidade_das_entradas=lambda: self.entradas,
        )


def _cenario(
    git: FakeGit | None = None, commits: dict[str, list[CommitRef]] = UM
) -> _Cenario:
    return _Cenario(
        git=git or _git(_GitContado),
        estado=_estado(),
        tarefas=_TarefasContadas(chamados={"13.7.0": sorted(commits)}),
        commits=_CommitsContados(por_chamado=commits),
    )


def test_atualizar_reaproveita_verificacao_recente():
    c = _cenario()
    assert isinstance(c.git, _GitContado)
    verificar(c.deps, "13.7.0")
    varredura = c.buscas()
    oraculo = (c.git.predicoes, c.git.ancestrais)
    c.hora = D + UM_MINUTO

    resultado = atualizar(c.deps, "13.7.0")

    assert c.buscas() == varredura, "o atualizar varreu de novo"
    assert (c.git.predicoes, c.git.ancestrais) == oraculo, "rodou o oraculo"
    assert resultado.reaproveitada_de == D
    assert resultado.status == AtualizarStatus.DONE
    assert [x.hash_origem for x in resultado.aplicados] == ["a0"]


def test_atualizar_regrava_o_veredito_com_o_lote_aplicado():
    """O carimbo é o veredito que a web mostra: sem regravar, a versão seguia com
    os faltantes de antes do lote até alguém verificar de novo."""
    c = _cenario()
    verificar(c.deps, "13.7.0")
    c.hora = D + UM_MINUTO

    atualizar(c.deps, "13.7.0")

    gravada = c.estado.verificacao("r", "13.7.0")
    assert gravada is not None
    assert gravada.status.verde, gravada.status
    assert [x.hash_origem for x in gravada.status.ancestrais] == ["a0"]
    assert gravada.verificado_em == c.hora, "o verde vale da hora do lote"


def test_atualizar_verifica_de_novo_apos_cinco_minutos():
    c = _cenario()
    verificar(c.deps, "13.7.0")
    varredura = c.buscas()
    c.hora = D + VALIDADE_VERIFICACAO + UM_SEGUNDO

    resultado = atualizar(c.deps, "13.7.0")

    assert c.buscas() > varredura, "tinha de varrer de novo"
    assert resultado.reaproveitada_de is None


def test_atualizar_verifica_de_novo_se_a_branch_mudou():
    c = _cenario()
    verificar(c.deps, "13.7.0")
    varredura = c.buscas()
    c.git.add_commit("b0", "m0", "ch300000 outro", D)
    c.git.set_branch("13.7.0", "b0")
    c.hora = D + UM_MINUTO

    resultado = atualizar(c.deps, "13.7.0")

    assert c.buscas() > varredura, "tinha de varrer de novo"
    assert resultado.reaproveitada_de is None


def test_atualizar_verifica_de_novo_se_a_exclusao_mudou():
    c = _cenario()
    verificar(c.deps, "13.7.0")
    varredura = c.buscas()
    c.estado._exclusoes["r"] = [
        Exclusion(hash_origem="a0", versao_numero="13.7.0", motivo="revertido")
    ]
    c.hora = D + UM_MINUTO

    resultado = atualizar(c.deps, "13.7.0")

    assert c.buscas() > varredura, "tinha de varrer de novo"
    assert resultado.reaproveitada_de is None
    assert resultado.aplicados == [], "o commit excluido nao pode ser aplicado"


def test_atualizar_verifica_de_novo_se_as_entradas_mudaram():
    """Outra fonte, referencia ou piso e outro pedido do operador, nao o mesmo lote."""
    c = _cenario()
    verificar(c.deps, "13.7.0")
    varredura = c.buscas()
    c.entradas = OUTRAS_ENTRADAS
    c.hora = D + UM_MINUTO

    resultado = atualizar(c.deps, "13.7.0")

    assert c.buscas() > varredura, "tinha de varrer de novo"
    assert resultado.reaproveitada_de is None


def test_atualizar_recusa_tag_nova_mesmo_com_carimbo_vigente():
    """A trava de tag nao usa cache: o carimbo vigente nao dispensa o fetch."""
    c = _cenario(git=_git(classe=_GitQueTagueiaNoFetch))
    c.estado.registrar_versao(
        "r",
        VersaoInfo(
            numero="13.7.0",
            tipo="ajustada",
            base_ref="13.6.0",
            base_commit="m0",
        ),
    )
    c.estado.gravar_verificacao(
        "r",
        "13.7.0",
        Verificacao(
            tip="m0",
            impressao=impressao_da_verificacao(
                [], {}, [], c.deps.identidade_das_entradas()
            ),
            verificado_em=D,
            status=VersionStatus(faltantes=UM["255514"]),
        ),
    )
    c.hora = D + UM_MINUTO

    with pytest.raises(RecusaDeInvariante):
        atualizar(c.deps, "13.7.0")

    assert "13.7.0" not in c.git.remotes


def test_segundo_atualizar_seguido_verifica_de_novo():
    c = _cenario()
    atualizar(c.deps, "13.7.0")
    varredura = c.buscas()
    c.hora = D + UM_MINUTO

    resultado = atualizar(c.deps, "13.7.0")

    assert c.buscas() > varredura, "o tip mudou com os picks; tinha de varrer de novo"
    assert resultado.aplicados == [], "o lote velho nao pode ser reaplicado"


@pytest.mark.parametrize(
    ("com_carimbo", "ordenacoes"),
    [(False, UMA_VEZ), (True, NENHUMA_VEZ)],
    ids=["sem_carimbo", "com_carimbo"],
)
def test_atualizar_faz_um_fetch_um_pull_e_no_maximo_uma_ordenacao(
    com_carimbo, ordenacoes
):
    """Com carimbo a ordem vem dele: o caminho reaproveitado nao reordena."""
    git = _git(_GitContado)
    assert isinstance(git, _GitContado)
    git.remotes["13.7.0"] = True
    git.remote_refs["13.7.0"] = "r0"
    c = _cenario(git=git)
    if com_carimbo:
        verificar(c.deps, "13.7.0")
        c.hora = D + UM_MINUTO
    antes = (len(git.fetched), len(git.pulled), git.ordenacoes)

    atualizar(c.deps, "13.7.0")

    assert (
        len(git.fetched) - antes[0],
        len(git.pulled) - antes[1],
        git.ordenacoes - antes[2],
    ) == (UMA_VEZ, UMA_VEZ, ordenacoes)


def test_previa_e_atualizar_fazem_uma_varredura():
    c = _cenario()
    verificar(c.deps, "13.7.0")
    varredura = c.buscas()
    c.hora = D + UM_MINUTO

    previa = previa_atualizacao(c.deps, "13.7.0")
    assert c.buscas() == varredura, "a previa varreu de novo"
    resultado = atualizar(c.deps, "13.7.0")

    assert c.buscas() == varredura, "o atualizar varreu de novo"
    assert [x.hash_origem for x in previa.faltantes] == ["a0"]
    assert [x.hash_origem for x in resultado.aplicados] == ["a0"]


def _git_semver(tags: dict[str, bool]) -> FakeGit:
    g = FakeGit(tags=tags, tag_commits={t: "m0" for t in tags})
    g.add_commit("m0", "", "raiz", D)
    g.branches.update({"main": "m0", "1.2.0": "m0"})
    return g


def _deps_semver(git: FakeGit, estado: FakeEstado, tag_liberacao: str | None) -> Deps:
    v = Versionamento(esquema=Semver(), politica=Exata(), tag_liberacao=tag_liberacao)
    return replace(_deps(git, estado, [], {}), versionamento=lambda: v)


@pytest.mark.parametrize(
    ("tag", "recusa"), [("v1.2.0", True), ("1.2.0", False)], ids=["v", "homonima"]
)
def test_atualizar_recusa_pela_tag_do_template_da_config(tag, recusa):
    deps = _deps_semver(_git_semver({tag: True}), _estado(), "v{versao}")

    if recusa:
        with pytest.raises(RecusaDeInvariante):
            atualizar(deps, "1.2.0")
    else:
        assert atualizar(deps, "1.2.0").status == AtualizarStatus.DONE


def test_liberada_em_gravada_vence_o_criterio_que_mudou():
    """O criterio mudou e a 1.2.0 nao tem mais tag que a reconheca: a data
    gravada fica, o snapshot continua congelado e a branch nao recebe escrita."""
    data = datetime.datetime(2025, 6, 1, tzinfo=datetime.UTC)
    estado = _estado()
    estado.registrar_versao(
        "r",
        VersaoInfo(numero="1.2.0", tipo="fechada", base_ref="main", base_commit="m0"),
    )
    estado.marcar_liberadas("r", {"1.2.0": data})
    deps = _deps_semver(_git_semver({}), estado, None)

    assert verificar(deps, "1.2.0").liberada_em == data
    with pytest.raises(RecusaDeInvariante):
        atualizar(deps, "1.2.0")
    gravada = estado.versao("r", "1.2.0")
    assert gravada is not None and gravada.liberada_em == data


def test_atualizar_mantem_orfao_julgado_na_atribuicao():
    g = _git()
    g.add_commit("o1", "m0", "ajuste solto", D)
    g.set_branch("13.7.0", "o1")
    estado = _estado()
    estado.registrar_versao(
        "r",
        VersaoInfo(
            numero="13.7.0", tipo="ajustada", base_ref="13.6.0", base_commit="m0"
        ),
    )
    estado.julgar_orfao("r", JulgamentoOrfao("o1", "13.7.0", "255514", "m"))

    resultado = atualizar(_deps(g, estado, ["255514"], UM), "13.7.0")

    assert resultado.status == AtualizarStatus.DONE
    assert [c.hash_origem for c in resultado.aplicados] == ["a0"]
    assert [
        (a.chamado, a.estado, a.commits) for a in estado.atribuicoes("r", "13.7.0")
    ] == [("255514", "aplicado", ["a0", "o1"])]


def _com_agora(deps: Deps, instante: datetime.datetime) -> Deps:
    return replace(deps, agora=lambda: instante)


def _atualizada_em(estado: FakeEstado) -> datetime.datetime | None:
    info = estado.versao("r", VERSAO_DO_PICK)
    assert info is not None
    return info.atualizada_em


def test_lote_que_aplica_grava_atualizada_em():
    estado = _estado()
    deps = _com_agora(_deps(_git(), estado, ["255514"], UM), QUANDO)

    resultado = atualizar(deps, VERSAO_DO_PICK)

    assert resultado.aplicados
    assert _atualizada_em(estado) == QUANDO


def test_lote_sem_nada_a_aplicar_nao_grava():
    estado = _estado()
    deps = _deps(_git(), estado, ["255514"], UM)
    atualizar(_com_agora(deps, QUANDO), VERSAO_DO_PICK)

    resultado = atualizar(_com_agora(deps, DEPOIS), VERSAO_DO_PICK)

    assert resultado.aplicados == []
    assert _atualizada_em(estado) == QUANDO


def test_lote_que_para_em_conflito_nao_grava():
    g = _git()
    g.conflict_on["a0"] = True
    estado = _estado()
    deps = _com_agora(_deps(g, estado, ["255514"], UM), QUANDO)

    resultado = atualizar(deps, VERSAO_DO_PICK)

    assert resultado.status == AtualizarStatus.BLOCKED
    assert _atualizada_em(estado) is None


def test_continue_que_termina_o_lote_grava_atualizada_em():
    g = _git()
    g.conflict_on["a0"] = True
    estado = _estado()
    deps = _com_agora(_deps(g, estado, ["255514"], UM), QUANDO)
    atualizar(deps, VERSAO_DO_PICK)

    resultado = atualizar_continue(deps, VERSAO_DO_PICK)

    assert resultado.status == AtualizarStatus.DONE
    assert _atualizada_em(estado) == QUANDO


def test_registrar_vazio_grava_atualizada_em():
    g = _git()
    g.conflict_on["a0"] = True
    g.vazio_on["a0"] = True
    estado = _estado()
    deps = _com_agora(_deps(g, estado, ["255514"], UM), QUANDO)
    atualizar(deps, VERSAO_DO_PICK)

    atualizar_continue(deps, VERSAO_DO_PICK, allow_empty=True)

    assert _atualizada_em(estado) == QUANDO


def test_vazio_sem_confirmacao_nao_grava():
    g = _git()
    g.conflict_on["a0"] = True
    g.vazio_on["a0"] = True
    estado = _estado()
    deps = _com_agora(_deps(g, estado, ["255514"], UM), QUANDO)
    atualizar(deps, VERSAO_DO_PICK)

    resultado = atualizar_continue(deps, VERSAO_DO_PICK)

    assert resultado.status == AtualizarStatus.VAZIO
    assert _atualizada_em(estado) is None
