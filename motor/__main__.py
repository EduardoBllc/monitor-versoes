"""CLI fina: so parseia argumentos, monta Deps e chama o engine. Sem logica de
dominio aqui.
"""

from __future__ import annotations

import argparse
import contextlib
import importlib.metadata
import logging
import os
import sys
import textwrap
import time
from collections.abc import Callable
from collections.abc import Set as AbstractSet
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import TextIO

from motor import agendador, atualizacao_agendada, cli_daemon, cli_instalacao, servico
from motor.adapters.estado.engine import garantir_esquema
from motor.config import (
    AMBIENTE_PADRAO,
    SECAO_REPOS,
    VAR_XDG_CONFIG_HOME,
    ambiente_central,
    aplicar_ambiente_central,
    caminho_config_global,
    carregar_config_global,
    carregar_config_repo,
    checar_backend,
    database_url,
    diretorio_dados,
    porta_daemon,
    repos_configurados,
    validar_nome_repo,
)
from motor.daemon import PORTA_PADRAO
from motor.daemon.disparo import rodada
from motor.diagnostico import diagnosticar, falhou, formatar, peca_daemon
from motor.domain.commits import agrupar_por_chamado
from motor.domain.inscricao import Desfecho, Resultado
from motor.domain.referencia import FonteReferencia, formatar_referencia
from motor.domain.types import CommitRef, VersionStatus
from motor.engine.apagar import previa_apagar
from motor.engine.atualizar import (
    AtualizarResult,
    AtualizarStatus,
    atualizar,
    atualizar_abort,
    atualizar_continue,
)
from motor.engine.consultar import ChamadoConsultado, consultar
from motor.engine.criar import criar
from motor.engine.deps import Deps
from motor.engine.inscricao import executar_inscricao
from motor.engine.orfaos import (
    OrfaoDaVersao,
    julgar_orfao,
    linha_do_orfao,
    listar_orfaos,
)
from motor.engine.reconstruir_estado import reconstruir_estado
from motor.engine.sem_entrega import (
    desmarcar_sem_entrega,
    linha_sem_commits,
    listar_sem_entrega,
    marcar_sem_entrega,
)
from motor.engine.verificar import verificar
from motor.errors import (
    CodigoSaida,
    ErroDeEntrada,
    MotorError,
    RepoOcupado,
    formatar_com_notas,
)
from motor.inscricoes import (
    INTERVALO_PADRAO,
    Inscricao,
    caminho_arquivo,
    carregar,
    formatar_intervalo,
    inscrever,
    parse_intervalo,
    registrar_execucao,
    remover,
)
from motor.migracoes import head, migrar
from motor.montagem import (
    FonteTasks,
    abrir_sessao,
    montar_deps,
    montar_notificador,
)
from motor.novidades import linha_aviso, novidades_do_cache
from motor.operacoes import apagar_versao, resumo_da_previa
from motor.progresso import Progresso, RelatorProgresso, silencioso
from motor.trava import Trava, exigir_sem_atualizacao, travar

# Anotado Optional na declaracao: sem isso o `= None` do fallback conflita com
# o tipo da funcao importada, e `if load_dotenv:` passa a ser lido como
# "funcao sempre verdadeira".
_CarregarAmbiente = Callable[..., bool]
load_dotenv: _CarregarAmbiente | None
try:
    from dotenv import load_dotenv as _load_dotenv
except ImportError:
    load_dotenv = None
else:
    load_dotenv = _load_dotenv

AJUDA_REPO = f"nome da seção [{SECAO_REPOS}.<nome>] do config.toml"

_ARQUIVOS_AMBIENTE = {
    "development": ".env.development",
    "production": ".env",
}


def _tipo_cli[T](validador: Callable[[str], T]) -> Callable[[str], T]:
    """Adapta um validador de `motor.montagem` ao protocolo do argparse.

    A regra e compartilhada com a TUI e fala `MotorError`; traduzir para
    `ArgumentTypeError` e trabalho do CLI, e so aqui, porque so aqui existe
    argparse.
    """

    def converter(valor: str) -> T:
        try:
            return validador(valor)
        except MotorError as erro:
            raise argparse.ArgumentTypeError(str(erro)) from None

    return converter


def _selecionar(argv: list[str]) -> tuple[str, str | None, str | None]:
    """`--env`, comando e ação, lidos antes do parser montar os defaults."""
    seletor = argparse.ArgumentParser(add_help=False)
    seletor.add_argument("--env", choices=_ARQUIVOS_AMBIENTE, default=AMBIENTE_PADRAO)
    seletor.add_argument("comando", nargs="?")
    seletor.add_argument("acao", nargs="?")
    lidos = seletor.parse_known_args(argv)[0]
    return lidos.env, lidos.comando, lidos.acao


def _carregar_ambiente(argv: list[str]) -> MotorError | None:
    """Aplica `[ambiente]` do central > `.env` do cwd > shell.

    O caminho do central sai do `XDG_CONFIG_HOME` herdado e é restaurado no fim:
    um `.env` (ou o próprio `[ambiente]`) que o mudasse faria o motor ler um
    arquivo diferente do que acabou de aplicar.

    O `inscricao rodar` não lê nada e repassa aos filhos o ambiente que herdou;
    o `inscricao executar` não lê `.env`, para não depender de onde o `rodar`
    o chamou. Devolve o erro do central quando o comando o tolera.
    """
    ambiente, comando, acao = _selecionar(argv)
    if (comando, acao) == (COMANDO_INSCRICAO, AcaoInscricao.RODAR):
        return None
    filho = (comando, acao) == (COMANDO_INSCRICAO, AcaoInscricao.EXECUTAR)
    xdg = os.environ.get(VAR_XDG_CONFIG_HOME)
    erro: MotorError | None = None
    try:
        central = ambiente_central()
    except ErroDeEntrada as e:
        # O diagnóstico mostra o erro numa linha própria; o filho o grava como
        # desfecho da inscrição. Os demais comandos morrem com ele.
        if comando != "diagnostico" and not filho:
            raise
        central, erro = {}, e
    if load_dotenv and not filho:
        load_dotenv(Path.cwd() / _ARQUIVOS_AMBIENTE[ambiente], override=True)
    aplicar_ambiente_central(central)
    if xdg is None:
        os.environ.pop(VAR_XDG_CONFIG_HOME, None)
    else:
        os.environ[VAR_XDG_CONFIG_HOME] = xdg
    return erro


def _migrar(_args: argparse.Namespace) -> None:
    migrar()
    print("migrações aplicadas")


def _imprimir_diagnostico(args: argparse.Namespace) -> bool:
    resultados = diagnosticar(
        os.environ,
        abrir_sessao=abrir_sessao,
        head=head(),
        ambiente=args.env,
        config_central=carregar_config_global,
        repos=repos_configurados,
        config_em=caminho_config_global(),
        erro_ambiente=args.erro_central,
        novidades=novidades_do_cache,
    )
    try:
        porta = porta_daemon()
    except ErroDeEntrada:  # a config inválida já aparece numa peça acima
        porta = PORTA_PADRAO
    resultados.append(
        peca_daemon(
            servico.situacao(
                Path.home(),
                servico.consultar_do_sistema,
                lambda: servico.serve_responde(porta, esperar=False),
            )
        )
    )
    for resultado in resultados:
        print(formatar(resultado))
    return falhou(resultados)


def _diagnostico(args: argparse.Namespace) -> None:
    if _imprimir_diagnostico(args):
        sys.exit(CodigoSaida.ERRO)


def _configurar(args: argparse.Namespace) -> None:
    from motor import assistente

    def diagnosticar_migrado() -> bool:
        # Sem isto, a primeira instalação acusaria FALHA na migração: nada abriu o banco ainda.
        with contextlib.suppress(MotorError, OSError):
            garantir_esquema(database_url())
        return _imprimir_diagnostico(args)

    assistente.configurar(diagnosticar_migrado)


def _desinstalar(args: argparse.Namespace) -> None:
    from motor import assistente

    assistente.desinstalar()


COMANDO_DESINSTALAR = "desinstalar"
COMANDO_TUI = "tui"
COMANDO_INSCRICAO = "inscricao"


class AcaoInscricao(StrEnum):
    ADICIONAR = "adicionar"
    LISTAR = "listar"
    REMOVER = "remover"
    RODAR = "rodar"
    EXECUTAR = "executar"


def _inscricao_adicionar(args: argparse.Namespace) -> None:
    carregar_config_repo(args.repo)  # recusa já aqui o nome que o executar não acharia
    inscrever(
        caminho_arquivo(),
        Inscricao(
            repo=args.repo,
            versao=args.versao,
            intervalo=parse_intervalo(args.intervalo),
        ),
    )
    print(f"inscrição de {args.versao} registrada")


def _inscricao_listar() -> None:
    for i in carregar(caminho_arquivo()):
        if i.ultima is None:
            ultima = "nunca rodou"
        else:
            ultima = (
                f"{i.ultima.hora.astimezone():%Y-%m-%d %H:%M} {i.ultima.desfecho.value}"
            )
            if i.ultima.mensagem:
                ultima += f": {i.ultima.mensagem}"
        print(
            f"{i.versao}  {i.repo}  a cada {formatar_intervalo(i.intervalo)}  {ultima}"
        )


def _inscricao_executar(args: argparse.Namespace) -> None:
    caminho = caminho_arquivo()
    inscricao = next(
        (
            i
            for i in carregar(caminho)
            if (i.repo, i.versao) == (args.repo, args.versao)
        ),
        None,
    )
    if inscricao is None:
        raise ErroDeEntrada(f"inscrição não encontrada: {args.repo} {args.versao}")
    notificador = montar_notificador()
    if args.erro_central is not None:
        # Meia configuração (sem o [ambiente]) poderia cair noutro banco: o
        # erro do arquivo é o desfecho, visível no `listar`.
        erro_central = Resultado(Desfecho.ERRO, mensagem=str(args.erro_central))
        registrar_execucao(
            caminho, inscricao, erro_central, notificador, datetime.now(UTC)
        )
        return
    try:
        with _travar(args.repo), abrir_sessao() as sessao:
            resultado = executar_inscricao(montar_deps(args.repo, sessao), args.versao)
    except RepoOcupado as e:
        # Sem notificação: tenta de novo na próxima vez que vencer (decisão 032).
        resultado = Resultado(Desfecho.PULADA, mensagem=str(e))
    except MotorError as e:
        resultado = Resultado(Desfecho.ERRO, mensagem=str(e))
    except Exception as e:
        # Grava antes de propagar: o traceback segue para o log de quem disparou (daemon, cron ou timer).
        erro = Resultado(Desfecho.ERRO, mensagem=f"{type(e).__name__}: {e}")
        registrar_execucao(caminho, inscricao, erro, notificador, datetime.now(UTC))
        raise
    registrar_execucao(caminho, inscricao, resultado, notificador, datetime.now(UTC))


def _inscricao(args: argparse.Namespace) -> None:
    match AcaoInscricao(args.acao_inscricao):
        case AcaoInscricao.ADICIONAR:
            _inscricao_adicionar(args)
        case AcaoInscricao.LISTAR:
            _inscricao_listar()
        case AcaoInscricao.REMOVER:
            remover(caminho_arquivo(), args.repo, args.versao)
        case AcaoInscricao.RODAR:
            rodada(os.environ)
        case AcaoInscricao.EXECUTAR:
            _inscricao_executar(args)


# Comandos que não passam pela montagem de dependências do `main()` (repos,
# fonte de tarefas, fontes de commit): cada um cuida do próprio banco, ou não usa.
_SEM_BANCO: dict[str, Callable[[argparse.Namespace], None]] = {
    "migrar": _migrar,
    "diagnostico": _diagnostico,
    servico.COMANDO_CONFIGURAR: _configurar,
    COMANDO_DESINSTALAR: _desinstalar,
    COMANDO_INSCRICAO: _inscricao,
    cli_daemon.COMANDO_DAEMON: cli_daemon.daemon,
    cli_instalacao.COMANDO_PLUGIN: cli_instalacao.plugin,
    cli_instalacao.COMANDO_ATUALIZAR_MOTOR: cli_instalacao.atualizar_motor,
    cli_instalacao.COMANDO_POS_REINSTALAR: cli_instalacao.pos_reinstalar,
    atualizacao_agendada.COMANDO_EXECUTAR: lambda args: atualizacao_agendada.executar(
        args.id
    ),
}


def _parsers_de_orfaos(
    sub: argparse._SubParsersAction[argparse.ArgumentParser],
    comum: argparse.ArgumentParser,
) -> None:
    sub.add_parser(
        "orfaos",
        parents=[comum],
        help="lista os commits sem referencia de tarefa da versao e o julgamento",
    )
    p_julgar = sub.add_parser(
        "julgar-orfao",
        parents=[comum],
        help="grava a qual chamado pertence um commit orfao da versao",
    )
    p_julgar.add_argument("hash", help="hash do orfao (pode ser abreviado)")
    destino = p_julgar.add_mutually_exclusive_group(required=True)
    destino.add_argument(
        "--chamado", metavar="ID", help="ID do chamado a que o commit pertence"
    )
    destino.add_argument(
        "--nenhum",
        action="store_true",
        help="o commit nao pertence a chamado nenhum",
    )
    p_julgar.add_argument(
        "--motivo", metavar="TEXTO", required=True, help="por que (obrigatorio)"
    )


def _parsers_de_sem_entrega(
    sub: argparse._SubParsersAction[argparse.ArgumentParser],
    comum: argparse.ArgumentParser,
) -> None:
    sub.add_parser(
        "sem-entrega",
        parents=[comum],
        help="lista os chamados sem commits da versao e a marca de sem entrega",
    )
    p_marcar = sub.add_parser(
        "marcar-sem-entrega",
        parents=[comum],
        help="marca um chamado sem commits como sem entrega (deixa de ser cobrado)",
    )
    p_marcar.add_argument("chamado", help="ID do chamado")
    p_marcar.add_argument(
        "--motivo", metavar="TEXTO", required=True, help="por que (obrigatorio)"
    )
    p_desmarcar = sub.add_parser(
        "desmarcar-sem-entrega",
        parents=[comum],
        help="desfaz a marca de sem entrega de um chamado",
    )
    p_desmarcar.add_argument("chamado", help="ID do chamado")


def _build_parser() -> argparse.ArgumentParser:
    """Um subparser por comando: `monitor-versoes -h` lista os comandos e
    `monitor-versoes <comando> -h` mostra so as flags daquele comando (help nativo do
    argparse). Flags compartilhadas (--repo, --debug) vivem num parent parser.
    """
    comum = argparse.ArgumentParser(add_help=False)
    comum.add_argument("versao", help="versao alvo no formato X.Y.Z")
    comum.add_argument(
        "--repo", required=True, type=_tipo_cli(validar_nome_repo), help=AJUDA_REPO
    )
    comum.add_argument(
        "--debug", action="store_true", help="loga tempos de cada etapa/comando git"
    )
    comum.add_argument(
        "--sem-progresso",
        dest="sem_progresso",
        action="store_true",
        help="nao mostra a barra de progresso (ligada por default em terminal)",
    )
    # No parser pai, nao no 'criar': todos os comandos montam a fonte de tasks
    # (o Deps e um so), e uma flag exclusiva do 'criar' viraria AttributeError
    # nos outros.
    comum.add_argument(
        "--task-source",
        dest="fonte_flag",
        default="config",
        choices=["config", "manual"],
        help="fonte das tasks (default: config, a [tarefas] fonte)",
    )
    comum.add_argument(
        "--lista",
        dest="lista_manual",
        default="",
        help="arquivo de lista (obrigatorio com --task-source=manual)",
    )

    parser = argparse.ArgumentParser(prog="monitor-versoes")
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {importlib.metadata.version('monitor-versoes')}",
    )
    parser.add_argument(
        "--env",
        choices=_ARQUIVOS_AMBIENTE,
        default=AMBIENTE_PADRAO,
        help=f"ambiente (default: {AMBIENTE_PADRAO})",
    )
    sub = parser.add_subparsers(dest="comando", required=True, metavar="comando")

    p_verificar = sub.add_parser(
        "verificar",
        parents=[comum],
        help="mostra status da versao (verde, tasks, faltantes)",
    )
    p_verificar.add_argument(
        "--auditar",
        action="store_true",
        help="recalcula uma versao liberada contra a tag, sem alterar o snapshot",
    )

    sub.add_parser(
        "criar", parents=[comum], help="cria a branch da versao a partir das tasks"
    )

    sub.add_parser(
        "apagar",
        parents=[comum],
        help="apaga a versao do origin, do clone e do estado, sob confirmacao",
    )

    p_inc = sub.add_parser(
        "atualizar",
        parents=[comum],
        help="aplica commits faltantes na branch da versao",
    )
    grupo = p_inc.add_mutually_exclusive_group()
    grupo.add_argument(
        "--continue",
        dest="continuar",
        action="store_true",
        help="retoma apos resolver conflito",
    )
    grupo.add_argument(
        "--abort",
        dest="abortar",
        action="store_true",
        help="aborta o incremento em andamento",
    )
    p_inc.add_argument(
        "--allow-empty",
        dest="allow_empty",
        action="store_true",
        help="com --continue: aceita a resolucao que nao deixou alteracao, "
        "registrando o commit como vazio",
    )

    sub.add_parser(
        "reconstruir-estado",
        parents=[comum],
        help="regenera as atribuicoes a partir do git",
    )
    sub.add_parser(
        "consulta",
        parents=[comum],
        help="mostra os chamados e commits salvos para a versao",
    )
    _parsers_de_orfaos(sub, comum)
    _parsers_de_sem_entrega(sub, comum)

    sub.add_parser(
        COMANDO_TUI,
        help="abre a interface interativa de consulta, verificacao e atualizacao",
    )

    cli_daemon.adicionar_parsers(sub)

    sub.add_parser("migrar", help="aplica as migrações pendentes do banco")

    sub.add_parser(
        "diagnostico",
        help="checa cada peça da instalação e diz como corrigir o que falhar",
    )

    sub.add_parser(
        servico.COMANDO_CONFIGURAR,
        help="assistente interativo: fontes, início no login e próximos passos",
    )

    sub.add_parser(COMANDO_DESINSTALAR)  # interno do install.sh: sem help

    p_insc = sub.add_parser(
        COMANDO_INSCRICAO, help="acompanha versões em segundo plano"
    )
    acoes_insc = p_insc.add_subparsers(
        dest="acao_inscricao", required=True, metavar="acao"
    )
    repo_arg = argparse.ArgumentParser(add_help=False)
    repo_arg.add_argument("versao", help="versao alvo no formato X.Y.Z")
    repo_arg.add_argument(
        "--repo", required=True, type=_tipo_cli(validar_nome_repo), help=AJUDA_REPO
    )
    p_inscrever = acoes_insc.add_parser(
        AcaoInscricao.ADICIONAR, parents=[repo_arg], help="inscreve uma versão"
    )
    p_inscrever.add_argument(
        "--intervalo", default=INTERVALO_PADRAO, help="Nm ou Nh (default: 30m)"
    )
    acoes_insc.add_parser(AcaoInscricao.LISTAR, help="lista as inscrições")
    acoes_insc.add_parser(
        AcaoInscricao.REMOVER, parents=[repo_arg], help="remove uma inscrição"
    )
    acoes_insc.add_parser(AcaoInscricao.RODAR, help="dispara as inscrições vencidas")
    # Sem help=: o argparse não lista; é o comando interno do `rodar`.
    acoes_insc.add_parser(AcaoInscricao.EXECUTAR, parents=[repo_arg])

    cli_instalacao.adicionar_parsers(sub)
    # Interno do daemon: sem help.
    sub.add_parser(atualizacao_agendada.COMANDO_EXECUTAR).add_argument(
        "--id", required=True
    )

    return parser


def _iniciar_tui() -> None:
    from motor.tui import run_tui

    run_tui()


def _imprimir_commits_por_task(
    titulo: str,
    commits: list[CommitRef],
    conflitantes: set[str],
    suspeitos: AbstractSet[str] = frozenset(),
    causado_por: dict[str, list[str]] | None = None,
) -> None:
    """`causado_por` leva as referencias ja formatadas, prontas para imprimir."""
    grupos = agrupar_por_chamado(commits)
    print(f"{titulo} ({len(commits)} em {len(grupos)} tasks):")
    for chave, itens in grupos.items():
        print(f"  {chave}:")
        for c in itens:
            primeira_linha_msg = c.msg.splitlines()[0] if c.msg else ""
            tag = ""
            if c.hash_origem in conflitantes:
                # Os culpados vao dentro da propria tag: em linha separada o
                # operador perde a ligacao com o commit ao ler uma lista longa.
                culpados = (causado_por or {}).get(c.hash_origem, [])
                tag = (
                    " [CONFLITANTE: depende de "
                    + ", ".join(culpados)
                    + ", fora desta versao]"
                    if culpados
                    else " [CONFLITANTE]"
                )
            tag += (
                " [SUSPEITO: msg+arquivos ja existem no alvo com conteudo diferente]"
                if c.hash_origem in suspeitos
                else ""
            )
            print(f"    - {c.hash_origem[:8]} {primeira_linha_msg}{tag}".rstrip())


def _imprimir_alertas(s: VersionStatus) -> None:
    """As secoes vermelhas do status. Vive separada porque o `atualizar` tambem
    tem de imprimi-las: sao computadas, derrubam o verde e antes nao chegavam a
    lugar nenhum no caminho do atualizar.
    """
    if s.tasks_ambiguas:
        print(f"tasks marcadas em mais de uma versao: {s.tasks_ambiguas}")
        print("  (dado inconsistente no rastreador - corrija a marcacao)")
    if s.tasks_sem_commits:
        print(f"tasks sem commits: {s.tasks_sem_commits}")
        print(
            "  (nenhum commit/PR achado - se for proposital: "
            "monitor-versoes marcar-sem-entrega <versao> <chamado> --motivo TEXTO)"
        )
    if not s.estado_integro:
        print(f"estado: divergente do git ({len(s.commits_sumidos)} commits sumidos)")
        for hash_ in s.commits_sumidos:
            print(f"  - {hash_[:8]}")


def _referencias_dos_culpados(
    causado_por: dict[str, list[str]], referencia: FonteReferencia
) -> dict[str, list[str]]:
    """Culpados pela referencia da tarefa (como `ch123`).

    Resolvida so se ha culpado: snapshot e status sem conflito atribuido nao
    passam a exigir padrao de referencia.
    """
    if not any(causado_por.values()):
        return causado_por
    ref = referencia()
    return {
        h: [formatar_referencia(ref, ch) for ch in chamados]
        for h, chamados in causado_por.items()
    }


def imprimir_status(s: VersionStatus, referencia: FonteReferencia) -> None:
    if s.liberada_em is not None:
        # Snapshot de versao liberada (docs/decisoes/010-travas-publicada-e-liberada.md):
        # nada foi recalculado, e sem
        # dizer isso a saida seria indistinguivel de uma versao verde em
        # construcao. Os chamados vem primeiro porque este e o unico lugar em
        # que se le o que so o banco registra.
        print(
            f"versao liberada em {s.liberada_em:%Y-%m-%d %H:%M} - "
            "snapshot congelado, nao recalculado"
        )
        print(f"chamados ({len(s.chamados)}): {', '.join(s.chamados)}".rstrip())
        print(f"verde: {s.verde}")
        return

    print(f"verde: {s.verde}")
    print(f"tasks novas: {s.tasks_novas}")
    print(f"tasks removidas: {s.tasks_removidas}")
    _imprimir_alertas(s)
    if s.estado_integro:
        print("estado: integro")
    conflitantes = {c.hash_origem for c in s.conflitantes}
    suspeitos = {c.hash_origem for c in s.suspeitos_conteudo}
    _imprimir_commits_por_task(
        "faltantes",
        s.faltantes,
        conflitantes,
        suspeitos,
        _referencias_dos_culpados(s.conflito_causado_por, referencia),
    )


def imprimir_atualizacao(r: AtualizarResult, referencia: FonteReferencia) -> None:
    if r.reaproveitada_de is not None:
        hora = r.reaproveitada_de.astimezone().strftime("%H:%M")
        print(f"reaproveitando a verificacao das {hora}")
    if r.aplicados:
        _imprimir_commits_por_task("cherry-picks aplicados", r.aplicados, set())
    else:
        print("nenhum cherry-pick (branch ja atualizada)")
    if r.vazios:
        hashes = ", ".join(c.hash_origem[:8] for c in r.vazios)
        print(
            f"{len(r.vazios)} commits sem alteracao no alvo, registrados como "
            f"commit vazio: {hashes}"
        )
    if r.ja_presentes:
        print(f"{r.ja_presentes} commits ja presentes no historico (ignorados)")

    # Antes do "concluido": o lote e empurrado mesmo sem verde, mas o operador
    # tem de ficar sabendo do que o verificar viu.
    if r.status_versao is not None:
        _imprimir_alertas(r.status_versao)

    if r.status == AtualizarStatus.BLOCKED:
        linha = f"BLOQUEADO em {r.blocked_commit[:8]}, arquivos: {r.arquivos_conflito}"
        if r.culpados:
            refs = _referencias_dos_culpados(
                {r.blocked_commit: r.culpados}, referencia
            )[r.blocked_commit]
            linha += f", depende de {', '.join(refs)}, fora desta versao"
        print(linha)
        print(
            "resolva e rode: monitor-versoes atualizar <versao> --repo <path> --continue"
        )
        return
    if r.status == AtualizarStatus.VAZIO:
        print(
            f"VAZIO em {r.blocked_commit[:8]}: a resolucao nao deixou alteracao "
            "nenhuma no alvo"
        )
        print(
            "confirme com: monitor-versoes atualizar <versao> --repo <path> --continue "
            "--allow-empty (entra como commit vazio, com o trailer -x)"
        )
        print(
            "ou descarte o commit com: monitor-versoes atualizar <versao> --repo <path> --abort"
        )
        return
    print("concluido")


def imprimir_consulta(chamados: list[ChamadoConsultado]) -> None:
    if not chamados:
        print("nenhum chamado registrado para esta versao")
        return
    for chamado in chamados:
        print(f"{chamado.chamado} [{chamado.estado.upper()}]")
        if chamado.sem_entrega is not None:
            print(f"  (sem entrega: {chamado.sem_entrega})")
        elif not chamado.commits:
            print("  (sem commits registrados)")
        for commit in chamado.commits:
            titulo = (
                commit.msg.splitlines()[0] if commit.msg else "mensagem indisponível"
            )
            titulo = textwrap.shorten(titulo, width=100, placeholder="…")
            print(f"  - {commit.hash_origem[:8]} {titulo}")


def imprimir_orfaos(orfaos: list[OrfaoDaVersao]) -> None:
    if not orfaos:
        print("sem orfaos")
        return
    for o in orfaos:
        print(linha_do_orfao(o))


def _escrever_progresso(progresso: Progresso, saida: TextIO) -> None:
    r"""Uma linha reescrita no lugar, em stderr.

    stderr e nao stdout porque a saida dos comandos e canalizavel (`motor
    consulta | grep`) — barra no meio do pipe quebraria quem consome.

    O `\x1b[K` apaga o resto da linha: sem ele, uma fase curta depois de uma
    longa ("gravando estado" depois de "commits dos chamados nas PRs
    12/48") deixa o rabo da anterior na tela.
    """
    contagem = f" {progresso.feito}/{progresso.total}" if progresso.total else ""
    saida.write(f"\r\x1b[K{progresso.fase}{contagem}")
    saida.flush()


def _relator_do_cli(
    *, desligado: bool, saida: TextIO | None = None
) -> RelatorProgresso:
    r"""Sem flag para ligar: liga sozinho em terminal, cala em pipe ou arquivo.

    Redirecionado, cada evento viraria uma linha com `\r` cru no log — e nao ha
    barra para ninguem ver. `--sem-progresso` existe para o caso em que o
    terminal e interativo mas a barra incomoda (script com `script -q`, CI com
    TTY alocado).
    """
    saida = sys.stderr if saida is None else saida
    if desligado or not saida.isatty():
        return silencioso
    return lambda progresso: _escrever_progresso(progresso, saida)


def _limpar_progresso(relator: RelatorProgresso, saida: TextIO | None = None) -> None:
    """Apaga a linha da barra antes da saida de verdade do comando."""
    if relator is silencioso:
        return
    saida = sys.stderr if saida is None else saida
    saida.write("\r\x1b[K")
    saida.flush()


def _travar(nome: str) -> Trava:
    caminho = carregar_config_repo(nome).caminho
    assert caminho is not None  # carregar_config_repo sempre o preenche
    return travar(nome, caminho)


def _trava_do_comando(
    args: argparse.Namespace,
) -> contextlib.AbstractContextManager[object]:
    """Lock do clone para os comandos que tocam worktree, checkpoint ou GC.

    As leituras (`consulta`, `verificar --auditar`, `reconstruir-estado`)
    rodam com o repo ocupado: decisão 032. A auditoria ainda respeita a
    atualização agendada, que a mataria no meio (decisão 047). O `apagar` trava
    sozinho, depois da confirmação, para não segurar o repo na pergunta.
    """
    if args.comando in {"criar", "atualizar"} or (
        args.comando == "verificar" and not args.auditar
    ):
        return _travar(args.repo)
    if args.comando == "verificar":
        exigir_sem_atualizacao()
    return contextlib.nullcontext()


def _confirmou(pergunta: str, esperado: str) -> bool:
    print(pergunta, end="", flush=True)
    # Entrada fechada lê "", que nunca é o esperado: sem resposta, não confirma.
    return sys.stdin.readline().strip().lower() == esperado


def _apagar(args: argparse.Namespace, deps: Deps) -> None:
    previa = previa_apagar(deps, args.versao)
    _limpar_progresso(deps.progresso)
    print(f"Apagar {args.versao} de {args.repo}")
    for linha in resumo_da_previa(previa):
        print(f"  {linha}")
    confirmou = (
        _confirmou(f"digite {args.versao} para confirmar: ", args.versao)
        if previa.exige_numero
        else _confirmou("apagar? [s/N] ", "s")
    )
    if not confirmou:
        raise ErroDeEntrada("nao confirmado - nada foi apagado")
    with _travar(args.repo):
        apagar_versao(deps, args.versao, previa.tip_remoto)
    _limpar_progresso(deps.progresso)
    print(f"versao {args.versao} apagada")


def _despachar(args: argparse.Namespace, deps: Deps) -> None:
    inicio = time.monotonic()
    if args.comando == "verificar":
        status = verificar(deps, args.versao, auditar=args.auditar)
        if args.auditar:
            print(f"auditoria da tag {args.versao} (snapshot nao alterado)")
        imprimir_status(status, deps.referencia)
    elif args.comando == "criar":
        imprimir_atualizacao(criar(deps, args.versao), deps.referencia)
    elif args.comando == "apagar":
        _apagar(args, deps)
    elif args.comando == "atualizar":
        if args.abortar:
            atualizar_abort(deps, args.versao)
            print("abortado")
        elif args.continuar:
            imprimir_atualizacao(
                atualizar_continue(deps, args.versao, allow_empty=args.allow_empty),
                deps.referencia,
            )
        else:
            imprimir_atualizacao(atualizar(deps, args.versao), deps.referencia)
    elif args.comando == "consulta":
        imprimir_consulta(consultar(deps, args.versao))
    else:  # orfaos, sem entrega e reconstruir-estado (argparse ja validou)
        _despachar_orfaos(args, deps)
    logging.debug(
        "comando '%s' concluido em %.3fs", args.comando, time.monotonic() - inicio
    )


def _despachar_orfaos(args: argparse.Namespace, deps: Deps) -> None:
    if args.comando == "orfaos":
        imprimir_orfaos(listar_orfaos(deps, args.versao))
    elif args.comando == "julgar-orfao":
        j = julgar_orfao(
            deps,
            args.versao,
            args.hash,
            None if args.nenhum else args.chamado,
            args.motivo,
        )
        print(f"julgado: {j.hash_origem[:8]} -> {j.chamado or 'nenhum'}")
    elif args.comando == "sem-entrega":
        chamados = listar_sem_entrega(deps, args.versao)
        print("\n".join(map(linha_sem_commits, chamados)) or "sem chamados sem commits")
    elif args.comando == "marcar-sem-entrega":
        marcar_sem_entrega(deps, args.versao, args.chamado, args.motivo)
        print(f"marcado sem entrega: {args.chamado}")
    elif args.comando == "desmarcar-sem-entrega":
        desmarcar_sem_entrega(deps, args.versao, args.chamado)
        print(f"desmarcado: {args.chamado}")
    else:  # reconstruir-estado (unico comando restante)
        resultado = reconstruir_estado(deps, args.versao)
        print(f"status: {resultado.status.name}, orfaos: {len(resultado.orfaos)}")
        for hash_ in resultado.orfaos:
            print(f"  - {hash_[:8]} (sem referencia de tarefa na mensagem)")
        if resultado.orfaos:
            print(
                f"julgue com: monitor-versoes julgar-orfao {args.versao} <hash> "
                f"--repo {args.repo} (--chamado ID | --nenhum) --motivo TEXTO"
            )


_SEM_AVISO = frozenset(
    {
        cli_daemon.COMANDO_DAEMON,
        COMANDO_TUI,
        COMANDO_INSCRICAO,
        COMANDO_DESINSTALAR,
        cli_instalacao.COMANDO_PLUGIN,
        cli_instalacao.COMANDO_ATUALIZAR_MOTOR,
        cli_instalacao.COMANDO_POS_REINSTALAR,
        atualizacao_agendada.COMANDO_EXECUTAR,
    }
)


def _avisar_versao_nova(args: argparse.Namespace) -> None:
    """Uma linha no stderr por versão nova; lê o cache e nunca espera a checagem."""
    try:
        if args.comando in _SEM_AVISO:
            return
        cache = novidades_do_cache()
        for n in cache.novidades if cache else ():
            print(linha_aviso(n), file=sys.stderr)
    except Exception:  # o aviso nunca derruba um comando
        pass


def _configurar_logging(debug: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if debug else logging.ERROR,
        format="%(asctime)s %(levelname)s %(threadName)s %(name)s: %(message)s"
        if debug
        else "%(levelname)s: %(message)s",
    )
    if debug:
        logging.getLogger("httpcore").setLevel(logging.WARNING)


def _ponte_do_serve() -> list[str]:
    """O serviço instalado por versões antigas ainda chama `serve --sem-navegador`."""
    # No macOS e no Windows a migração derrubaria o próprio serviço que nos chamou;
    # no Linux ela só regrava a unit. Falhar nela não pode impedir o daemon de subir.
    if sys.platform == agendador.Sistema.LINUX:
        try:
            servico.migrar_legado(
                agendador.Sistema.LINUX,
                Path.home(),
                servico.executavel_servico(),
                agendador.rodar_comando_do_sistema,
                servico.consultar_do_sistema,
            )
        except (MotorError, OSError) as e:
            # O logger do módulo, não `logging.warning`: este configuraria o root antes do `--debug`.
            logging.getLogger(__name__).warning("migração do serviço antigo: %s", e)
    return list(servico.ARGUMENTOS_SERVE)


def main(argv: list[str] | None = None) -> None:
    argv = list(sys.argv[1:] if argv is None else argv)
    # Antes do `.env` do cwd: os filhos do daemon reaplicam só o central (031).
    ambiente_filhos = dict(os.environ)
    if argv == list(servico.ARGUMENTOS_LEGADOS):
        argv = _ponte_do_serve()
    # ponytail: --version não depende do ambiente; só a forma isolada, que é a usada.
    if argv[:1] == ["--version"]:
        _build_parser().parse_args(argv)
    try:
        erro_central = _carregar_ambiente(argv)
    except MotorError as e:
        print(f"ERROR: {formatar_com_notas(e)}", file=sys.stderr)
        sys.exit(1)

    args = _build_parser().parse_args(argv)
    args.erro_central = erro_central
    args.ambiente_filhos = ambiente_filhos

    _configurar_logging(getattr(args, "debug", False))

    # Antes de abrir o banco: erro de flag nao depende de conexao, e conectar
    # primeiro esconderia a flag errada atras de um "banco inacessivel".
    if getattr(args, "fonte_flag", None) == "manual" and not args.lista_manual:
        print("--lista e obrigatorio quando --task-source=manual", file=sys.stderr)
        sys.exit(1)

    try:
        try:
            if args.comando == COMANDO_TUI:
                # Abre o estado só depois de montar a tela; a config antiga para antes.
                checar_backend()
                _iniciar_tui()
                return

            if args.comando in _SEM_BANCO:
                _SEM_BANCO[args.comando](args)
                return

            # A trava antes da sessão e do montar_deps (que já roda git no clone):
            # a recusa sai antes de tocar no clone e no banco.
            with _trava_do_comando(args), abrir_sessao() as sessao:
                relator = _relator_do_cli(
                    desligado=getattr(args, "sem_progresso", False)
                )
                deps = montar_deps(
                    args.repo,
                    sessao,
                    tasks=FonteTasks(args.fonte_flag, args.lista_manual),
                    progresso=relator,
                )
                try:
                    _despachar(args, deps)
                finally:
                    # No finally: erro no meio do comando tambem tem de limpar a
                    # linha, senao a mensagem de erro sai colada na barra.
                    _limpar_progresso(relator)
        except MotorError as e:
            logging.error(formatar_com_notas(e))
            sys.exit(CodigoSaida.ERRO)
        except Exception:
            logging.exception("Erro interno fatal (bug). Traceback completo:")
            sys.exit(1)
    finally:
        _avisar_versao_nova(args)


def main_inscricoes() -> None:
    """`monitor-versoes inscricao rodar` como executável sem console.

    É o que a tarefa agendada do Windows chama: o `.exe` de console piscaria uma
    janela a cada minuto. Sem console, `sys.stdout`/`sys.stderr` são `None`;
    `print`, `logging` e `argparse` já os toleram, e o teste confere.
    """
    main(["inscricao", AcaoInscricao.RODAR])


def main_serve() -> None:
    """Executável sem console: com argumentos é a tarefa de login; sem, o daemon, com o log em `serve.log`."""
    if sys.argv[1:]:
        main(sys.argv[1:])
        return
    log = Path(diretorio_dados()) / servico.ARQUIVO_LOG_SERVE
    log.parent.mkdir(parents=True, exist_ok=True)
    # Sem console não há stdout/stderr; "w" a cada subida mantém o log do tamanho de uma sessão.
    with (
        log.open("w", encoding="utf-8", buffering=1) as saida,
        contextlib.redirect_stdout(saida),
        contextlib.redirect_stderr(saida),
    ):
        main([*servico.ARGUMENTOS_SERVE])


if __name__ == "__main__":
    main()
