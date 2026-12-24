"""Cola entre as telas (TUI, web) e o motor: descoberta, runners e validação."""

from __future__ import annotations

import datetime
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import partial
from typing import Protocol

from sqlalchemy.orm import Session

from motor.adapters.git.subprocess import new_git_subprocess
from motor.config import carregar_config_repo, repos_configurados
from motor.domain.conflito import PropostaDeBloco
from motor.domain.types import (
    JulgamentoOrfao,
    TipsDaBranch,
    Verificacao,
    VersionStatus,
)
from motor.engine.apagar import PreviaApagar, apagar, previa_apagar
from motor.engine.atualizar import (
    AtualizarResult,
    atualizar,
    atualizar_abort,
    atualizar_continue,
    previa_atualizacao,
)
from motor.engine.conflito import (
    ConflitoAberto,
    ConteudoDoConflito,
    ler_arquivo,
    ler_conflito,
    propor_resolucao,
    reabrir_arquivo,
    resolver_arquivo,
)
from motor.engine.consultar import ChamadoConsultado, consultar
from motor.engine.criar import criar
from motor.engine.deps import Deps
from motor.engine.orfaos import OrfaoDaVersao, julgar_orfao, listar_orfaos
from motor.engine.sem_entrega import (
    ChamadoSemCommits,
    desmarcar_sem_entrega,
    listar_sem_entrega,
    marcar_sem_entrega,
)
from motor.engine.verificar import verificar
from motor.errors import ErroDeEntrada, MotorError, NaoEncontrado
from motor.inscricoes import caminho_arquivo, esquecer
from motor.montagem import (
    abrir_estado,
    abrir_sessao,
    montar_deps,
    resolver_versionamento,
)
from motor.ports import EsquemaVersao, EstadoRepo, GitRepo
from motor.progresso import Progresso, RelatorProgresso, silencioso
from motor.services.catalogo import Catalogo
from motor.services.versionamento import Versionamento
from motor.trava import Trava, travar


@dataclass(frozen=True)
class RepoOption:
    nome: str
    caminho: str | None
    # Piso da config do projeto (`[versao] piso`); None = nada cortado.
    piso_versao: str | None = None

    @property
    def disponivel(self) -> bool:
        return self.caminho is not None


def travar_repo(repo: RepoOption) -> Trava | None:
    """Lock do clone do repo (decisão 032); `None` quando não há checkout.

    Repo sem checkout não trava: falha como sempre, dentro do runner.
    """
    if repo.caminho is None:
        return None
    return travar(repo.nome, repo.caminho)


@dataclass(frozen=True)
class Resolucao:
    caminho: str
    conteudo: str | None
    versao_disco: str


@dataclass(frozen=True)
class PedidoProposta:
    caminho: str
    versao_disco: str
    ordens: list[int]


@dataclass(frozen=True)
class VersionOption:
    numero: str
    liberada: bool


@dataclass(frozen=True)
class ResumoVerificacao:
    verificado_em: datetime.datetime
    verde: bool
    presentes: int
    faltantes: int
    conflitantes: int
    suspeitos: int
    sem_commits: int


@dataclass(frozen=True)
class VersaoListada:
    numero: str
    liberada: bool
    atualizada_em: datetime.datetime | None
    verificacao: ResumoVerificacao | None


@dataclass(frozen=True)
class VerificacaoGravada:
    verificado_em: datetime.datetime
    status: VersionStatus


@dataclass(frozen=True)
class ChamadoIndexado:
    repo: str
    versao: str
    chamado: str


RepoLoader = Callable[[], list[RepoOption]]
VersionLoader = Callable[[RepoOption], list[VersionOption]]
VerifyRunner = Callable[[RepoOption, str, bool], VersionStatus]
UpdateRunner = Callable[[RepoOption, str], AtualizarResult]
PreviewRunner = Callable[[RepoOption, str], VersionStatus]
AbortRunner = Callable[[RepoOption, str], None]
CriarRunner = Callable[[RepoOption, str], AtualizarResult]
PreviaApagarRunner = Callable[[RepoOption, str], PreviaApagar]
# (repo, versao, tips da previa confirmada)
ApagarRunner = Callable[[RepoOption, str, TipsDaBranch], None]
VersionamentoLoader = Callable[[RepoOption], Versionamento]
LerConflitoRunner = Callable[[RepoOption, str], ConflitoAberto]
LerArquivoConflitoRunner = Callable[[RepoOption, str, str], ConteudoDoConflito]
ResolverArquivoRunner = Callable[[RepoOption, str, Resolucao], None]
ReabrirArquivoRunner = Callable[[RepoOption, str, str], None]
ProporRunner = Callable[[RepoOption, str, PedidoProposta], list[PropostaDeBloco]]
# (repo, gravadas): gravadas lista só o que o estado conhece, sem fetch.
ListagemRunner = Callable[[RepoOption, bool], list[VersaoListada]]
VersoesLocaisRunner = Callable[[RepoOption], list[str]]

VerificacaoGravadaRunner = Callable[[RepoOption, str], VerificacaoGravada | None]
IndiceChamadosRunner = Callable[[list[RepoOption]], list[ChamadoIndexado]]


class ContinueRunner(Protocol):
    """Como UpdateRunner, mais o `allow_empty` do `atualizar_continue`: e a
    confirmacao do operador de que a resolucao sem alteracao pode entrar como
    commit vazio."""

    def __call__(
        self, repo: RepoOption, versao: str, /, *, allow_empty: bool = False
    ) -> AtualizarResult: ...


ConsultaRunner = Callable[[RepoOption, str], list[ChamadoConsultado]]
OrfaosRunner = Callable[[RepoOption, str], list[OrfaoDaVersao]]
# (repo, versao, hash, chamado ou None para "nenhum", motivo)
JulgarRunner = Callable[[RepoOption, str, str, str | None, str], JulgamentoOrfao]
SemEntregaRunner = Callable[[RepoOption, str], list[ChamadoSemCommits]]
# (repo, versao, chamado, motivo)
MarcarSemEntregaRunner = Callable[[RepoOption, str, str, str], None]
DesmarcarSemEntregaRunner = Callable[[RepoOption, str, str], None]


@dataclass(frozen=True)
class Runners:
    """O que as telas (TUI e daemon web) chamam para falar com o motor. Os
    opcionais ausentes deixam a acao correspondente indisponivel."""

    carregar_repos: RepoLoader
    carregar_versoes: VersionLoader
    executar: VerifyRunner
    atualizar_repo: UpdateRunner | None = None
    continuar_repo: ContinueRunner | None = None
    abortar_repo: AbortRunner | None = None
    consultar_versao: ConsultaRunner | None = None
    criar_repo: CriarRunner | None = None
    previa_atualizacao: PreviewRunner | None = None
    # Sem ele, o versionamento sai da config do repo (`versionamento_do_repo`).
    versionamento_repo: VersionamentoLoader | None = None
    ler_conflito: LerConflitoRunner | None = None
    ler_arquivo_conflito: LerArquivoConflitoRunner | None = None
    resolver_arquivo_conflito: ResolverArquivoRunner | None = None
    reabrir_arquivo_conflito: ReabrirArquivoRunner | None = None
    propor_resolucao: ProporRunner | None = None
    listar_orfaos: OrfaosRunner | None = None
    julgar_orfao: JulgarRunner | None = None
    listar_sem_entrega: SemEntregaRunner | None = None
    marcar_sem_entrega: MarcarSemEntregaRunner | None = None
    desmarcar_sem_entrega: DesmarcarSemEntregaRunner | None = None
    listar_versoes: ListagemRunner | None = None
    verificacao_gravada: VerificacaoGravadaRunner | None = None
    indice_chamados: IndiceChamadosRunner | None = None
    versoes_locais: VersoesLocaisRunner | None = None
    previa_apagar: PreviaApagarRunner | None = None
    apagar_repo: ApagarRunner | None = None


def descobrir_repos(
    repos: Mapping[str, str | None], *, progresso: RelatorProgresso = silencioso
) -> list[RepoOption]:
    opcoes = []
    for indice, (nome, caminho) in enumerate(repos.items(), start=1):
        progresso(Progresso("procurando os checkouts", indice, len(repos)))
        achado = caminho if caminho is not None and os.path.isdir(caminho) else None
        opcoes.append(
            RepoOption(
                nome=nome,
                caminho=achado,
                piso_versao=None if achado is None else _piso_da_config(nome),
            )
        )
    return opcoes


def _piso_da_config(nome: str) -> str | None:
    """Piso da seção do repo; config invalida deixa `None` em vez de derrubar a
    lista (o erro aparece ao operar o repo, pela montagem)."""
    try:
        return resolver_versionamento(carregar_config_repo(nome)).piso
    except ErroDeEntrada:
        return None


def descobrir_versoes(
    git: GitRepo,
    versionamento: Versionamento,
    *,
    progresso: RelatorProgresso = silencioso,
) -> list[VersionOption]:
    return _opcoes(_catalogo_atualizado(git, versionamento, progresso))


def _catalogo_atualizado(
    git: GitRepo, versionamento: Versionamento, progresso: RelatorProgresso
) -> Catalogo:
    progresso(Progresso("buscando refs do origin"))
    git.fetch("origin")
    return Catalogo(git, versionamento)


def _opcoes(catalogo: Catalogo) -> list[VersionOption]:
    liberadas = catalogo.liberadas()
    numeros = _desde_o_piso(catalogo.versionamento, catalogo.existentes())
    return [VersionOption(numero, numero in liberadas) for numero in reversed(numeros)]


def _congelar_liberadas(estado: EstadoRepo, repo: str, catalogo: Catalogo) -> None:
    """Grava `liberada_em` nas versões do estado que o critério já dá por
    liberadas, com a data do repositório, como o `verificar` faz
    (docs/decisoes/011-congelamento-no-banco.md).

    Sem isto, a versão liberada depois do último `verificar` segue aberta na
    lista gravada: ninguém mais a verifica, e o estado nunca se corrige (#289).
    Versão que o estado não conhece fica de fora, como no `verificar`. Tag que
    não resolve (tag anotada solta) só deixa a versão sem congelar: a listagem
    é leitura e não derruba a home por isso; o próximo `verificar` falha alto.
    """
    try:
        abertas = [v.numero for v in estado.versoes(repo) if v.liberada_em is None]
    except NaoEncontrado:
        return
    liberadas = catalogo.liberadas()
    novas: dict[str, datetime.datetime] = {}
    for numero in abertas:
        if numero not in liberadas:
            continue
        try:
            novas[numero] = catalogo.data_liberacao(numero)
        except MotorError:
            continue
    if novas:
        estado.marcar_liberadas(repo, novas)


def _desde_o_piso(versionamento: Versionamento, numeros: list[str]) -> list[str]:
    """Os `numeros` do piso para cima, inclusive, em ordem crescente.

    Abaixo do piso nenhuma tarefa é buscada: a versão não tem o que verificar nem
    atualizar e só poluiria a lista. Compara pela ordem do esquema, como
    `ate_o_alvo`, sem supor o formato do número. Sem piso, nada é cortado.
    """
    ordenar = versionamento.esquema.ordenar
    piso = versionamento.piso
    if piso is None:
        return ordenar(numeros)
    ordem = ordenar(list({*numeros, piso}))
    pedidos = set(numeros)
    return [n for n in ordem[ordem.index(piso) :] if n in pedidos]


def repos_do_ambiente(*, progresso: RelatorProgresso = silencioso) -> list[RepoOption]:
    return descobrir_repos(repos_configurados(), progresso=progresso)


def versionamento_do_repo(repo: RepoOption) -> Versionamento:
    return resolver_versionamento(carregar_config_repo(repo.nome))


def versoes_do_repo(
    repo: RepoOption, *, progresso: RelatorProgresso = silencioso
) -> list[VersionOption]:
    if repo.caminho is None:
        return []
    # Config invalida sobe como a falha de git ao listar versoes: o operador ve
    # o erro ao escolher o repo.
    versionamento = versionamento_do_repo(repo)
    return descobrir_versoes(
        new_git_subprocess(repo.caminho, progresso=progresso),
        versionamento,
        progresso=progresso,
    )


def versoes_locais_repo(
    repo: RepoOption, *, progresso: RelatorProgresso = silencioso
) -> list[str]:
    """As versões que existem nas refs locais (branch ou liberada), sem `git fetch`.

    Exceção à decisão 022: o aviso de versão prevista confere por aqui a cada
    sincronização da origem, e um fetch por versão a deixaria lenta (049).
    """
    if repo.caminho is None:
        return []
    git = new_git_subprocess(repo.caminho, progresso=progresso)
    return Catalogo(git, versionamento_do_repo(repo)).existentes()


def resumir(v: Verificacao) -> ResumoVerificacao:
    s = v.status
    return ResumoVerificacao(
        verificado_em=v.verificado_em,
        verde=s.verde,
        presentes=len(s.ancestrais),
        faltantes=len(s.faltantes),
        conflitantes=len(s.conflitantes),
        suspeitos=len(s.suspeitos_conteudo),
        sem_commits=len(s.tasks_sem_commits),
    )


def versoes_gravadas(
    estado: EstadoRepo, repo: str, versionamento: Versionamento
) -> list[VersionOption]:
    """As versões do estado, da mais nova à mais antiga; [] se o repo nunca foi operado."""
    try:
        infos = {v.numero: v for v in estado.versoes(repo)}
    except NaoEncontrado:
        return []
    # Número que o esquema atual não lê (esquema trocado depois de gravar) sai da
    # lista, como no catálogo, em vez de derrubá-la.
    reconhecidas = [n for n in infos if _reconhecida(versionamento.esquema, n)]
    return [
        VersionOption(numero, infos[numero].liberada_em is not None)
        for numero in reversed(_desde_o_piso(versionamento, reconhecidas))
    ]


def _reconhecida(esquema: EsquemaVersao, numero: str) -> bool:
    try:
        esquema.validar(numero)
    except ErroDeEntrada:
        return False
    return True


def listar(
    estado: EstadoRepo, repo: str, opcoes: list[VersionOption]
) -> list[VersaoListada]:
    try:
        infos = {v.numero: v for v in estado.versoes(repo)}
    except NaoEncontrado:
        infos = {}
    listadas = []
    for opcao in opcoes:
        info = infos.get(opcao.numero)
        verificacao = None if info is None else estado.verificacao(repo, opcao.numero)
        listadas.append(
            VersaoListada(
                opcao.numero,
                opcao.liberada,
                None if info is None else info.atualizada_em,
                None if verificacao is None else resumir(verificacao),
            )
        )
    return listadas


def listar_versoes_repo(
    repo: RepoOption, gravadas: bool, *, progresso: RelatorProgresso = silencioso
) -> list[VersaoListada]:
    if repo.caminho is None:
        return []
    versionamento = versionamento_do_repo(repo)
    if gravadas:
        with abrir_estado() as estado:
            opcoes = versoes_gravadas(estado, repo.nome, versionamento)
            return listar(estado, repo.nome, opcoes)
    git = new_git_subprocess(repo.caminho, progresso=progresso)
    catalogo = _catalogo_atualizado(git, versionamento, progresso)
    with abrir_estado() as estado:
        _congelar_liberadas(estado, repo.nome, catalogo)
        return listar(estado, repo.nome, _opcoes(catalogo))


def verificacao_gravada(
    estado: EstadoRepo, repo: str, versao: str
) -> VerificacaoGravada | None:
    try:
        gravada = estado.verificacao(repo, versao)
    except NaoEncontrado:
        return None
    return (
        None
        if gravada is None
        else VerificacaoGravada(gravada.verificado_em, gravada.status)
    )


def indice_de_chamados(estado: EstadoRepo, repos: list[str]) -> list[ChamadoIndexado]:
    indice = []
    for repo in repos:
        try:
            versoes = estado.versoes(repo)
        except NaoEncontrado:
            continue
        for versao in versoes:
            chamados = {a.chamado for a in estado.atribuicoes(repo, versao.numero)}
            indice += [
                ChamadoIndexado(repo, versao.numero, c) for c in sorted(chamados)
            ]
    return indice


def verificacao_gravada_repo(
    repo: RepoOption, versao: str
) -> VerificacaoGravada | None:
    with abrir_estado() as estado:
        return verificacao_gravada(estado, repo.nome, versao)


def indice_chamados_repo(repos: list[RepoOption]) -> list[ChamadoIndexado]:
    with abrir_estado() as estado:
        return indice_de_chamados(estado, [r.nome for r in repos])


def _deps_do_repo(
    repo: RepoOption, sessao: Session, progresso: RelatorProgresso = silencioso
) -> Deps:
    if repo.caminho is None:
        raise NaoEncontrado("checkout local não encontrado")
    # Sem flags: a fonte de PR e a de tasks sao sempre as da config.
    return montar_deps(repo.nome, sessao, progresso=progresso)


def verificar_repo(
    repo: RepoOption,
    versao: str,
    auditar: bool,
    *,
    progresso: RelatorProgresso = silencioso,
) -> VersionStatus:
    with abrir_sessao() as sessao:
        deps = _deps_do_repo(repo, sessao, progresso)
        return verificar(deps, versao, auditar=auditar)


def atualizar_repo(
    repo: RepoOption, versao: str, *, progresso: RelatorProgresso = silencioso
) -> AtualizarResult:
    with abrir_sessao() as sessao:
        return atualizar(_deps_do_repo(repo, sessao, progresso), versao)


def previa_repo(
    repo: RepoOption, versao: str, *, progresso: RelatorProgresso = silencioso
) -> VersionStatus:
    with abrir_sessao() as sessao:
        return previa_atualizacao(_deps_do_repo(repo, sessao, progresso), versao)


def continuar_repo(
    repo: RepoOption,
    versao: str,
    *,
    allow_empty: bool = False,
    progresso: RelatorProgresso = silencioso,
) -> AtualizarResult:
    with abrir_sessao() as sessao:
        return atualizar_continue(
            _deps_do_repo(repo, sessao, progresso), versao, allow_empty=allow_empty
        )


def abortar_repo(
    repo: RepoOption, versao: str, *, progresso: RelatorProgresso = silencioso
) -> None:
    with abrir_sessao() as sessao:
        atualizar_abort(_deps_do_repo(repo, sessao, progresso), versao)


def ler_conflito_repo(
    repo: RepoOption, versao: str, *, progresso: RelatorProgresso = silencioso
) -> ConflitoAberto:
    with abrir_sessao() as sessao:
        return ler_conflito(_deps_do_repo(repo, sessao, progresso), versao)


def ler_arquivo_conflito_repo(
    repo: RepoOption,
    versao: str,
    caminho: str,
    *,
    progresso: RelatorProgresso = silencioso,
) -> ConteudoDoConflito:
    with abrir_sessao() as sessao:
        return ler_arquivo(_deps_do_repo(repo, sessao, progresso), versao, caminho)


def resolver_arquivo_conflito_repo(
    repo: RepoOption,
    versao: str,
    resolucao: Resolucao,
    *,
    progresso: RelatorProgresso = silencioso,
) -> None:
    with abrir_sessao() as sessao:
        resolver_arquivo(
            _deps_do_repo(repo, sessao, progresso),
            versao,
            resolucao.caminho,
            resolucao.conteudo,
            resolucao.versao_disco,
        )


def reabrir_arquivo_conflito_repo(
    repo: RepoOption,
    versao: str,
    caminho: str,
    *,
    progresso: RelatorProgresso = silencioso,
) -> None:
    with abrir_sessao() as sessao:
        reabrir_arquivo(_deps_do_repo(repo, sessao, progresso), versao, caminho)


def propor_resolucao_repo(
    repo: RepoOption,
    versao: str,
    pedido: PedidoProposta,
    *,
    progresso: RelatorProgresso = silencioso,
) -> list[PropostaDeBloco]:
    with abrir_sessao() as sessao:
        return propor_resolucao(
            _deps_do_repo(repo, sessao, progresso),
            versao,
            pedido.caminho,
            pedido.versao_disco,
            pedido.ordens,
        )


def criar_repo(
    repo: RepoOption, versao: str, *, progresso: RelatorProgresso = silencioso
) -> AtualizarResult:
    with abrir_sessao() as sessao:
        return criar(_deps_do_repo(repo, sessao, progresso), versao)


def apagar_versao(deps: Deps, versao: str, tips: TipsDaBranch) -> None:
    """O `apagar` do engine mais a inscricao, que mora fora do estado (028)."""
    apagar(deps, versao, tips)
    esquecer(caminho_arquivo(), deps.repo, versao)


def resumo_da_previa(p: PreviaApagar) -> list[str]:
    """O que a confirmação mostra na CLI e na TUI, uma linha por item."""
    linhas = [f"Branch no origin: {'sim, publicada' if p.tips.remoto else 'não'}"]
    if p.pick_aberto:
        linhas.append("Cherry-pick aberto: será descartado")
    elif p.alteracoes_pendentes:
        linhas.append("Alterações não commitadas: serão descartadas")
    if not p.proprios:
        return [*linhas, "Só existem nesta versão: nenhum commit"]
    quantos = "1 commit" if len(p.proprios) == 1 else f"{len(p.proprios)} commits"
    return [
        *linhas,
        f"Só existem nesta versão: {quantos}",
        *(f"  {c.hash_origem[:8]} {c.msg.partition('\n')[0]}" for c in p.proprios),
    ]


def previa_apagar_repo(
    repo: RepoOption, versao: str, *, progresso: RelatorProgresso = silencioso
) -> PreviaApagar:
    with abrir_sessao() as sessao:
        return previa_apagar(_deps_do_repo(repo, sessao, progresso), versao)


def apagar_repo(
    repo: RepoOption,
    versao: str,
    tips: TipsDaBranch,
    *,
    progresso: RelatorProgresso = silencioso,
) -> None:
    with abrir_sessao() as sessao:
        apagar_versao(_deps_do_repo(repo, sessao, progresso), versao, tips)


def consultar_repo(
    repo: RepoOption, versao: str, *, progresso: RelatorProgresso = silencioso
) -> list[ChamadoConsultado]:
    with abrir_sessao() as sessao:
        return consultar(_deps_do_repo(repo, sessao, progresso), versao)


def orfaos_repo(
    repo: RepoOption, versao: str, *, progresso: RelatorProgresso = silencioso
) -> list[OrfaoDaVersao]:
    with abrir_sessao() as sessao:
        return listar_orfaos(_deps_do_repo(repo, sessao, progresso), versao)


# Seis parâmetros: os cinco posicionais são a assinatura do JulgarRunner, que a
# TUI e o daemon chamam, e o sexto é o relator que o `partial` amarra.
def julgar_orfao_repo(  # noqa: PLR0913
    repo: RepoOption,
    versao: str,
    hash_: str,
    chamado: str | None,
    motivo: str,
    *,
    progresso: RelatorProgresso = silencioso,
) -> JulgamentoOrfao:
    with abrir_sessao() as sessao:
        return julgar_orfao(
            _deps_do_repo(repo, sessao, progresso), versao, hash_, chamado, motivo
        )


def sem_entrega_repo(
    repo: RepoOption, versao: str, *, progresso: RelatorProgresso = silencioso
) -> list[ChamadoSemCommits]:
    with abrir_sessao() as sessao:
        return listar_sem_entrega(_deps_do_repo(repo, sessao, progresso), versao)


def marcar_sem_entrega_repo(
    repo: RepoOption,
    versao: str,
    chamado: str,
    motivo: str,
    *,
    progresso: RelatorProgresso = silencioso,
) -> None:
    with abrir_sessao() as sessao:
        marcar_sem_entrega(
            _deps_do_repo(repo, sessao, progresso), versao, chamado, motivo
        )


def desmarcar_sem_entrega_repo(
    repo: RepoOption,
    versao: str,
    chamado: str,
    *,
    progresso: RelatorProgresso = silencioso,
) -> None:
    with abrir_sessao() as sessao:
        desmarcar_sem_entrega(_deps_do_repo(repo, sessao, progresso), versao, chamado)


def avaliar_numero(
    versionamento: Versionamento, existentes: list[str], numero: str
) -> tuple[str, str]:
    """(previa, erro) do que esta digitado. Campo vazio nao e erro ainda."""
    numero = numero.strip()
    if not numero:
        return "", ""
    esquema = versionamento.esquema
    try:
        numero = esquema.validar(numero)
        tipo = esquema.tipo(numero)
    except MotorError as erro:
        return "", str(erro)
    if numero in existentes:
        return "", f"versao {numero} ja existe - use Atualizar"
    try:
        base = esquema.base(numero, existentes, versionamento.principal)
    except MotorError as erro:
        return "", str(erro)
    if tipo is None:
        return f"base {base}", ""
    return f"{tipo} · base {base}", ""


def runners_com_progresso(relatar: RelatorProgresso) -> Runners:
    # O relator entra por `partial`, nao na assinatura dos runners que a TUI
    # chama: assim os aliases (VerifyRunner e companhia) e os doubles dos testes
    # seguem com a mesma aridade, e quem injeta runner nao precisa saber que
    # progresso existe.
    return Runners(
        partial(repos_do_ambiente, progresso=relatar),
        partial(versoes_do_repo, progresso=relatar),
        partial(verificar_repo, progresso=relatar),
        partial(atualizar_repo, progresso=relatar),
        partial(continuar_repo, progresso=relatar),
        partial(abortar_repo, progresso=relatar),
        partial(consultar_repo, progresso=relatar),
        partial(criar_repo, progresso=relatar),
        previa_atualizacao=partial(previa_repo, progresso=relatar),
        ler_conflito=partial(ler_conflito_repo, progresso=relatar),
        ler_arquivo_conflito=partial(ler_arquivo_conflito_repo, progresso=relatar),
        resolver_arquivo_conflito=partial(
            resolver_arquivo_conflito_repo, progresso=relatar
        ),
        reabrir_arquivo_conflito=partial(
            reabrir_arquivo_conflito_repo, progresso=relatar
        ),
        propor_resolucao=partial(propor_resolucao_repo, progresso=relatar),
        listar_orfaos=partial(orfaos_repo, progresso=relatar),
        julgar_orfao=partial(julgar_orfao_repo, progresso=relatar),
        listar_sem_entrega=partial(sem_entrega_repo, progresso=relatar),
        marcar_sem_entrega=partial(marcar_sem_entrega_repo, progresso=relatar),
        desmarcar_sem_entrega=partial(desmarcar_sem_entrega_repo, progresso=relatar),
        listar_versoes=partial(listar_versoes_repo, progresso=relatar),
        verificacao_gravada=verificacao_gravada_repo,
        indice_chamados=indice_chamados_repo,
        versoes_locais=partial(versoes_locais_repo, progresso=relatar),
        previa_apagar=partial(previa_apagar_repo, progresso=relatar),
        apagar_repo=partial(apagar_repo, progresso=relatar),
    )
