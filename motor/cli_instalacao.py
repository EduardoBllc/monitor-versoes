"""Comandos `plugin` e `atualizar-motor`: reinstalam o `uv tool` a partir do registro."""

from __future__ import annotations

import argparse
import re
import shlex
import shutil
import subprocess
import sys
from contextlib import nullcontext
from dataclasses import replace
from enum import StrEnum
from itertools import groupby
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from motor import agendador, ajudante, console, servico
from motor.agendador import Sistema
from motor.cli_daemon import COMANDO_DAEMON, AcaoDaemon
from motor.config import diretorio_cache
from motor.errors import (
    AtualizacaoPendente,
    BackendIndisponivel,
    CodigoSaida,
    ErroDeEntrada,
    MotorError,
    OrigemRecusada,
    RepoOcupado,
)
from motor.instalacao import (
    PACOTE_MOTOR,
    PARAMETRO_SUBDIRETORIO,
    PREFIXO_GIT,
    SHA_COMPLETO,
    UV,
    ArgUv,
    Origem,
    Registro,
    Requisito,
    TipoOrigem,
    comando_reinstalar,
    do_repo_do_motor,
    fixar_soltos,
    ler_registro,
    normalizar,
    origens_instaladas,
    plugins_instalados,
    ref_fixa,
    url_do_motor,
)
from motor.novidades import (
    ARQUIVO_CACHE,
    TAMANHO_COMMIT_CURTO,
    linha_aviso,
    ls_remote,
    novidade,
    novidades_para_exibir,
    ref_mais_nova,
    rodar_git,
)
from motor.trava import (
    NOME_TRAVA_REINSTALACAO,
    Trava,
    caminho_trava_agendada,
    caminho_trava_reinstalacao,
    ocupado,
    tomar_dono,
)

COMANDO_PLUGIN = "plugin"
COMANDO_ATUALIZAR_MOTOR = "atualizar-motor"
COMANDO_POS_REINSTALAR = "pos-reinstalar"
URL_INSTALAR_UV = "https://docs.astral.sh/uv/getting-started/installation/"
LEMBRETE_REINICIAR = (
    f"Se o daemon estiver rodando, use `{servico.EXECUTAVEL} {COMANDO_DAEMON} "
    f"{AcaoDaemon.REINICIAR}`."
)
LEMBRETE_INICIAR = f"Use `{servico.EXECUTAVEL} {COMANDO_DAEMON} {AcaoDaemon.INICIAR}`."
# `git@host:caminho`: o git aceita, o `uv` só aceita como `ssh://git@host/caminho`.
_SCP = re.compile(r"([^@/:]+@[^/:]+):(?!//)(.+)")
_SEPARADORES = ("/", "\\", ":")


class AcaoPlugin(StrEnum):
    LISTAR = "listar"
    INSTALAR = "instalar"
    REMOVER = "remover"
    ATUALIZAR = "atualizar"


def executar_uv(cmd: list[str]) -> int:
    return subprocess.run(
        cmd, check=False, creationflags=console.FLAGS_SEM_JANELA
    ).returncode


def _ref_curta(ref: str | None) -> str:
    if ref and SHA_COMPLETO.fullmatch(ref):
        return ref[:TAMANHO_COMMIT_CURTO]
    return ref or ""


def _descrever(origem: Origem, url_motor: str | None) -> str:
    if origem.tipo is TipoOrigem.GIT:
        if do_repo_do_motor(origem.url, origem.subdiretorio, url_motor):
            ref = _ref_curta(origem.ref or origem.commit)
            return f"repo do motor ({origem.subdiretorio}) {ref}"
        return f"git {origem.url}@{_ref_curta(origem.ref or origem.commit)}"
    if origem.tipo is TipoOrigem.LOCAL:
        return f"{origem.tipo} {origem.url}"
    return str(origem.tipo)


def _listar() -> None:
    todas = novidades_para_exibir()
    for n in todas:
        if n.pacote == PACOTE_MOTOR:
            print(linha_aviso(n))
    novas = {normalizar(n.pacote): n.nova for n in todas}
    url_motor = url_do_motor()
    for grupo, plugins in groupby(plugins_instalados(), key=lambda p: p.grupo):
        print(grupo.name.lower())
        for p in plugins:
            nova = novas.get(normalizar(p.pacote))
            # O embutido é o motor: a versão nova dele já saiu na primeira linha.
            embutido = p.origem.tipo is TipoOrigem.EMBUTIDO
            seta = f" → {nova}" if nova and not embutido else ""
            print(
                f"  {p.nome}: {p.pacote} {p.versao}, {_descrever(p.origem, url_motor)}{seta}"
            )


def _preparar() -> tuple[Registro, dict[str, Origem]]:
    reg = ler_registro()
    if reg is None:
        raise ErroDeEntrada(
            f"o {PACOTE_MOTOR} não está instalado como `uv tool` (checkout de "
            "desenvolvimento ou `uv run`); aqui, plugins e atualização são pelo "
            "próprio git e `uv sync`"
        )
    if shutil.which(UV) is None:
        raise ErroDeEntrada(
            f"`uv` não encontrado no PATH; instale-o: {URL_INSTALAR_UV}"
        )
    origens = origens_instaladas()
    commits = {nome: o.commit for nome, o in origens.items() if o.commit}
    return fixar_soltos(reg, commits), origens


def _de_fora(reg: Registro, pacote: str) -> Requisito:
    if normalizar(pacote) == PACOTE_MOTOR:
        raise ErroDeEntrada(f"{pacote} é embutido no {PACOTE_MOTOR}; não se remove")
    achado = next(
        (p for p in reg.plugins if normalizar(p.nome) == normalizar(pacote)), None
    )
    if achado is None:
        raise ErroDeEntrada(
            f"{pacote} não instalado; veja `{PACOTE_MOTOR} plugin listar`"
        )
    return achado


def _mudancas(antes: Registro, depois: Registro) -> list[str]:
    de = {normalizar(r.nome): r for r in (antes.motor, *antes.plugins)}
    para = {normalizar(r.nome): r for r in (depois.motor, *depois.plugins)}
    linhas = []
    for nome, r in para.items():
        novo = _ref_curta(r.ref) or r.especificador or ""
        if nome not in de:
            linhas.append(
                f"  {r.nome}: instalado ({novo})" if novo else f"  {r.nome}: instalado"
            )
            continue
        velho = _ref_curta(de[nome].ref) or de[nome].especificador or ""
        if velho != novo:
            linhas.append(f"  {r.nome}: {velho} → {novo}")
    linhas += [f"  {r.nome}: removido" for nome, r in de.items() if nome not in para]
    return linhas


def _depois_do_uv(antes: Registro) -> None:
    # O aviso guardado descreve a instalação que acabou de ser trocada.
    (Path(diretorio_cache()) / ARQUIVO_CACHE).unlink(missing_ok=True)
    depois = ler_registro()
    for linha in _mudancas(antes, depois) if depois else []:
        print(linha)


def pos_reinstalar(_args: argparse.Namespace) -> None:
    _depois_do_uv(ajudante.ler_antes())
    if not _reinstala_pelo_ajudante():
        return
    # Roda com o motor novo; o ajudante que nos chamou pode ser o antigo, que só conhece a tarefa legada.
    try:
        servico.migrar_legado(
            Sistema.WINDOWS,
            Path.home(),
            servico.executavel_servico(),
            agendador.rodar_comando_do_sistema,
            servico.consultar_do_sistema,
        )
    except MotorError as e:
        print(
            f"Não deu para trocar o serviço antigo pelo daemon ({e}). {LEMBRETE_INICIAR}"
        )


def _reinstala_pelo_ajudante() -> bool:
    # O `uv` não troca o ambiente com um processo dele vivo, nem este.
    return sys.platform == Sistema.WINDOWS


def _travar_reinstalacao() -> Trava:
    try:
        trava = tomar_dono(NOME_TRAVA_REINSTALACAO, caminho_trava_reinstalacao())
    except RepoOcupado:
        raise AtualizacaoPendente() from None
    # Depois de tomar a própria trava, como em `travar`: na ordem inversa, o
    # daemon poderia agendar entre a conferência e o lock.
    try:
        if ocupado(caminho_trava_agendada()):
            raise AtualizacaoPendente()
    except BaseException:
        trava.soltar()
        raise
    return trava


def _reinstalar(antes: Registro, cmd: list[str], *, agendada: bool = False) -> None:
    # Com `agendada`, quem chama (o executor da atualização) já segura as duas travas.
    with nullcontext() if agendada else _travar_reinstalacao():
        _reinstalar_travado(antes, cmd, agendada)


def _reinstalar_travado(antes: Registro, cmd: list[str], agendada: bool) -> None:
    if _reinstala_pelo_ajudante():
        # O ajudante toma o `reinstalacao.lock` quando este processo sai.
        if not agendada:
            ajudante.entregar(antes, cmd)
            print("A reinstalação continua num processo à parte, neste console.")
            return
        # O ajudante escreve no mesmo `saida.log`: o que está no buffer vai antes.
        sys.stdout.flush()
        sys.stderr.flush()
        ajudante.entregar(antes, cmd, saida=sys.stdout, agendada=True)
        print("A reinstalação continua no ajudante do Windows.")
        return
    if executar_uv(cmd) != 0:
        print(
            "A reinstalação falhou (o erro do uv está acima). Para tentar à mão:\n"
            f"  {shlex.join(cmd)}",
            file=sys.stderr,
        )
        sys.exit(CodigoSaida.ERRO)
    _depois_do_uv(antes)
    try:
        if not servico.apos_reinstalar(
            Path.home(),
            agendador.rodar_comando_do_sistema,
            servico.consultar_do_sistema,
        ):
            print(LEMBRETE_REINICIAR)
    except BackendIndisponivel as e:
        # A reinstalação já deu certo; o reinício é só conveniência.
        print(f"Não deu para reiniciar o daemon ({e}). {LEMBRETE_REINICIAR}")


def _instalar(reg: Registro, origem: str) -> list[str]:
    url = origem.removeprefix(PREFIXO_GIT)
    if scp := _SCP.fullmatch(url):
        url = f"ssh://{scp[1]}/{scp[2]}"
    if "://" not in url:
        # Nome publicado não tem barra, ":" nem começa com ponto (PEP 508).
        if origem.startswith((".", "~")) or any(c in origem for c in _SEPARADORES):
            pasta = Path(origem).expanduser().resolve()
            if not pasta.is_dir():
                raise ErroDeEntrada(
                    f"{origem}: não é uma pasta; instale de uma pasta local, de "
                    "uma URL git (https://… ou git@…) ou pelo nome publicado"
                )
            return [*comando_reinstalar(reg), ArgUv.WITH, str(pasta)]
        return comando_reinstalar(
            replace(reg, plugins=(*reg.plugins, Requisito(origem)))
        )
    # O "@" do usuário (git@host) fica no netloc; só o do caminho é ref.
    partes = urlsplit(url)
    fragmento = f"#{partes.fragment}" if partes.fragment else ""
    subdiretorio = dict(parse_qsl(partes.fragment)).get(PARAMETRO_SUBDIRETORIO)
    partes = partes._replace(fragment="")
    caminho, arroba, ref_pedida = partes.path.rpartition("@")
    sem_ref = partes._replace(path=caminho if arroba else partes.path).geturl()
    do_motor = reg.motor.ref is not None and do_repo_do_motor(
        sem_ref, subdiretorio, url_do_motor()
    )
    ref: str | None = ref_pedida
    if do_motor:
        # O plugin do repo do motor anda com a tag do motor, não com a mais nova.
        ref = reg.motor.ref
        if arroba and ref_pedida != ref:
            raise ErroDeEntrada(
                f"{ref_pedida}: o plugin do repo do motor segue a tag do motor "
                f"({ref}); omita o @ref ou use {ref}"
            )
        url = sem_ref
    elif arroba:
        if not ref_fixa(ref_pedida):
            raise ErroDeEntrada(
                f"ref `{ref_pedida}`: use uma tag vX.Y.Z ou um commit completo, "
                "para a origem ficar fixada"
            )
        url = partes._replace(path=caminho).geturl()
    else:
        url = partes.geturl()
        saida = ls_remote(url, rodar_git)
        ref = ref_mais_nova(saida) if saida else None
        if ref is None:
            raise ErroDeEntrada(
                f"não consegui ler {url}: sem rede, sem acesso ou não é um "
                "repositório git"
            )
    # Sem nome: o `uv` descobre o pacote e o grava no registro.
    return [
        *comando_reinstalar(reg),
        ArgUv.WITH,
        f"{PREFIXO_GIT}{url}@{ref}{fragmento}",
    ]


def _atualizar(
    reg: Registro,
    origens: dict[str, Origem],
    nomes: set[str],
    pedido: bool,
    *,
    agendada: bool = False,
) -> bool:
    """Reinstala o que tem versão nova entre `nomes`; `False` se não havia nada."""
    publicados: list[str] = []
    sem_resposta: list[str] = []
    url_motor = url_do_motor()

    def do_motor(r: Requisito) -> bool:
        return do_repo_do_motor(r.git, r.subdiretorio, url_motor)

    def alvo(r: Requisito) -> Requisito:
        if normalizar(r.nome) not in nomes or do_motor(r):
            return r
        if r.git is None:
            # Sem checagem no índice: contá-lo sempre impediria o "tudo em dia".
            if pedido:
                publicados.append(r.nome)
            return r
        saida = ls_remote(r.git, rodar_git)
        if saida is None:
            print(f"Sem resposta de {r.git}; {r.nome} fica como está.", file=sys.stderr)
            sem_resposta.append(r.nome)
            return r
        if novidade(r, origens, saida) is None:
            return r
        return replace(r, ref=ref_mais_nova(saida))

    novo = replace(reg, motor=alvo(reg.motor), plugins=tuple(map(alvo, reg.plugins)))
    if normalizar(PACOTE_MOTOR) in nomes and novo.motor.ref is not None:
        novo = replace(
            novo,
            plugins=tuple(
                replace(p, ref=novo.motor.ref) if do_motor(p) else p
                for p in novo.plugins
            ),
        )
    if novo == reg and not publicados:
        print(
            "Nada a reinstalar."
            if sem_resposta
            else "Está tudo em dia; nada a reinstalar."
        )
        return False
    extras = [arg for nome in publicados for arg in (ArgUv.UPGRADE_PACKAGE, nome)]
    _reinstalar(reg, [*comando_reinstalar(novo), *extras], agendada=agendada)
    return True


def plugin(args: argparse.Namespace) -> None:
    acao = AcaoPlugin(args.acao_plugin)
    if acao is AcaoPlugin.LISTAR:
        _listar()
        return
    reg, origens = _preparar()
    match acao:
        case AcaoPlugin.INSTALAR:
            _reinstalar(reg, _instalar(reg, args.origem))
        case AcaoPlugin.REMOVER:
            removido = _de_fora(reg, args.pacote)
            restantes = tuple(p for p in reg.plugins if p is not removido)
            _reinstalar(reg, comando_reinstalar(replace(reg, plugins=restantes)))
        case AcaoPlugin.ATUALIZAR:
            pedidos = [_de_fora(reg, args.pacote)] if args.pacote else reg.plugins
            url_motor = url_do_motor()
            do_motor = [
                p for p in pedidos if do_repo_do_motor(p.git, p.subdiretorio, url_motor)
            ]
            for p in do_motor:
                print(
                    f"{p.nome} acompanha o motor; atualize-o com "
                    f"`{PACOTE_MOTOR} {COMANDO_ATUALIZAR_MOTOR}`."
                )
            if pedidos and len(do_motor) == len(pedidos):
                return
            _atualizar(
                reg,
                origens,
                {normalizar(p.nome) for p in pedidos if p not in do_motor},
                pedido=bool(args.pacote),
            )


def atualizar_motor(_args: argparse.Namespace) -> None:
    try:
        reg, origens = _preparar()
        if reg.motor.git is None:
            raise OrigemRecusada(
                f"o {PACOTE_MOTOR} não veio de um repositório git; atualize-o "
                "por onde o instalou"
            )
    except OrigemRecusada as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(CodigoSaida.ORIGEM_RECUSADA)
    todos = (reg.motor, *reg.plugins)
    _atualizar(reg, origens, {normalizar(r.nome) for r in todos}, pedido=False)


def adicionar_parsers(
    sub: argparse._SubParsersAction[argparse.ArgumentParser],
) -> None:
    p_plugin = sub.add_parser(COMANDO_PLUGIN, help="lista, instala e atualiza plugins")
    acoes = p_plugin.add_subparsers(dest="acao_plugin", required=True, metavar="acao")
    acoes.add_parser(AcaoPlugin.LISTAR, help="lista os plugins instalados, por grupo")
    acoes.add_parser(AcaoPlugin.INSTALAR, help="instala um plugin").add_argument(
        "origem",
        help="nome publicado ou URL git (https://… ou git@…), com @ref opcional",
    )
    acoes.add_parser(AcaoPlugin.REMOVER, help="remove um plugin").add_argument(
        "pacote", help="pacote, como o `plugin listar` mostra"
    )
    acoes.add_parser(AcaoPlugin.ATUALIZAR, help="atualiza os plugins").add_argument(
        "pacote", nargs="?", help="só este pacote (padrão: todos os de fora)"
    )
    sub.add_parser(COMANDO_POS_REINSTALAR)  # interno do ajudante do Windows: sem help
    sub.add_parser(
        COMANDO_ATUALIZAR_MOTOR,
        help="leva o motor à release mais nova e atualiza os plugins",
    )
