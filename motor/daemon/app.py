"""API HTTP do daemon: traduz rotas para os `Runners` e roda as operações longas em `Execucoes`."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import nullcontext
from dataclasses import asdict, dataclass, field, replace
from enum import StrEnum
from functools import partial
from http import HTTPStatus
from pathlib import Path

from fastapi import FastAPI, Query, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse

from motor import agendador, previstas
from motor import inscricoes as arquivo
from motor.agendador import remover_agendador_antigo
from motor.config import SECAO_REPOS
from motor.config_edicao import Alteracao, ConfigEditavel, gravar, ler_para_edicao
from motor.daemon import PORTA_PADRAO as PORTA_PADRAO
from motor.daemon.atualizacao import Agendamento, VistaAtualizacao
from motor.daemon.disparo import ligar_disparo, rodada
from motor.daemon.erros import (
    MENSAGEM_INTERNA,
    ConfigOcupada,
    ErroApi,
    TipoErro,
    erro_api,
)
from motor.daemon.execucoes import EstadoExecucao, Execucao, Execucoes, Operacao
from motor.daemon.seguranca import proteger
from motor.diagnostico import Estado, PecaTestavel
from motor.domain.conflito import PropostaDeBloco
from motor.domain.inscricao import UltimaExecucao
from motor.domain.types import JulgamentoOrfao, VersionStatus
from motor.engine.apagar import PreviaApagar
from motor.engine.atualizar import AtualizarResult
from motor.engine.conflito import ConflitoAberto, ConteudoDoConflito
from motor.engine.consultar import ChamadoConsultado
from motor.engine.orfaos import OrfaoDaVersao
from motor.errors import ErroDeEntrada, MotorError, NaoEncontrado, RecusaDeInvariante
from motor.instalacao import PluginInstalado, normalizar, plugins_instalados
from motor.montagem import montar_notificador
from motor.novidades import novidades_para_exibir, texto_aviso
from motor.operacoes import (
    ChamadoIndexado,
    PedidoProposta,
    RepoOption,
    Resolucao,
    Runners,
    VerificacaoGravada,
    VersaoListada,
    VersionamentoLoader,
    avaliar_numero,
    repos_do_ambiente,
    runners_com_progresso,
    travar_repo,
    versionamento_do_repo,
)
from motor.ports import Notificador
from motor.progresso import RelatorProgresso, silencioso
from motor.services.versionamento import Versionamento
from motor.teste_config import testar
from motor.trava import exigir_sem_atualizacao

log = logging.getLogger(__name__)

INTERVALO_EVENTOS_S = 0.1
ATRASO_NAVEGADOR_S = 1.0
PASTA_ESTATICOS = Path(__file__).parent / "static"
MENSAGEM_INDISPONIVEL = "operação indisponível neste ambiente"
TITULO_PREVISTA = "monitor-versoes {repo}"
MENSAGEM_PREVISTA = "Versão {numero} prevista: falta criar"


class EventoSse(StrEnum):
    PROGRESSO = "progresso"
    FIM = "fim"


@dataclass(frozen=True)
class NumeroVersao:
    numero: str


@dataclass(frozen=True)
class PedidoSugestoes:
    existentes: list[str]


@dataclass(frozen=True)
class PedidoAvaliacao:
    numero: str
    existentes: list[str]


@dataclass(frozen=True)
class PedidoVerificacao:
    auditar: bool


@dataclass(frozen=True)
class PedidoContinuar:
    allow_empty: bool


@dataclass(frozen=True)
class PedidoApagar:
    # o da prévia que o operador confirmou
    tip_remoto: str


@dataclass(frozen=True)
class PedidoInscrever:
    repo: str
    versao: str


@dataclass(frozen=True)
class PedidoRemover:
    repo: str
    versao: str


@dataclass(frozen=True)
class PedidoSemEntrega:
    motivo: str


@dataclass(frozen=True)
class PedidoJulgamento:
    # None = "não pertence a chamado nenhum"
    chamado: str | None
    motivo: str


@dataclass(frozen=True)
class PedidoConfig:
    alteracoes: list[Alteracao]
    versao: str


@dataclass(frozen=True)
class PedidoTeste:
    alteracoes: list[Alteracao]
    versao: str
    peca: PecaTestavel
    repo: str | None = None


@dataclass(frozen=True)
class ResultadoTeste:
    estado: Estado
    detalhe: str
    correcao: str


@dataclass(frozen=True)
class PedidoReabertura:
    caminho: str


@dataclass(frozen=True)
class Sugestao:
    numero: str
    tipo: str | None


@dataclass(frozen=True)
class Avaliacao:
    previa: str
    erro: str


@dataclass(frozen=True)
class InscricaoVista:
    repo: str
    versao: str
    intervalo: str
    ultima: UltimaExecucao | None


@dataclass(frozen=True)
class NovidadeVista:
    pacote: str
    atual: str
    nova: str
    comando: str
    texto: str


@dataclass(frozen=True)
class Instalacao:
    plugins: list[PluginInstalado]
    novidades: list[NovidadeVista]


# Rotas síncronas respondem 409 aqui; nas operações longas o erro cai na Execucao
# (FALHOU), porque só nelas existe uma execução para carregá-lo.
def _exigir[T](runner: T | None) -> T:
    if runner is None:
        raise RecusaDeInvariante(MENSAGEM_INDISPONIVEL)
    return runner


def _evento(evento: EventoSse, dados: object) -> str:
    return f"event: {evento}\ndata: {json.dumps(jsonable_encoder(dados))}\n\n"


@dataclass(frozen=True)
class _Contexto:
    fabrica: Callable[[RelatorProgresso], Runners]
    versionamento_repo: VersionamentoLoader
    inscricoes_em: Path
    previstas_em: Path
    notificador: Notificador
    agendamento: Agendamento
    execucoes: Execucoes = field(default_factory=Execucoes)

    def leitura(self) -> Runners:
        return self.fabrica(silencioso)

    def achar(self, nome: str) -> RepoOption:
        for repo in self.leitura().carregar_repos():
            if repo.nome == nome:
                return repo
        raise NaoEncontrado(
            f"repo {nome} sem seção [{SECAO_REPOS}.{nome}] no config.toml"
        )

    def versionamento(self, runners: Runners, repo: RepoOption) -> Versionamento:
        return (runners.versionamento_repo or self.versionamento_repo)(repo)

    def disparar(
        self,
        nome: str,
        versao: str,
        operacao: Operacao,
        usar: Callable[[Runners, RepoOption], VersionStatus | AtualizarResult | None],
        *,
        travar: bool = True,
    ) -> Execucao:
        """Toma o lock do clone na thread do pedido e o entrega à execução.

        Travar aqui, e não na thread, é o que faz o `RepoOcupado` sair como
        `409` síncrono, sem criar execução (decisão 032).
        """
        repo = self.achar(nome)

        def alvo(relatar: RelatorProgresso) -> VersionStatus | AtualizarResult | None:
            return usar(self.fabrica(relatar), repo)

        trava = travar_repo(repo) if travar else None
        return self.execucoes.iniciar(nome, versao, operacao, alvo, trava)


def _podar_previstas(
    caminho: Path, repo: str, lista: list[VersaoListada], gravadas: bool
) -> None:
    """Só a lista com fetch sabe o que passou a existir. Falha aqui não derruba a
    listagem: a web ainda esconde a prevista que já é versão."""
    if gravadas:
        return
    try:
        previstas.podar(caminho, repo, [v.numero for v in lista])
    except (MotorError, OSError) as erro:
        log.warning("limpeza das versões previstas falhou: %s", erro)


def _rotas_repos(app: FastAPI, ctx: _Contexto) -> None:
    @app.get("/api/repos")
    def listar_repos() -> list[RepoOption]:
        return ctx.leitura().carregar_repos()

    @app.get("/api/repos/{repo}/versoes")
    def listar_versoes(repo: str, gravadas: bool = False) -> list[VersaoListada]:
        lista = _exigir(ctx.leitura().listar_versoes)(ctx.achar(repo), gravadas)
        _podar_previstas(ctx.previstas_em, repo, lista, gravadas)
        return lista

    @app.get("/api/repos/{repo}/versoes/{versao}/verificacao")
    def verificacao_gravada(repo: str, versao: str) -> VerificacaoGravada | None:
        return _exigir(ctx.leitura().verificacao_gravada)(ctx.achar(repo), versao)

    @app.get("/api/chamados")
    def indice_de_chamados() -> list[ChamadoIndexado]:
        leitura = ctx.leitura()
        return _exigir(leitura.indice_chamados)(leitura.carregar_repos())

    # As versões existentes vêm da lista que o cliente já tem, como na TUI:
    # carregar de novo faria um git fetch por tecla digitada.
    @app.post("/api/repos/{repo}/versoes/sugestoes")
    def sugerir(repo: str, corpo: PedidoSugestoes) -> list[Sugestao]:
        esquema = ctx.versionamento(ctx.leitura(), ctx.achar(repo)).esquema
        return [Sugestao(n, esquema.tipo(n)) for n in esquema.sugerir(corpo.existentes)]

    @app.post("/api/repos/{repo}/versoes/avaliacao")
    def avaliar(repo: str, corpo: PedidoAvaliacao) -> Avaliacao:
        previa, erro = avaliar_numero(
            ctx.versionamento(ctx.leitura(), ctx.achar(repo)),
            corpo.existentes,
            corpo.numero,
        )
        return Avaliacao(previa, erro)

    @app.get("/api/repos/{repo}/versoes/{versao}/chamados")
    def consultar(repo: str, versao: str) -> list[ChamadoConsultado]:
        return _exigir(ctx.leitura().consultar_versao)(ctx.achar(repo), versao)

    # Síncronas e sem lock, como o `reconstruir-estado`: só fazem fetch e
    # gravam no estado, sem tocar worktree, checkpoint nem GC (decisão 032).
    @app.get("/api/repos/{repo}/versoes/{versao}/orfaos")
    def listar_orfaos(repo: str, versao: str) -> list[OrfaoDaVersao]:
        return _exigir(ctx.leitura().listar_orfaos)(ctx.achar(repo), versao)

    @app.post("/api/repos/{repo}/versoes/{versao}/orfaos/{hash}/julgamento")
    def julgar_orfao(
        repo: str, versao: str, hash: str, corpo: PedidoJulgamento
    ) -> JulgamentoOrfao:
        return _exigir(ctx.leitura().julgar_orfao)(
            ctx.achar(repo), versao, hash, corpo.chamado, corpo.motivo
        )


def _numero_previsto(versionamento: Versionamento, numero: str) -> str:
    """O número normalizado pelo esquema, recusado se ficar abaixo do piso."""
    esquema = versionamento.esquema
    numero = esquema.validar(numero)
    piso = versionamento.piso
    if piso is not None and esquema.ordenar([numero, piso])[0] != piso:
        raise ErroDeEntrada(f"versão {numero} abaixo do piso {piso}")
    return numero


def _rotas_previstas(app: FastAPI, ctx: _Contexto) -> None:
    # Avisadas por um sistema externo (decisão 049); POST e DELETE repetidos não
    # mudam nada, porque a origem manda as mesmas a cada sincronização.
    base = "/api/repos/{repo}/versoes/previstas"
    sem_corpo = HTTPStatus.NO_CONTENT

    @app.get(base)
    def listar_previstas(repo: str) -> list[str]:
        opcao = ctx.achar(repo)
        _disponivel(opcao)
        numeros = [
            p.versao for p in previstas.carregar(ctx.previstas_em) if p.repo == repo
        ]
        esquema = ctx.versionamento(ctx.leitura(), opcao).esquema
        return list(reversed(esquema.ordenar(numeros)))

    @app.post(f"{base}/{{numero}}", status_code=sem_corpo)
    def prever(repo: str, numero: str) -> None:
        leitura = ctx.leitura()
        opcao = ctx.achar(repo)
        _disponivel(opcao)
        numero = _numero_previsto(ctx.versionamento(leitura, opcao), numero)
        # Refs locais, sem fetch: exceção à decisão 022, ver a 049.
        if numero in _exigir(leitura.versoes_locais)(opcao):
            return
        if not previstas.prever(ctx.previstas_em, previstas.Prevista(repo, numero)):
            return
        try:
            ctx.notificador.notificar(
                TITULO_PREVISTA.format(repo=repo),
                MENSAGEM_PREVISTA.format(numero=numero),
            )
        except MotorError as erro:
            log.error("notificação da versão prevista falhou: %s", erro)

    @app.delete(f"{base}/{{numero}}", status_code=sem_corpo)
    def retirar(repo: str, numero: str) -> None:
        opcao = ctx.achar(repo)
        _disponivel(opcao)
        esquema = ctx.versionamento(ctx.leitura(), opcao).esquema
        previstas.retirar(
            ctx.previstas_em, previstas.Prevista(repo, esquema.validar(numero))
        )


def _rotas_sem_entrega(app: FastAPI, ctx: _Contexto) -> None:
    # Como o julgamento de órfão: só fazem fetch e gravam no estado.
    sem_entrega = "/api/repos/{repo}/versoes/{versao}/chamados/{chamado}/sem-entrega"

    @app.post(sem_entrega, status_code=HTTPStatus.NO_CONTENT)
    def marcar_sem_entrega(
        repo: str, versao: str, chamado: str, corpo: PedidoSemEntrega
    ) -> None:
        _exigir(ctx.leitura().marcar_sem_entrega)(
            ctx.achar(repo), versao, chamado, corpo.motivo
        )

    @app.delete(sem_entrega, status_code=HTTPStatus.NO_CONTENT)
    def desmarcar_sem_entrega(repo: str, versao: str, chamado: str) -> None:
        _exigir(ctx.leitura().desmarcar_sem_entrega)(ctx.achar(repo), versao, chamado)


def _rotas_operacoes(app: FastAPI, ctx: _Contexto) -> None:
    base = "/api/repos/{repo}/versoes/{versao}"
    aceito = HTTPStatus.ACCEPTED

    @app.post("/api/repos/{repo}/versoes", status_code=aceito)
    def criar(repo: str, corpo: NumeroVersao) -> Execucao:
        return ctx.disparar(
            repo,
            corpo.numero,
            Operacao.CRIAR,
            lambda r, o: _exigir(r.criar_repo)(o, corpo.numero),
        )

    @app.post(f"{base}/verificacao", status_code=aceito)
    def verificar(repo: str, versao: str, corpo: PedidoVerificacao) -> Execucao:
        if corpo.auditar:
            # Sem o lock do repo, a trava da atualização não passaria pelo `travar()`.
            exigir_sem_atualizacao()
        return ctx.disparar(
            repo,
            versao,
            Operacao.VERIFICAR,
            lambda r, o: r.executar(o, versao, corpo.auditar),
            # A auditoria não toca worktree, checkpoint nem GC: roda com o repo
            # ocupado (decisão 032).
            travar=not corpo.auditar,
        )

    @app.post(f"{base}/previa", status_code=aceito)
    def previa(repo: str, versao: str) -> Execucao:
        return ctx.disparar(
            repo,
            versao,
            Operacao.PREVIA,
            lambda r, o: _exigir(r.previa_atualizacao)(o, versao),
        )

    @app.post(f"{base}/atualizacao", status_code=aceito)
    def atualizar(repo: str, versao: str) -> Execucao:
        return ctx.disparar(
            repo,
            versao,
            Operacao.ATUALIZAR,
            lambda r, o: _exigir(r.atualizar_repo)(o, versao),
        )

    @app.post(f"{base}/atualizacao/continuar", status_code=aceito)
    def continuar(repo: str, versao: str, corpo: PedidoContinuar) -> Execucao:
        return ctx.disparar(
            repo,
            versao,
            Operacao.CONTINUAR,
            lambda r, o: _exigir(r.continuar_repo)(
                o, versao, allow_empty=corpo.allow_empty
            ),
        )

    @app.post(f"{base}/atualizacao/abortar", status_code=aceito)
    def abortar(repo: str, versao: str) -> Execucao:
        return ctx.disparar(
            repo,
            versao,
            Operacao.ABORTAR,
            lambda r, o: _exigir(r.abortar_repo)(o, versao),
        )

    @app.get(f"{base}/apagar")
    def previa_apagar(repo: str, versao: str) -> PreviaApagar:
        # Leitura não trava (decisão 032); quem confere de novo é o POST.
        return _exigir(ctx.leitura().previa_apagar)(ctx.achar(repo), versao)

    @app.post(f"{base}/apagar", status_code=aceito)
    def apagar(repo: str, versao: str, corpo: PedidoApagar) -> Execucao:
        return ctx.disparar(
            repo,
            versao,
            Operacao.APAGAR,
            lambda r, o: _exigir(r.apagar_repo)(o, versao, corpo.tip_remoto),
        )


def _rotas_conflito(app: FastAPI, ctx: _Contexto) -> None:
    base = "/api/repos/{repo}/versoes/{versao}/conflito"
    sem_corpo = HTTPStatus.NO_CONTENT

    @app.get(base)
    def ler_conflito(repo: str, versao: str) -> ConflitoAberto:
        # Leitura não trava, como a consulta (decisão 032): a tela dispara as
        # duas leituras juntas, e o flock recusaria a segunda.
        return _exigir(ctx.leitura().ler_conflito)(ctx.achar(repo), versao)

    @app.get(f"{base}/arquivo")
    def ler_arquivo(
        repo: str, versao: str, caminho: str = Query()
    ) -> ConteudoDoConflito:
        return _exigir(ctx.leitura().ler_arquivo_conflito)(
            ctx.achar(repo), versao, caminho
        )

    @app.post(f"{base}/proposta")
    def propor(repo: str, versao: str, corpo: PedidoProposta) -> list[PropostaDeBloco]:
        # Sem trava (032): só lê, e a espera do provedor não pode segurar o repo.
        # `def` roda na threadpool, então a espera não bloqueia o event loop.
        return _exigir(ctx.leitura().propor_resolucao)(ctx.achar(repo), versao, corpo)

    @app.post(f"{base}/resolucao", status_code=sem_corpo)
    def resolver(repo: str, versao: str, corpo: Resolucao) -> None:
        runner = _exigir(ctx.leitura().resolver_arquivo_conflito)
        opcao = ctx.achar(repo)
        with travar_repo(opcao) or nullcontext():
            runner(opcao, versao, corpo)

    @app.post(f"{base}/reabertura", status_code=sem_corpo)
    def reabrir(repo: str, versao: str, corpo: PedidoReabertura) -> None:
        runner = _exigir(ctx.leitura().reabrir_arquivo_conflito)
        opcao = ctx.achar(repo)
        with travar_repo(opcao) or nullcontext():
            runner(opcao, versao, corpo.caminho)


def _rotas_execucao(app: FastAPI, ctx: _Contexto) -> None:
    @app.get("/api/repos/{repo}/execucao")
    def execucao_atual(repo: str) -> Execucao | None:
        return ctx.execucoes.atual(repo)

    @app.get("/api/repos/{repo}/pendencias")
    def pendencias(repo: str) -> list[Execucao]:
        return ctx.execucoes.pendencias(repo)

    @app.get("/api/repos/{repo}/execucao/eventos")
    async def eventos(repo: str) -> StreamingResponse:
        async def fluxo() -> AsyncIterator[str]:
            visto = None
            while True:
                execucao = ctx.execucoes.atual(repo)
                if execucao is None or execucao.estado is not EstadoExecucao.RODANDO:
                    yield _evento(EventoSse.FIM, execucao)
                    return
                if execucao.progresso != visto:
                    visto = execucao.progresso
                    yield _evento(EventoSse.PROGRESSO, visto)
                await asyncio.sleep(INTERVALO_EVENTOS_S)

        return StreamingResponse(fluxo(), media_type="text/event-stream")


def _disponivel(opcao: RepoOption) -> str:
    if not opcao.disponivel:
        raise NaoEncontrado("checkout local não encontrado")
    return opcao.nome


def _rotas_inscricoes(app: FastAPI, ctx: _Contexto) -> None:
    @app.get("/api/inscricoes")
    def listar_inscricoes() -> list[InscricaoVista]:
        return [
            InscricaoVista(
                i.repo, i.versao, arquivo.formatar_intervalo(i.intervalo), i.ultima
            )
            for i in arquivo.carregar(ctx.inscricoes_em)
        ]

    @app.post("/api/inscricoes", status_code=HTTPStatus.NO_CONTENT)
    def inscrever(corpo: PedidoInscrever) -> None:
        arquivo.inscrever(
            ctx.inscricoes_em,
            arquivo.Inscricao(
                _disponivel(ctx.achar(corpo.repo)),
                corpo.versao,
                arquivo.parse_intervalo(arquivo.INTERVALO_PADRAO),
            ),
        )

    @app.delete("/api/inscricoes", status_code=HTTPStatus.NO_CONTENT)
    def remover(corpo: PedidoRemover) -> None:
        arquivo.remover(ctx.inscricoes_em, corpo.repo, corpo.versao)


def _rotas_config(app: FastAPI, ctx: _Contexto) -> None:
    @app.get("/api/config")
    def ler_config() -> ConfigEditavel:
        return ler_para_edicao()

    @app.put("/api/config")
    def gravar_config(corpo: PedidoConfig) -> ConfigEditavel:
        if ctx.execucoes.rodando():
            raise ConfigOcupada
        return gravar(corpo.alteracoes, corpo.versao)

    # Não consulta `execucoes.rodando()`: o teste não grava a config.
    @app.post("/api/config/testar")
    def testar_config(corpo: PedidoTeste) -> ResultadoTeste:
        r = testar(corpo.alteracoes, corpo.versao, corpo.peca, corpo.repo)
        return ResultadoTeste(r.estado, r.detalhe, r.correcao)

    @app.get("/api/instalacao")
    def ler_instalacao() -> Instalacao:
        plugins = plugins_instalados()
        # A novidade vem com o nome do registro do uv; a web casa pelo do METADATA.
        grafia = {normalizar(p.pacote): p.pacote for p in plugins}
        return Instalacao(
            plugins,
            [
                NovidadeVista(
                    **asdict(
                        replace(n, pacote=grafia.get(normalizar(n.pacote), n.pacote))
                    ),
                    texto=texto_aviso(n),
                )
                for n in novidades_para_exibir()
            ],
        )


def _rotas_atualizacao(app: FastAPI, ctx: _Contexto) -> None:
    agendamento = ctx.agendamento

    @app.get("/api/atualizacao")
    def ler_atualizacao() -> VistaAtualizacao:
        return agendamento.vista()

    @app.post("/api/atualizacao", status_code=HTTPStatus.ACCEPTED)
    def agendar_atualizacao() -> VistaAtualizacao:
        agendamento.agendar()
        agendamento.talvez_iniciar(ctx.leitura().carregar_repos())
        return agendamento.vista()

    @app.delete("/api/atualizacao", status_code=HTTPStatus.NO_CONTENT)
    def cancelar_atualizacao() -> None:
        agendamento.cancelar()

    @app.delete("/api/atualizacao/resultado", status_code=HTTPStatus.NO_CONTENT)
    def dispensar_resultado() -> None:
        agendamento.dispensar()


def _rotas_estaticos(app: FastAPI, estaticos: Path) -> None:
    raiz = estaticos.resolve()

    @app.get("/{caminho:path}", include_in_schema=False)
    def estatico(caminho: str) -> FileResponse:
        if caminho == "api" or caminho.startswith("api/"):
            raise NaoEncontrado(f"rota /{caminho} não existe")
        alvo = (raiz / caminho).resolve()
        # Fronteira de confiança: o caminho vem da URL e não pode sair de `raiz`.
        if alvo.is_relative_to(raiz) and alvo.is_file():
            return FileResponse(alvo)
        return FileResponse(raiz / "index.html")


def criar_app(  # noqa: PLR0913
    fabrica: Callable[[RelatorProgresso], Runners],
    *,
    porta: int,
    estaticos: Path,
    inscricoes_em: Path,
    previstas_em: Path,
    versionamento_repo: VersionamentoLoader = versionamento_do_repo,
    agendamento: Agendamento | None = None,
    execucoes: Execucoes | None = None,
    notificador: Notificador | None = None,
) -> FastAPI:
    """`execucoes` vem de fora quando o `agendamento` precisa enxergá-las (`servir`)."""
    app = FastAPI()
    ctx = _Contexto(
        fabrica,
        versionamento_repo,
        inscricoes_em,
        previstas_em,
        notificador or montar_notificador(),
        agendamento or Agendamento(),
        execucoes or Execucoes(),
    )
    app.state.execucoes = ctx.execucoes  # gancho dos testes
    proteger(app, porta)

    # MotorError fica no ExceptionMiddleware, que não relança: erro esperado sai limpo.
    @app.exception_handler(MotorError)
    async def tratar(_: Request, erro: MotorError) -> Response:
        status, corpo = erro_api(erro)
        return JSONResponse(asdict(corpo), status_code=status)

    # Exception fica no ServerErrorMiddleware, que relança: o uvicorn loga o traceback.
    @app.exception_handler(Exception)
    async def tratar_interno(_: Request, _erro: Exception) -> Response:
        corpo = ErroApi(TipoErro.INTERNO, MENSAGEM_INTERNA)
        return JSONResponse(asdict(corpo), status_code=HTTPStatus.INTERNAL_SERVER_ERROR)

    @app.exception_handler(RequestValidationError)
    async def tratar_validacao(_: Request, erro: RequestValidationError) -> Response:
        campos = "; ".join(
            f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in erro.errors()
        )
        corpo = ErroApi(TipoErro.ENTRADA, f"requisição inválida ({campos})")
        return JSONResponse(asdict(corpo), status_code=HTTPStatus.UNPROCESSABLE_ENTITY)

    _rotas_previstas(app, ctx)
    _rotas_repos(app, ctx)
    _rotas_sem_entrega(app, ctx)
    _rotas_operacoes(app, ctx)
    _rotas_conflito(app, ctx)
    _rotas_execucao(app, ctx)
    _rotas_inscricoes(app, ctx)
    _rotas_config(app, ctx)
    _rotas_atualizacao(app, ctx)
    _rotas_estaticos(app, estaticos)
    return app


def _abrir_navegador(url: str) -> None:
    import webbrowser

    webbrowser.open(url)


def _rodar(app: FastAPI, porta: int, abrir_navegador: bool) -> None:
    import threading

    import uvicorn

    if abrir_navegador:
        # Atrasa a abertura para o servidor já estar de pé; sem bloquear o uvicorn.
        abrir = threading.Timer(
            ATRASO_NAVEGADOR_S, _abrir_navegador, [f"http://127.0.0.1:{porta}/"]
        )
        abrir.daemon = True
        abrir.start()
    uvicorn.run(app, host="127.0.0.1", port=porta)


def servir(
    porta: int, ambiente_filhos: Mapping[str, str], abrir_navegador: bool
) -> None:
    import socket

    with socket.socket() as sonda:
        # Sem isto, o TIME_WAIT de um daemon recém-parado parece porta ocupada;
        # um processo escutando continua recusando o bind no Linux.
        sonda.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sonda.bind(("127.0.0.1", porta))
        except OSError as erro:
            raise ErroDeEntrada(f"porta {porta} em uso; use --porta") from erro
    remover_agendador_antigo(Path.home(), agendador.rodar_comando_do_sistema)
    execucoes = Execucoes()
    agendamento = Agendamento(executando=execucoes.repos_rodando)
    app = criar_app(
        runners_com_progresso,
        porta=porta,
        estaticos=PASTA_ESTATICOS,
        inscricoes_em=arquivo.caminho_arquivo(),
        previstas_em=previstas.caminho_arquivo(),
        agendamento=agendamento,
        execucoes=execucoes,
    )
    ligar_disparo(app, partial(rodada, ambiente_filhos), agendamento, repos_do_ambiente)
    _rodar(app, porta, abrir_navegador)
