"""Contrato de EstadoRepo: as MESMAS assercoes contra o fake e o SQLite.

Por que este arquivo existe. `FakeEstado` e o que a suite inteira usa no lugar do
banco. Onde ele e o `Estado` discordam, a suite fica verde num
comportamento que nao existe em producao — e este projeto pagou por isso tres
vezes: o `FakeGit` divergiu do adapter real e escondeu um bug; o fake aceitou
escrever atribuicao em versao nunca registrada onde a FK do banco recusa; e o
fake devolvia ordem de insercao onde o adapter usa ORDER BY.

Antes deste arquivo o contrato existia so como prosa num relatorio de processo, e
as duas implementacoes eram cobertas por duas suites escritas a mao em paralelo —
que e exatamente como a divergencia volta. Aqui cada assercao roda duas vezes: uma
sem banco e uma contra o SQLite de verdade (arquivo em tmp_path).

Ao acrescentar comportamento em `EstadoRepo`, a assercao vem para ca. Teste que
existe so num dos lados nao e contrato, e uma opiniao.
"""

from __future__ import annotations

import datetime
from dataclasses import replace

import pytest
from sqlalchemy import text

from motor.adapters.estado.fake import FakeEstado
from motor.domain.types import (
    Atribuicao,
    CommitRef,
    Exclusion,
    JulgamentoOrfao,
    PrIndex,
    RepoInfo,
    Verificacao,
    VersaoInfo,
    VersionStatus,
)
from motor.errors import NaoEncontrado, RecusaDeInvariante

REPO = "webapp"
QUANDO = datetime.datetime(2026, 1, 15, 10, 30, tzinfo=datetime.UTC)
DEPOIS = datetime.datetime(2026, 6, 1, 8, 0, tzinfo=datetime.UTC)


def _base(numero: str = "13.34.0") -> VersaoInfo:
    return VersaoInfo(
        numero=numero,
        tipo="fechada",
        base_ref="13.33.0",
        base_commit="aaa111",
    )


@pytest.fixture(
    params=[
        "fake",
        "sqlite",
    ]
)
def estado(request):
    """Uma implementacao de EstadoRepo com o repo semeado.

    Semear e a unica coisa que difere: o fake recebe dicts, os bancos recebem
    linhas. Tudo depois disto e identico por contrato.
    """
    if request.param == "fake":
        return FakeEstado(
            repos={REPO: RepoInfo(nome=REPO)},
        )

    from motor.adapters.estado.sqlite import Estado

    sessao = request.getfixturevalue("sessao_sqlite")
    sessao.execute(
        text("insert into repo (nome) values (:n)"),
        {"n": REPO},
    )
    sessao.commit()
    return Estado(sessao=sessao)


# -- garantir repo ------------------------------------------------------------


def test_garantir_repo_cria_no_primeiro_uso(estado):
    estado.garantir_repo("vb2web")

    assert RepoInfo(nome="vb2web") in estado.listar_repos()


def test_garantir_repo_e_idempotente(estado):
    estado.garantir_repo("vb2web")
    estado.garantir_repo("vb2web")

    assert estado.listar_repos().count(RepoInfo(nome="vb2web")) == 1


def test_estado_de_repo_garantido_e_gravavel(estado):
    estado.garantir_repo("x")

    estado.registrar_versao("x", _base())


def test_listar_repos_devolve_em_ordem(estado):
    estado.garantir_repo("zzz")
    estado.garantir_repo("aaa")

    assert estado.listar_repos() == [
        RepoInfo(nome="aaa"),
        RepoInfo(nome=REPO),
        RepoInfo(nome="zzz"),
    ]


@pytest.mark.parametrize(
    "chamada",
    [
        pytest.param(lambda e: e.versao("outro", "13.34.0"), id="versao"),
        pytest.param(lambda e: e.atribuicoes("outro", "13.34.0"), id="atribuicoes"),
        pytest.param(lambda e: e.exclusoes("outro"), id="exclusoes"),
        pytest.param(lambda e: e.sem_entrega("outro"), id="sem_entrega"),
        pytest.param(
            lambda e: e.marcar_sem_entrega("outro", "123", "m"),
            id="marcar_sem_entrega",
        ),
        pytest.param(
            lambda e: e.desmarcar_sem_entrega("outro", "123"),
            id="desmarcar_sem_entrega",
        ),
        pytest.param(
            lambda e: e.registrar_versao("outro", _base()), id="registrar_versao"
        ),
        pytest.param(
            lambda e: e.marcar_liberadas("outro", {"13.34.0": QUANDO}),
            id="marcar_liberadas",
        ),
        pytest.param(lambda e: e.commits_de_pr("outro", [7]), id="commits_de_pr"),
        pytest.param(lambda e: e.prs_indexadas("outro"), id="prs_indexadas"),
        pytest.param(lambda e: e.marca_varredura("outro", HOST), id="marca_varredura"),
        pytest.param(
            lambda e: e.gravar_varredura("outro", HOST, [], QUANDO),
            id="gravar_varredura",
        ),
        pytest.param(
            lambda e: e.gravar_commits_de_pr("outro", {7: []}),
            id="gravar_commits_de_pr",
        ),
        pytest.param(lambda e: e.julgamentos_orfao("outro"), id="julgamentos_orfao"),
        pytest.param(
            lambda e: e.julgar_orfao(
                "outro", JulgamentoOrfao("abc", "13.34.0", None, "m")
            ),
            id="julgar_orfao",
        ),
    ],
)
def test_repo_desconhecido_levanta_em_todo_metodo(estado, chamada):
    # o fake devolvia None/[]/{} ou gravava versao pendurada num repo
    # inexistente; o banco levanta por causa da FK. Silencio de um lado e erro do
    # outro e como um caminho quebrado passa por verde.
    with pytest.raises(NaoEncontrado):
        chamada(estado)


# -- registro de versao e congelamento ----------------------------------------


def test_versao_nao_registrada_e_none(estado):
    assert estado.versao(REPO, "13.34.0") is None


def test_registrar_versao_e_no_op_total_na_segunda_chamada(estado):
    estado.registrar_versao(REPO, _base())
    estado.registrar_versao(
        REPO,
        VersaoInfo(
            numero="13.34.0",
            tipo="cliente",
            base_ref="OUTRA",
            base_commit="bbb222",
        ),
    )

    info = estado.versao(REPO, "13.34.0")
    # nenhum campo cede, nao so o base_commit: a base e o ponto onde a branch foi
    # cortada. Recomputar faria a base de uma X.0.0 seguir o tip do master e o
    # oraculo de presenca passaria a considerar presente tudo que entrou depois.
    assert (info.tipo, info.base_ref, info.base_commit) == (
        "fechada",
        "13.33.0",
        "aaa111",
    )


def test_regravar_base_troca_a_base_e_preserva_o_resto(estado):
    estado.registrar_versao(REPO, _base())
    estado.marcar_atualizada(REPO, "13.34.0", QUANDO)
    antes = estado.versao(REPO, "13.34.0")

    estado.regravar_base(REPO, "13.34.0", "master", "bbb222")

    assert estado.versao(REPO, "13.34.0") == replace(
        antes, base_ref="master", base_commit="bbb222"
    )


def test_regravar_base_de_versao_ausente_recusa(estado):
    with pytest.raises(NaoEncontrado):
        estado.regravar_base(REPO, "13.34.0", "master", "bbb222")


@pytest.mark.parametrize("tipo", [None, "beta", "ajustada"])
def test_tipo_da_versao_e_rotulo_livre(estado, tipo):
    estado.registrar_versao(REPO, replace(_base(), tipo=tipo))

    info = estado.versao(REPO, "13.34.0")
    assert info is not None
    assert info.tipo == tipo


def test_marcar_liberadas_ignora_versao_que_nao_esta_no_estado(estado):
    estado.marcar_liberadas(REPO, {"99.0.0": QUANDO})  # nao levanta
    assert estado.versao(REPO, "99.0.0") is None


def test_marcar_liberadas_nao_reescreve_data_ja_gravada(estado):
    estado.registrar_versao(REPO, _base())
    estado.marcar_liberadas(REPO, {"13.34.0": QUANDO})
    estado.marcar_liberadas(REPO, {"13.34.0": DEPOIS})

    # a primeira data vence: e a data do commit apontado pela tag, nao a do run
    assert estado.versao(REPO, "13.34.0").liberada_em == QUANDO


def test_liberada_em_sempre_volta_com_fuso(estado):
    """A coluna e `DataComFuso`, entao o adapter devolve com fuso mesmo recebendo
    uma data naive. O fake guardava o que recebeu.

    Passou a importar: a distribuicao (docs/decisoes/005-alvo-distribuicao-entre-versoes.md)
    compara essa data com a data de um
    commit, que sempre tem fuso (`%cI`). Fake permissivo aqui e um TypeError de
    comparacao mista que so aparece em producao — o mesmo motivo pelo qual
    `FakeGit.add_commit` ja normaliza naive para UTC.
    """
    estado.registrar_versao(REPO, _base())
    estado.marcar_liberadas(REPO, {"13.34.0": datetime.datetime(2026, 1, 15, 10, 30)})

    info = estado.versao(REPO, "13.34.0")
    assert info is not None and info.liberada_em is not None
    assert info.liberada_em.tzinfo is not None


# -- atribuicoes --------------------------------------------------------------


def test_substituir_atribuicoes_recusa_versao_nao_registrada(estado):
    # no SQLite seria violacao de FK; o fake tem de recusar igual
    with pytest.raises(NaoEncontrado):
        estado.substituir_atribuicoes(REPO, "13.34.0", [Atribuicao(chamado="1")])


def test_substituir_atribuicoes_recusa_versao_liberada(estado):
    estado.registrar_versao(REPO, _base())
    estado.substituir_atribuicoes(REPO, "13.34.0", [Atribuicao(chamado="123456")])
    estado.marcar_liberadas(REPO, {"13.34.0": QUANDO})

    with pytest.raises(RecusaDeInvariante):
        estado.substituir_atribuicoes(REPO, "13.34.0", [Atribuicao(chamado="999")])

    assert [a.chamado for a in estado.atribuicoes(REPO, "13.34.0")] == ["123456"]


def test_substituir_atribuicoes_recusa_liberada_mesmo_com_snapshot_vazio(estado):
    # o caso que a trigger do banco NAO pega: zero delete, zero insert, commit
    # limpo. A recusa tem de ser invariante, nao subproduto de linha tocada.
    estado.registrar_versao(REPO, _base())
    estado.marcar_liberadas(REPO, {"13.34.0": QUANDO})

    with pytest.raises(RecusaDeInvariante):
        estado.substituir_atribuicoes(REPO, "13.34.0", [])


def test_substituir_atribuicoes_troca_o_conjunto_nao_soma(estado):
    estado.registrar_versao(REPO, _base())
    estado.substituir_atribuicoes(REPO, "13.34.0", [Atribuicao(chamado="111")])
    estado.substituir_atribuicoes(REPO, "13.34.0", [Atribuicao(chamado="222")])

    assert [a.chamado for a in estado.atribuicoes(REPO, "13.34.0")] == ["222"]


def test_atribuicoes_ordenadas_por_chamado_e_por_hash(estado):
    estado.registrar_versao(REPO, _base())
    estado.substituir_atribuicoes(
        REPO,
        "13.34.0",
        [
            Atribuicao(chamado="222", commits=["zzz", "aaa"]),
            Atribuicao(chamado="111", commits=["mmm"]),
        ],
    )

    lidas = estado.atribuicoes(REPO, "13.34.0")
    # ordem determinista nas DUAS dimensoes. O fake era dict e devolvia ordem de
    # insercao por acidente, o que mascararia um ORDER BY faltando no adapter.
    assert [a.chamado for a in lidas] == ["111", "222"]
    assert lidas[1].commits == ["aaa", "zzz"]


def test_atribuicoes_devolve_copia_nao_referencia_viva(estado):
    estado.registrar_versao(REPO, _base())
    estado.substituir_atribuicoes(
        REPO, "13.34.0", [Atribuicao(chamado="111", commits=["aaa"])]
    )

    estado.atribuicoes(REPO, "13.34.0")[0].commits.append("INVADIDO")

    # `commits` e list mutavel dentro de dataclass frozen: sem copia, o chamador
    # corrompe o estado. O adapter materializa linha nova a cada query.
    assert estado.atribuicoes(REPO, "13.34.0")[0].commits == ["aaa"]


def test_atribuicoes_de_versao_sem_nada_e_lista_vazia(estado):
    estado.registrar_versao(REPO, _base())
    assert estado.atribuicoes(REPO, "13.34.0") == []


# -- julgamento humano ---------------------------------------------------------


def test_exclusoes_e_sem_entrega_comecam_vazias(estado):
    # O contrato aqui e que ler um repo sem julgamento nao levanta nem inventa
    # linha.
    assert estado.exclusoes(REPO) == []
    assert estado.sem_entrega(REPO) == {}


def test_marcar_sem_entrega_grava_e_rele_em_ordem(estado):
    estado.marcar_sem_entrega(REPO, "456", "resolvido no 400")
    estado.marcar_sem_entrega(REPO, "123", "duplicado")

    assert list(estado.sem_entrega(REPO).items()) == [
        ("123", "duplicado"),
        ("456", "resolvido no 400"),
    ]


def test_marcar_sem_entrega_de_novo_substitui_o_motivo(estado):
    estado.marcar_sem_entrega(REPO, "123", "primeiro")
    estado.marcar_sem_entrega(REPO, "123", "segundo")

    assert estado.sem_entrega(REPO) == {"123": "segundo"}


def test_desmarcar_sem_entrega_apaga_so_o_chamado(estado):
    estado.marcar_sem_entrega(REPO, "123", "m")
    estado.marcar_sem_entrega(REPO, "456", "m")

    estado.desmarcar_sem_entrega(REPO, "123")

    assert estado.sem_entrega(REPO) == {"456": "m"}


def test_desmarcar_sem_entrega_nao_marcado_levanta(estado):
    with pytest.raises(NaoEncontrado):
        estado.desmarcar_sem_entrega(REPO, "123")


# -- cache de commits por PR ---------------------------------------------------


def _cr(hash_origem: str, parent: str = "p0", quando: int = 1) -> CommitRef:
    return CommitRef(
        hash_origem=hash_origem,
        parent=parent,
        commit_date=datetime.datetime(2026, 3, quando, tzinfo=datetime.UTC),
        msg=f"msg {hash_origem}",
    )


def test_commits_de_pr_nunca_gravada_nao_aparece(estado):
    # ausencia da chave e o unico sinal de "nunca consultei esta PR": e ela que
    # manda a fonte bater na API. Devolver lista vazia seria dizer "PR sem
    # commit", e a PR nova nunca mais seria buscada.
    assert estado.commits_de_pr(REPO, [7]) == {}


def test_gravar_commits_de_pr_e_relidos(estado):
    estado.gravar_commits_de_pr(REPO, {7: [_cr("aaa")]})
    assert estado.commits_de_pr(REPO, [7]) == {7: [_cr("aaa")]}


def test_commits_de_pr_devolve_so_as_pedidas(estado):
    estado.gravar_commits_de_pr(REPO, {7: [_cr("aaa")], 8: [_cr("bbb")]})
    assert estado.commits_de_pr(REPO, [8]) == {8: [_cr("bbb")]}


def test_commits_de_pr_vem_ordenados_por_data(estado):
    # o adapter real usa ORDER BY; sem ordenar, o fake devolveria ordem de
    # insercao por acidente e a suite ficaria verde num contrato que o banco
    # nao cumpre.
    estado.gravar_commits_de_pr(REPO, {7: [_cr("bbb", quando=9), _cr("aaa", quando=2)]})
    assert [c.hash_origem for c in estado.commits_de_pr(REPO, [7])[7]] == [
        "aaa",
        "bbb",
    ]


def test_gravar_commits_de_pr_e_idempotente(estado):
    # PR mergeada e imutavel, mas nada impede a fonte de regravar a mesma PR
    # (cache vazio por PR so de merge commit, por exemplo). Duplicar linha
    # duplicaria commit no alvo.
    estado.gravar_commits_de_pr(REPO, {7: [_cr("aaa")]})
    estado.gravar_commits_de_pr(REPO, {7: [_cr("aaa")]})
    assert estado.commits_de_pr(REPO, [7]) == {7: [_cr("aaa")]}


def test_cache_de_pr_e_por_repo(estado):
    # pr_id do host e sequencial POR repositorio: sem o repo na chave, a
    # PR 7 de um repo devolveria os commits da PR 7 do outro.
    estado.garantir_repo("outro")
    estado.gravar_commits_de_pr(REPO, {7: [_cr("aaa")]})
    assert estado.commits_de_pr("outro", [7]) == {}


def test_commits_de_pr_sem_pr_pedida_nao_consulta_nada(estado):
    assert estado.commits_de_pr(REPO, []) == {}


# -- indice de PRs e marca da varredura ----------------------------------------

HOST = "a"


def _pr(
    pr_id: int, titulo: str = "ch1 fix", branch: str = "b", dia: int = 1
) -> PrIndex:
    return PrIndex(
        pr_id=pr_id,
        titulo=titulo,
        branch=branch,
        updated_on=datetime.datetime(2026, 4, dia, tzinfo=datetime.UTC),
    )


def test_marca_varredura_de_repo_nunca_varrido_e_none(estado):
    # None e o sinal de "nunca varri": e ele que dispara o backfill completo.
    # Uma data-zero no lugar faria o backfill ser pulado e o indice nascer furado.
    assert estado.marca_varredura(REPO, HOST) is None


def test_gravar_varredura_grava_indice_e_marca(estado):
    estado.gravar_varredura(REPO, HOST, [_pr(7)], QUANDO)
    assert estado.prs_indexadas(REPO) == [_pr(7)]
    assert estado.marca_varredura(REPO, HOST) == QUANDO


def test_prs_indexadas_vem_ordenadas_por_pr_id(estado):
    estado.gravar_varredura(REPO, HOST, [_pr(9), _pr(7)], QUANDO)
    assert [p.pr_id for p in estado.prs_indexadas(REPO)] == [7, 9]


def test_gravar_varredura_faz_upsert_da_pr(estado):
    # PR mergeada nao muda de commits, mas o titulo e editavel e a varredura
    # incremental reentrega quem foi atualizado. Somar linha duplicaria a PR.
    estado.gravar_varredura(REPO, HOST, [_pr(7, titulo="ch1 fix")], QUANDO)
    estado.gravar_varredura(REPO, HOST, [_pr(7, titulo="ch2 outro")], DEPOIS)
    assert [(p.pr_id, p.titulo) for p in estado.prs_indexadas(REPO)] == [
        (7, "ch2 outro")
    ]


def test_gravar_varredura_avanca_a_marca(estado):
    estado.gravar_varredura(REPO, HOST, [_pr(7)], QUANDO)
    estado.gravar_varredura(REPO, HOST, [], DEPOIS)
    assert estado.marca_varredura(REPO, HOST) == DEPOIS


def test_gravar_varredura_sem_pr_nenhuma_ainda_avanca_a_marca(estado):
    # varredura que nao achou nada e varredura bem-sucedida: nao avancar a marca
    # faria a proxima refazer a mesma janela para sempre.
    estado.gravar_varredura(REPO, HOST, [], QUANDO)
    assert estado.marca_varredura(REPO, HOST) == QUANDO


def test_indice_de_pr_e_por_repo(estado):
    estado.garantir_repo("outro")
    estado.gravar_varredura(REPO, HOST, [_pr(7)], QUANDO)
    assert estado.prs_indexadas("outro") == []
    assert estado.marca_varredura("outro", HOST) is None


def test_marca_de_outro_host_e_none(estado):
    # A marca do host antigo faria o novo pedir so o que mudou desde ela e
    # pular o historico inteiro.
    estado.gravar_varredura(REPO, "a", [], QUANDO)
    assert estado.marca_varredura(REPO, "b") is None
    assert estado.marca_varredura(REPO, "a") == QUANDO


def test_trocar_de_host_zera_indice_e_cache(estado):
    # `pr_id` igual em outro host e outra PR: o cache do antigo daria os
    # commits errados ao chamado.
    commit = _cr("h7")
    estado.gravar_varredura(REPO, "a", [_pr(7)], QUANDO)
    estado.gravar_commits_de_pr(REPO, {7: [commit]})
    estado.gravar_varredura(REPO, "b", [_pr(8)], DEPOIS)
    assert estado.prs_indexadas(REPO) == [_pr(8)]
    assert estado.commits_de_pr(REPO, [7]) == {}
    assert estado.marca_varredura(REPO, "b") == DEPOIS


def test_mesmo_host_nao_zera(estado):
    commit = _cr("h7")
    estado.gravar_varredura(REPO, "a", [_pr(7)], QUANDO)
    estado.gravar_commits_de_pr(REPO, {7: [commit]})
    estado.gravar_varredura(REPO, "a", [_pr(8)], DEPOIS)
    assert [p.pr_id for p in estado.prs_indexadas(REPO)] == [7, 8]
    assert estado.commits_de_pr(REPO, [7]) == {7: [commit]}


# -- carimbo da verificacao ---------------------------------------------------

CARIMBO_TIP = "tip111"
CARIMBO_IMPRESSAO = "impressao111"


def _verificacao(**campos) -> Verificacao:
    fuso = datetime.timezone(datetime.timedelta(hours=-3))
    commit = CommitRef(
        hash_origem="abc",
        parent="def",
        chamado="255514",
        commit_date=datetime.datetime(2026, 1, 10, 9, 0, tzinfo=fuso),
        msg="ch255514 corrige",
    )
    status = VersionStatus(
        verde=True,
        tasks_novas=["1"],
        tasks_removidas=["2"],
        estado_integro=True,
        tasks_ambiguas=["3"],
        commits_sumidos=["zzz"],
        faltantes=[commit],
        ancestrais=[commit],
        conflitantes=[commit],
        suspeitos_conteudo=[commit],
        conflito_causado_por={"abc": ["999"]},
        tasks_sem_commits=["4"],
        liberada_em=DEPOIS,
        chamados=["255514"],
    )
    base = {
        "tip": CARIMBO_TIP,
        "impressao": CARIMBO_IMPRESSAO,
        "verificado_em": QUANDO,
        "status": status,
    }
    return Verificacao(**{**base, **campos})


def test_verificacao_ausente_devolve_none(estado):
    estado.registrar_versao(REPO, _base())
    assert estado.verificacao(REPO, "13.34.0") is None


def test_gravar_e_ler_verificacao_devolve_o_mesmo_status(estado):
    estado.registrar_versao(REPO, _base())
    v = _verificacao()

    estado.gravar_verificacao(REPO, "13.34.0", v)

    assert estado.verificacao(REPO, "13.34.0") == v


def test_gravar_verificacao_sobrescreve_a_anterior(estado):
    estado.registrar_versao(REPO, _base())
    estado.gravar_verificacao(REPO, "13.34.0", _verificacao())
    nova = _verificacao(tip="tip222", verificado_em=DEPOIS, status=VersionStatus())

    estado.gravar_verificacao(REPO, "13.34.0", nova)

    assert estado.verificacao(REPO, "13.34.0") == nova


def test_gravar_verificacao_em_versao_nao_registrada_levanta_nao_encontrado(estado):
    with pytest.raises(NaoEncontrado):
        estado.gravar_verificacao(REPO, "13.34.0", _verificacao())


@pytest.mark.parametrize(
    "status_ilegivel",
    ["{nao e json", '{"campo_que_nao_existe": 1}'],
    ids=["json_corrompido", "chave_desconhecida"],
)
def test_verificacao_ilegivel_devolve_none(estado, status_ilegivel):
    if isinstance(estado, FakeEstado):
        pytest.skip("o fake guarda o objeto, nao texto")
    estado.registrar_versao(REPO, _base())
    estado.gravar_verificacao(REPO, "13.34.0", _verificacao())
    estado.sessao.execute(
        text("update verificacao set status = :s"), {"s": status_ilegivel}
    )
    estado.sessao.commit()

    assert estado.verificacao(REPO, "13.34.0") is None


# -- julgamento de orfao -------------------------------------------------------


def test_julgamentos_orfao_comecam_vazios(estado):
    assert estado.julgamentos_orfao(REPO) == []


def test_julgar_orfao_grava_e_rele_nos_dois_sentidos(estado):
    estado.registrar_versao(REPO, _base())
    nenhum = JulgamentoOrfao("bbb", "13.34.0", None, "merge de manutencao")
    pertence = JulgamentoOrfao("aaa", "13.34.0", "123", "faz parte do ch123")
    estado.julgar_orfao(REPO, nenhum)
    estado.julgar_orfao(REPO, pertence)

    assert estado.julgamentos_orfao(REPO) == [pertence, nenhum]


def test_julgar_orfao_de_novo_substitui(estado):
    estado.registrar_versao(REPO, _base())
    estado.julgar_orfao(REPO, JulgamentoOrfao("aaa", "13.34.0", "123", "primeiro"))
    novo = JulgamentoOrfao("aaa", "13.34.0", None, "segundo")
    estado.julgar_orfao(REPO, novo)

    assert estado.julgamentos_orfao(REPO) == [novo]


def test_julgamento_e_por_versao(estado):
    estado.registrar_versao(REPO, _base("13.35.0"))
    estado.registrar_versao(REPO, _base())
    na_35 = JulgamentoOrfao("aaa", "13.35.0", None, "m")
    na_34 = JulgamentoOrfao("aaa", "13.34.0", "123", "m")
    estado.julgar_orfao(REPO, na_35)
    estado.julgar_orfao(REPO, na_34)

    assert estado.julgamentos_orfao(REPO) == [na_34, na_35]


def test_julgar_orfao_recusa_versao_nao_registrada(estado):
    with pytest.raises(NaoEncontrado):
        estado.julgar_orfao(REPO, JulgamentoOrfao("aaa", "13.34.0", None, "m"))


def test_julgar_orfao_aceita_versao_liberada(estado):
    estado.registrar_versao(REPO, _base())
    estado.marcar_liberadas(REPO, {"13.34.0": QUANDO})
    j = JulgamentoOrfao("aaa", "13.34.0", "123", "m")
    estado.julgar_orfao(REPO, j)

    assert estado.julgamentos_orfao(REPO) == [j]


# -- atualizada_em e listagem das versoes -------------------------------------


def test_versao_nasce_sem_atualizada_em(estado):
    estado.registrar_versao(REPO, _base())
    assert estado.versao(REPO, "13.34.0").atualizada_em is None


def test_marcar_atualizada_grava_e_sobrescreve(estado):
    estado.registrar_versao(REPO, _base())
    estado.marcar_atualizada(REPO, "13.34.0", QUANDO)
    estado.marcar_atualizada(REPO, "13.34.0", DEPOIS)
    assert estado.versao(REPO, "13.34.0").atualizada_em == DEPOIS


def test_marcar_atualizada_em_versao_ausente_recusa(estado):
    with pytest.raises(NaoEncontrado):
        estado.marcar_atualizada(REPO, "13.34.0", QUANDO)


def test_registrar_de_novo_preserva_atualizada_em(estado):
    estado.registrar_versao(REPO, _base())
    estado.marcar_atualizada(REPO, "13.34.0", QUANDO)
    estado.registrar_versao(REPO, _base())
    assert estado.versao(REPO, "13.34.0").atualizada_em == QUANDO


def test_versoes_lista_as_do_repo(estado):
    estado.registrar_versao(REPO, _base("13.9.0"))
    estado.registrar_versao(REPO, _base("13.10.0"))
    estado.marcar_liberadas(REPO, {"13.9.0": QUANDO})
    listadas = estado.versoes(REPO)
    assert {v.numero for v in listadas} == {"13.9.0", "13.10.0"}
    assert {v.numero: v.liberada_em for v in listadas}["13.9.0"] == QUANDO


def test_versoes_de_repo_desconhecido_recusa(estado):
    with pytest.raises(NaoEncontrado):
        estado.versoes("outro")


# -- apagar versao -------------------------------------------------------------


def _semear_exclusao(estado, versao_numero: str | None, hash_: str) -> None:
    # A porta so le exclusoes: quem as grava e o operador, no banco.
    if isinstance(estado, FakeEstado):
        estado._exclusoes.setdefault(REPO, []).append(
            Exclusion(hash_, versao_numero, "m")
        )
        return
    estado.sessao.execute(
        text(
            "insert into exclusao (repo_id, hash_origem, versao_numero, motivo) "
            "select id, :h, :v, 'm' from repo where nome = :r"
        ),
        {"h": hash_, "v": versao_numero, "r": REPO},
    )
    estado.sessao.commit()


def _semear_versao(estado, numero: str) -> None:
    estado.registrar_versao(REPO, _base(numero))
    estado.substituir_atribuicoes(
        REPO, numero, [Atribuicao("255514", numero, "aplicado", ["aaa"])]
    )
    estado.gravar_verificacao(REPO, numero, _verificacao())
    estado.julgar_orfao(REPO, JulgamentoOrfao("bbb", numero, None, "m"))
    _semear_exclusao(estado, numero, "ccc")


def test_apagar_versao_leva_so_o_que_e_dela(estado):
    _semear_versao(estado, "13.34.0")
    _semear_versao(estado, "13.35.0")
    _semear_exclusao(estado, None, "ddd")
    estado.marcar_sem_entrega(REPO, "123", "m")

    estado.apagar_versao(REPO, "13.34.0")

    assert [v.numero for v in estado.versoes(REPO)] == ["13.35.0"]
    assert estado.atribuicoes(REPO, "13.34.0") == []
    assert [a.chamado for a in estado.atribuicoes(REPO, "13.35.0")] == ["255514"]
    assert estado.verificacao(REPO, "13.35.0") is not None
    assert [j.versao_numero for j in estado.julgamentos_orfao(REPO)] == ["13.35.0"]
    assert [(e.hash_origem, e.versao_numero) for e in estado.exclusoes(REPO)] == [
        ("ccc", "13.35.0"),
        ("ddd", None),
    ]
    assert estado.sem_entrega(REPO) == {"123": "m"}


def test_versao_apagada_e_registrada_de_novo_comeca_limpa(estado):
    _semear_versao(estado, "13.34.0")
    estado.apagar_versao(REPO, "13.34.0")

    estado.registrar_versao(REPO, replace(_base(), base_commit="bbb222"))

    assert estado.versao(REPO, "13.34.0").base_commit == "bbb222"
    assert estado.atribuicoes(REPO, "13.34.0") == []
    assert estado.verificacao(REPO, "13.34.0") is None
    assert estado.julgamentos_orfao(REPO) == []


def test_apagar_versao_ausente_leva_a_exclusao_que_sobrou(estado):
    _semear_exclusao(estado, "13.34.0", "ccc")

    estado.apagar_versao(REPO, "13.34.0")

    assert estado.exclusoes(REPO) == []


def test_apagar_versao_liberada_recusa_e_preserva_o_snapshot(estado):
    _semear_versao(estado, "13.34.0")
    estado.marcar_liberadas(REPO, {"13.34.0": QUANDO})

    with pytest.raises(RecusaDeInvariante):
        estado.apagar_versao(REPO, "13.34.0")

    assert [a.chamado for a in estado.atribuicoes(REPO, "13.34.0")] == ["255514"]
    assert [e.hash_origem for e in estado.exclusoes(REPO)] == ["ccc"]
