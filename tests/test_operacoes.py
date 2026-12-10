import contextlib
import datetime
import io
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import cast

import pytest
from rich.console import Console

import motor.montagem as montagem
import motor.operacoes as operacoes
from motor.adapters.estado.fake import FakeEstado
from motor.adapters.estado.sqlite import Estado
from motor.domain.types import (
    Atribuicao,
    CommitRef,
    RepoInfo,
    Verificacao,
    VersaoInfo,
    VersionStatus,
)
from motor.engine.atualizar import AtualizarResult, AtualizarStatus
from motor.errors import MotorError
from motor.operacoes import (
    ChamadoIndexado,
    RepoOption,
    ResumoVerificacao,
    VerificacaoGravada,
    VersaoListada,
    VersionOption,
    descobrir_repos,
    descobrir_versoes,
    indice_de_chamados,
    listar,
    resumir,
    verificacao_gravada,
    versoes_gravadas,
)
from motor.ports import GitRepo
from motor.progresso import Progresso, SlotProgresso
from motor.services.versionamento import versionamento_padrao
from tests.config_repos import secao_repo
from tests.fontes_falsas import FonteFixa


def _texto(renderable) -> str:
    console = Console(file=io.StringIO(), record=True, width=120, color_system=None)
    console.print(renderable)
    return console.export_text()


def _checkout(raiz: Path, nome: str) -> Path:
    caminho = raiz / nome
    caminho.mkdir()
    (caminho / ".git").touch()
    return caminho


def _registrar_repo(
    central: Path, nome: str, checkout: Path, topo: str = "", do_repo: str = ""
) -> None:
    central.write_text(topo + secao_repo(nome, checkout, do_repo))


def test_descobrir_repos_vem_da_config(tmp_path, xdg_isolado):
    existente = _checkout(tmp_path, "a")

    opcoes = descobrir_repos({"a": str(existente), "b": "/nao/existe", "c": None})

    assert opcoes == [
        RepoOption(nome="a", caminho=str(existente)),
        RepoOption(nome="b", caminho=None),
        RepoOption(nome="c", caminho=None),
    ]


def test_descobrir_repos_relata_cada_checkout(tmp_path):
    relatos: list[Progresso] = []

    descobrir_repos({"a": None, "b": None}, progresso=relatos.append)

    assert relatos == [
        Progresso("procurando os checkouts", 1, 2),
        Progresso("procurando os checkouts", 2, 2),
    ]


def test_repos_do_ambiente_le_a_config_sem_abrir_sessao(
    tmp_path, monkeypatch, xdg_isolado
):
    checkout = _checkout(tmp_path, "alpha")
    _registrar_repo(xdg_isolado, "alpha", checkout)
    monkeypatch.setattr(
        operacoes,
        "abrir_sessao",
        lambda: pytest.fail("a lista de repos não abre banco"),
    )

    assert operacoes.repos_do_ambiente() == [
        RepoOption(nome="alpha", caminho=str(checkout))
    ]


class GitCatalogoFake:
    def __init__(self):
        self.fetched: list[str] = []

    def fetch(self, remote: str) -> None:
        self.fetched.append(remote)

    def listar_branches(self) -> list[str]:
        return ["13.10.0", "13.9.0", "14.0.0", "main"]

    def listar_tags(self) -> list[str]:
        return ["13.8.0", "13.9.0", "v1"]


def test_descobrir_versoes_faz_fetch_deduplica_ordena_e_marca_liberada():
    git = GitCatalogoFake()

    assert descobrir_versoes(cast(GitRepo, git), versionamento_padrao()) == [
        VersionOption(numero="14.0.0", liberada=False),
        VersionOption(numero="13.10.0", liberada=False),
        VersionOption(numero="13.9.0", liberada=True),
        VersionOption(numero="13.8.0", liberada=True),
    ]
    assert git.fetched == ["origin"]


@pytest.mark.parametrize("piso", ["13.9.0", "13.8.5"])
def test_descobrir_versoes_corta_abaixo_do_piso(piso):
    # O piso fica na lista quando existe; quando não existe, corta do mesmo jeito.
    versionamento = replace(versionamento_padrao(), piso=piso)

    assert descobrir_versoes(cast(GitRepo, GitCatalogoFake()), versionamento) == [
        VersionOption(numero="14.0.0", liberada=False),
        VersionOption(numero="13.10.0", liberada=False),
        VersionOption(numero="13.9.0", liberada=True),
    ]


def test_versoes_do_repo_abre_git_no_checkout(monkeypatch, tmp_path, xdg_isolado):
    checkout = _checkout(tmp_path, "alpha")
    _registrar_repo(xdg_isolado, "alpha", checkout)
    git = GitCatalogoFake()
    caminhos: list[str] = []

    def abrir_git(caminho: str, **_: object) -> GitCatalogoFake:
        caminhos.append(caminho)
        return git

    monkeypatch.setattr(operacoes, "new_git_subprocess", abrir_git)

    resultado = operacoes.versoes_do_repo(
        RepoOption(nome="alpha", caminho=str(checkout))
    )

    assert caminhos == [str(checkout)]
    assert resultado[0] == VersionOption(numero="14.0.0", liberada=False)


def test_versoes_locais_repo_le_refs_sem_fetch(monkeypatch, tmp_path, xdg_isolado):
    checkout = _checkout(tmp_path, "alpha")
    _registrar_repo(xdg_isolado, "alpha", checkout)
    git = GitCatalogoFake()
    monkeypatch.setattr(operacoes, "new_git_subprocess", lambda *_, **__: git)

    locais = operacoes.versoes_locais_repo(
        RepoOption(nome="alpha", caminho=str(checkout))
    )

    # 14.0.0 só tem branch; 13.8.0 só tem tag (liberada).
    assert {"14.0.0", "13.8.0"} <= set(locais)
    assert git.fetched == []


def test_descobrir_versoes_relata_o_fetch():
    """O `fetch` da lista de versoes e a primeira espera longa da TUI: sem
    relato, trocar de repo parece travamento.
    """
    relatos: list[Progresso] = []

    descobrir_versoes(
        cast(GitRepo, GitCatalogoFake()),
        versionamento_padrao(),
        progresso=relatos.append,
    )

    assert [p.fase for p in relatos] == ["buscando refs do origin"]


_FIXA = "tests.fontes_falsas:FonteFixa"


def _sistema_recebido(deps) -> object:
    """O `[tarefas] sistema` que a fonte da config recebeu ao ser carregada."""
    deps.tasks.carregar()
    return FonteFixa.recebidos[-1]["tarefas"]["sistema"]  # type: ignore[index]


def test_verificar_repo_monta_deps_canonica_e_propaga_auditoria(
    tmp_path, monkeypatch, xdg_isolado
):
    checkout = _checkout(tmp_path, "alpha")
    estado = FakeEstado(repos={"alpha": RepoInfo(nome="alpha")})
    capturado: dict[str, object] = {}
    _registrar_repo(
        xdg_isolado,
        "alpha",
        checkout,
        topo=f'[tarefas]\nfonte = "{_FIXA}"\n',
        do_repo="[tarefas]\nsistema = 7\n",
    )
    monkeypatch.setattr(FonteFixa, "recebidos", [])

    def verificar_spy(deps, versao, auditar=False):
        capturado.update(
            repo=deps.repo,
            versao=versao,
            auditar=auditar,
            sistema=_sistema_recebido(deps),
        )
        return VersionStatus(verde=True, estado_integro=True)

    monkeypatch.setattr(operacoes, "abrir_sessao", lambda: contextlib.nullcontext(None))
    monkeypatch.setattr(montagem, "Estado", lambda sessao: estado)
    monkeypatch.setattr(montagem, "new_git_subprocess", lambda caminho, **_: object())
    monkeypatch.setattr(operacoes, "verificar", verificar_spy)

    status = operacoes.verificar_repo(
        RepoOption(nome="alpha", caminho=str(checkout)), "14.0.0", True
    )

    assert capturado == {
        "repo": "alpha",
        "versao": "14.0.0",
        "auditar": True,
        "sistema": 7,
    }
    assert status.verde


def test_atualizar_repo_reutiliza_as_bordas_do_repo(tmp_path, monkeypatch, xdg_isolado):
    checkout = _checkout(tmp_path, "alpha")
    estado = FakeEstado(repos={"alpha": RepoInfo(nome="alpha")})
    capturado: dict[str, object] = {}
    esperado = AtualizarResult(status=AtualizarStatus.DONE)
    _registrar_repo(
        xdg_isolado,
        "alpha",
        checkout,
        topo=f'[tarefas]\nfonte = "{_FIXA}"\n',
        do_repo="[tarefas]\nsistema = 7\n",
    )
    monkeypatch.setattr(FonteFixa, "recebidos", [])

    def atualizar_spy(deps, versao):
        capturado.update(
            repo=deps.repo,
            versao=versao,
            sistema=_sistema_recebido(deps),
        )
        return esperado

    monkeypatch.setattr(operacoes, "abrir_sessao", lambda: contextlib.nullcontext(None))
    monkeypatch.setattr(montagem, "Estado", lambda sessao: estado)
    monkeypatch.setattr(montagem, "new_git_subprocess", lambda caminho, **_: object())
    monkeypatch.setattr(operacoes, "atualizar", atualizar_spy)

    resultado = operacoes.atualizar_repo(
        RepoOption(nome="alpha", caminho=str(checkout)), "14.0.0"
    )

    assert resultado is esperado
    assert capturado == {
        "repo": "alpha",
        "versao": "14.0.0",
        "sistema": 7,
    }


def test_continuar_repo_chama_o_atualizar_continue(tmp_path, monkeypatch, xdg_isolado):
    checkout = _checkout(tmp_path, "alpha")
    estado = FakeEstado(repos={"alpha": RepoInfo(nome="alpha")})
    capturado: dict[str, object] = {}
    esperado = AtualizarResult(status=AtualizarStatus.DONE)

    def continue_spy(deps, versao, *, allow_empty=False):
        capturado.update(repo=deps.repo, versao=versao, allow_empty=allow_empty)
        return esperado

    monkeypatch.setattr(operacoes, "abrir_sessao", lambda: contextlib.nullcontext(None))
    monkeypatch.setattr(montagem, "Estado", lambda sessao: estado)
    monkeypatch.setattr(montagem, "new_git_subprocess", lambda caminho, **_: object())
    _registrar_repo(
        xdg_isolado, "alpha", checkout, topo=f'[tarefas]\nfonte = "{_FIXA}"\n'
    )
    monkeypatch.setattr(operacoes, "atualizar_continue", continue_spy)

    resultado = operacoes.continuar_repo(
        RepoOption(nome="alpha", caminho=str(checkout)), "14.0.0", allow_empty=True
    )

    assert resultado is esperado
    assert capturado == {"repo": "alpha", "versao": "14.0.0", "allow_empty": True}, (
        "o allow_empty do botao 'Registrar vazio' tem de chegar ao engine"
    )


def test_abortar_repo_chama_o_atualizar_abort(tmp_path, monkeypatch, xdg_isolado):
    checkout = _checkout(tmp_path, "alpha")
    estado = FakeEstado(repos={"alpha": RepoInfo(nome="alpha")})
    capturado: dict[str, object] = {}

    def abort_spy(deps, versao):
        capturado.update(repo=deps.repo, versao=versao)

    monkeypatch.setattr(operacoes, "abrir_sessao", lambda: contextlib.nullcontext(None))
    monkeypatch.setattr(montagem, "Estado", lambda sessao: estado)
    monkeypatch.setattr(montagem, "new_git_subprocess", lambda caminho, **_: object())
    _registrar_repo(
        xdg_isolado, "alpha", checkout, topo=f'[tarefas]\nfonte = "{_FIXA}"\n'
    )
    monkeypatch.setattr(operacoes, "atualizar_abort", abort_spy)

    operacoes.abortar_repo(RepoOption(nome="alpha", caminho=str(checkout)), "14.0.0")

    assert capturado == {"repo": "alpha", "versao": "14.0.0"}


@pytest.fixture
def xdg_isolado(tmp_path, monkeypatch):
    """Config global isolada; devolve o caminho do config.toml central."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    caminho = tmp_path / "xdg" / "monitor-versoes" / "config.toml"
    caminho.parent.mkdir(parents=True)
    return caminho


def test_repos_do_ambiente_le_o_piso_da_secao(tmp_path, xdg_isolado):
    checkout = _checkout(tmp_path, "alpha")
    _registrar_repo(
        xdg_isolado, "alpha", checkout, do_repo='[versao]\npiso = "14.0.0"\n'
    )

    assert [o.piso_versao for o in operacoes.repos_do_ambiente()] == ["14.0.0"]


def test_secao_invalida_nao_derruba_a_lista(tmp_path, xdg_isolado):
    beta = _checkout(tmp_path, "beta")
    xdg_isolado.write_text(
        secao_repo("alpha", beta, '[versao]\npiso = "abc"\n')
        + secao_repo("beta", beta, '[versao]\npiso = "1.0.0"\n')
        + secao_repo("gamma", tmp_path / "nao-existe")
    )

    opcoes = {o.nome: o for o in operacoes.repos_do_ambiente()}

    assert {n: o.piso_versao for n, o in opcoes.items()} == {
        "alpha": None,
        "beta": "1.0.0",
        "gamma": None,
    }
    assert opcoes["gamma"].caminho is None


def test_runners_com_progresso_liga_cada_runner_ao_relator():
    relatar = SlotProgresso().relatar

    r = operacoes.runners_com_progresso(relatar)

    ligados = [
        (r.carregar_repos, operacoes.repos_do_ambiente),
        (r.carregar_versoes, operacoes.versoes_do_repo),
        (r.executar, operacoes.verificar_repo),
        (r.atualizar_repo, operacoes.atualizar_repo),
        (r.continuar_repo, operacoes.continuar_repo),
        (r.abortar_repo, operacoes.abortar_repo),
        (r.consultar_versao, operacoes.consultar_repo),
        (r.criar_repo, operacoes.criar_repo),
        (r.previa_atualizacao, operacoes.previa_repo),
        (r.listar_orfaos, operacoes.orfaos_repo),
        (r.julgar_orfao, operacoes.julgar_orfao_repo),
        (r.listar_versoes, operacoes.listar_versoes_repo),
    ]
    for runner, alvo in ligados:
        assert isinstance(runner, partial) and runner.func is alvo
        assert runner.keywords == {"progresso": relatar}


QUANDO = datetime.datetime(2026, 11, 17, 9, tzinfo=datetime.UTC)
REPO_ESTADO = "alpha"
LIBERADA = "13.9.0"
ABERTA = "13.10.0"
FORA_DO_ESQUEMA = "release-antiga"


def _commits(quantos: int) -> list[CommitRef]:
    return [CommitRef(hash_origem=f"h{i}") for i in range(quantos)]


def _verificacao(status: VersionStatus) -> Verificacao:
    return Verificacao(tip="t", impressao="i", verificado_em=QUANDO, status=status)


def _estado_com_versoes() -> FakeEstado:
    estado = FakeEstado()
    estado.garantir_repo(REPO_ESTADO)
    estado.registrar_versao(REPO_ESTADO, VersaoInfo(numero=LIBERADA))
    estado.registrar_versao(REPO_ESTADO, VersaoInfo(numero=ABERTA))
    estado.marcar_liberadas(REPO_ESTADO, {LIBERADA: QUANDO})
    return estado


def test_resumir_conta_cada_secao():
    status = VersionStatus(
        verde=False,
        ancestrais=_commits(2),
        faltantes=_commits(3),
        conflitantes=_commits(1),
        suspeitos_conteudo=_commits(1),
        tasks_sem_commits=["c1"],
    )

    assert resumir(_verificacao(status)) == ResumoVerificacao(
        QUANDO, False, 2, 3, 1, 1, 1
    )


def test_versoes_gravadas_seguem_a_ordem_do_esquema():
    estado = _estado_com_versoes()

    assert versoes_gravadas(estado, REPO_ESTADO, versionamento_padrao()) == [
        VersionOption(ABERTA, False),
        VersionOption(LIBERADA, True),
    ]


def test_versoes_gravadas_cortam_abaixo_do_piso():
    estado = _estado_com_versoes()
    versionamento = replace(versionamento_padrao(), piso=ABERTA)

    assert versoes_gravadas(estado, REPO_ESTADO, versionamento) == [
        VersionOption(ABERTA, False)
    ]


def test_versoes_gravadas_ignoram_numero_que_o_esquema_nao_reconhece():
    # Esquema trocado depois de gravar: o número antigo some da lista em vez de derrubá-la.
    estado = _estado_com_versoes()
    estado.registrar_versao(REPO_ESTADO, VersaoInfo(numero=FORA_DO_ESQUEMA))

    assert versoes_gravadas(estado, REPO_ESTADO, versionamento_padrao()) == [
        VersionOption(ABERTA, False),
        VersionOption(LIBERADA, True),
    ]


def test_listar_junta_atualizada_em_e_resumo():
    estado = _estado_com_versoes()
    estado.marcar_atualizada(REPO_ESTADO, LIBERADA, QUANDO)
    status = VersionStatus(verde=True, ancestrais=_commits(1))
    estado.gravar_verificacao(REPO_ESTADO, LIBERADA, _verificacao(status))

    listadas = listar(
        estado,
        REPO_ESTADO,
        [VersionOption(LIBERADA, True), VersionOption(ABERTA, False)],
    )

    assert listadas == [
        VersaoListada(LIBERADA, True, QUANDO, resumir(_verificacao(status))),
        VersaoListada(ABERTA, False, None, None),
    ]


def test_repo_fora_do_estado_lista_sem_resumo():
    estado = FakeEstado()
    opcoes = [VersionOption(ABERTA, False)]

    assert versoes_gravadas(estado, REPO_ESTADO, versionamento_padrao()) == []
    assert listar(estado, REPO_ESTADO, opcoes) == [
        VersaoListada(ABERTA, False, None, None)
    ]


def test_listar_versoes_repo_gravadas_nao_faz_fetch(monkeypatch, tmp_path, xdg_isolado):
    checkout = _checkout(tmp_path, REPO_ESTADO)
    _registrar_repo(xdg_isolado, REPO_ESTADO, checkout)
    monkeypatch.setattr(
        operacoes,
        "new_git_subprocess",
        lambda *_, **__: pytest.fail("modo gravadas não abre o git"),
    )
    with montagem.abrir_sessao() as sessao:
        estado = Estado(sessao=sessao)
        estado.garantir_repo(REPO_ESTADO)
        estado.registrar_versao(REPO_ESTADO, VersaoInfo(numero=ABERTA))

    listadas = operacoes.listar_versoes_repo(
        RepoOption(nome=REPO_ESTADO, caminho=str(checkout)), True
    )

    assert listadas == [VersaoListada(ABERTA, False, None, None)]


class GitComDataDaTag(GitCatalogoFake):
    def listar_tags(self) -> list[str]:
        # 13.7.0: liberada que o estado não conhece e que fica fora dele.
        return [*super().listar_tags(), "13.7.0"]

    def resolve_ref(self, ref: str) -> str:
        return ref

    def commit_meta(self, hash: str) -> CommitRef:
        return CommitRef(hash_origem=hash, commit_date=QUANDO)


def test_listar_versoes_repo_com_fetch_congela_a_liberada(
    monkeypatch, tmp_path, xdg_isolado
):
    """Sem isso a lista gravada mostra como aberta a versão liberada depois do
    último verificar, até o fetch chegar (#289)."""
    checkout = _checkout(tmp_path, REPO_ESTADO)
    _registrar_repo(xdg_isolado, REPO_ESTADO, checkout)
    monkeypatch.setattr(
        operacoes, "new_git_subprocess", lambda *_, **__: GitComDataDaTag()
    )
    ja_gravada = QUANDO - datetime.timedelta(days=30)
    with montagem.abrir_sessao() as sessao:
        estado = Estado(sessao=sessao)
        estado.garantir_repo(REPO_ESTADO)
        # 13.9.0 tem tag e o estado ainda a dá por aberta; 13.8.0 já foi congelada.
        for numero in (LIBERADA, ABERTA, "13.8.0"):
            estado.registrar_versao(REPO_ESTADO, VersaoInfo(numero=numero))
        estado.marcar_liberadas(REPO_ESTADO, {"13.8.0": ja_gravada})
    repo = RepoOption(nome=REPO_ESTADO, caminho=str(checkout))

    operacoes.listar_versoes_repo(repo, False)

    with montagem.abrir_sessao() as sessao:
        datas = {
            v.numero: v.liberada_em for v in Estado(sessao=sessao).versoes(REPO_ESTADO)
        }
    assert datas == {
        LIBERADA: QUANDO,
        ABERTA: None,
        "13.8.0": ja_gravada,
    }
    gravadas = operacoes.listar_versoes_repo(repo, True)
    assert [(v.numero, v.liberada) for v in gravadas] == [
        (ABERTA, False),
        (LIBERADA, True),
        ("13.8.0", True),
    ]


class GitComTagSolta(GitComDataDaTag):
    def resolve_ref(self, ref: str) -> str:
        raise MotorError(f"{ref} não resolve para commit")


def test_listar_versoes_repo_com_fetch_pula_tag_que_nao_resolve(
    monkeypatch, tmp_path, xdg_isolado
):
    """A listagem é leitura: tag solta deixa a versão sem congelar, não derruba a home."""
    checkout = _checkout(tmp_path, REPO_ESTADO)
    _registrar_repo(xdg_isolado, REPO_ESTADO, checkout)
    monkeypatch.setattr(
        operacoes, "new_git_subprocess", lambda *_, **__: GitComTagSolta()
    )
    with montagem.abrir_sessao() as sessao:
        estado = Estado(sessao=sessao)
        estado.garantir_repo(REPO_ESTADO)
        estado.registrar_versao(REPO_ESTADO, VersaoInfo(numero=LIBERADA))
    repo = RepoOption(nome=REPO_ESTADO, caminho=str(checkout))

    operacoes.listar_versoes_repo(repo, False)

    gravadas = operacoes.listar_versoes_repo(repo, True)
    assert [(v.numero, v.liberada) for v in gravadas] == [(LIBERADA, False)]


def test_verificacao_gravada_devolve_o_status():
    estado = _estado_com_versoes()
    status = VersionStatus(verde=True, ancestrais=_commits(1))
    estado.gravar_verificacao(REPO_ESTADO, LIBERADA, _verificacao(status))

    assert verificacao_gravada(estado, REPO_ESTADO, LIBERADA) == VerificacaoGravada(
        QUANDO, status
    )
    assert verificacao_gravada(estado, REPO_ESTADO, ABERTA) is None


def test_verificacao_gravada_de_repo_desconhecido_e_none():
    assert verificacao_gravada(FakeEstado(), REPO_ESTADO, LIBERADA) is None


def test_indice_de_chamados_cobre_os_repos_do_estado():
    estado = _estado_com_versoes()
    estado.substituir_atribuicoes(
        REPO_ESTADO, ABERTA, [Atribuicao(chamado="B-2"), Atribuicao(chamado="A-1")]
    )

    assert indice_de_chamados(estado, [REPO_ESTADO, "fora-do-estado"]) == [
        ChamadoIndexado(REPO_ESTADO, ABERTA, "A-1"),
        ChamadoIndexado(REPO_ESTADO, ABERTA, "B-2"),
    ]
