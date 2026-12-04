"""O que está instalado: plugins (entry points) e o registro do `uv tool`."""

from __future__ import annotations

import json
import re
import sys
import tomllib
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass, replace
from enum import StrEnum
from importlib.metadata import Distribution, EntryPoint, distribution, entry_points
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit
from urllib.request import url2pathname

from motor.config_edicao import GrupoPlugin
from motor.errors import ErroDeEntrada, OrigemRecusada

PACOTE_MOTOR = "monitor-versoes"
UV = "uv"
GIT = "git"
ARQUIVO_REGISTRO = "uv-receipt.toml"
# Versões do uv.lock exportadas (`make restricoes`): o `uv tool install` ignora o lock.
ARQUIVO_RESTRICOES = "restricoes.txt"
HOST_GITHUB = "github.com"
URL_RAW_GITHUB = "https://raw.githubusercontent.com"
REF_PADRAO = "HEAD"
ESQUEMA_ARQUIVO = "file"
ARQUIVO_DIRECT_URL = "direct_url.json"
PREFIXO_GIT = "git+"
PARAMETRO_REV = "rev"
PARAMETRO_SUBDIRETORIO = "subdirectory"
PASTA_PLUGINS = "plugins/"
# Ref que não muda sozinha: tag de versão ou SHA completo; o resto é branch.
TAG_VERSAO = re.compile(r"v(\d+)\.(\d+)\.(\d+)")
SHA_COMPLETO = re.compile(r"[0-9a-f]{40}")
_REF_FIXA = re.compile(f"{TAG_VERSAO.pattern}|{SHA_COMPLETO.pattern}")


class ArgUv(StrEnum):
    TOOL = "tool"
    INSTALL = "install"
    REINSTALL = "--reinstall"
    NO_SOURCES = "--no-sources"
    CONSTRAINTS = "--constraints"
    PYTHON = "--python"
    WITH = "--with"
    UPGRADE_PACKAGE = "--upgrade-package"
    DIR = "dir"
    BIN = "--bin"


class ArgGit(StrEnum):
    LS_REMOTE = "ls-remote"
    CONFIG = "config"
    GET = "--get"


class TipoOrigem(StrEnum):
    GIT = "git"
    INDICE = "índice"
    EMBUTIDO = "embutido"
    LOCAL = "local"


class ChaveRegistro(StrEnum):
    TOOL = "tool"
    PYTHON = "python"
    REQUISITOS = "requirements"
    NOME = "name"
    GIT = "git"
    EXTRAS = "extras"
    ESPECIFICADOR = "specifier"
    DIRETORIO = "directory"
    EDITAVEL = "editable"
    CAMINHO = "path"
    URL = "url"


_FONTES_SEM_SUPORTE = (
    ChaveRegistro.EDITAVEL,
    ChaveRegistro.CAMINHO,
    ChaveRegistro.URL,
)


class ChaveDirectUrl(StrEnum):
    URL = "url"
    VCS = "vcs_info"
    DIR = "dir_info"
    REVISAO = "requested_revision"
    COMMIT = "commit_id"
    SUBDIRETORIO = PARAMETRO_SUBDIRETORIO


@dataclass(frozen=True)
class Origem:
    tipo: TipoOrigem
    url: str | None = None  # git: sem o "git+"; local: o caminho
    ref: str | None = None  # tag ou commit pedido; None = solta (segue a branch)
    commit: str | None = None  # commit instalado (direct_url.json)
    subdiretorio: str | None = None


@dataclass(frozen=True)
class PluginInstalado:
    grupo: GrupoPlugin
    nome: str
    pacote: str
    versao: str
    origem: Origem


@dataclass(frozen=True)
class Requisito:
    nome: str
    git: str | None = None
    ref: str | None = None
    extras: tuple[str, ...] = ()
    especificador: str | None = None
    subdiretorio: str | None = None
    diretorio: str | None = None  # caminho absoluto da pasta local


@dataclass(frozen=True)
class Registro:
    motor: Requisito
    plugins: tuple[Requisito, ...]
    python: str | None = None


def _pontos_do_grupo(grupo: str) -> Iterable[EntryPoint]:
    return entry_points(group=grupo)


def origem_do_pacote(dist: Distribution) -> Origem:
    bruto = dist.read_text(ARQUIVO_DIRECT_URL)
    if bruto is None:
        return Origem(TipoOrigem.INDICE)
    dados = json.loads(bruto)
    vcs = dados.get(ChaveDirectUrl.VCS)
    if vcs is not None:
        return Origem(
            TipoOrigem.GIT,
            url=dados.get(ChaveDirectUrl.URL),
            ref=vcs.get(ChaveDirectUrl.REVISAO),
            commit=vcs.get(ChaveDirectUrl.COMMIT),
            subdiretorio=dados.get(ChaveDirectUrl.SUBDIRETORIO),
        )
    if ChaveDirectUrl.DIR in dados:
        url = dados.get(ChaveDirectUrl.URL)
        return Origem(
            TipoOrigem.LOCAL, url=unquote(urlsplit(url).path) if url else None
        )
    return Origem(TipoOrigem.INDICE)


def url_do_motor() -> str | None:
    origem = origem_do_pacote(distribution(PACOTE_MOTOR))
    return origem.url if origem.tipo is TipoOrigem.GIT else None


def _sem_sufixo(url: str) -> str:
    return url.rstrip("/").removesuffix(".git")


def do_repo_do_motor(
    url: str | None, subdiretorio: str | None, url_motor: str | None
) -> bool:
    return (
        url is not None
        and url_motor is not None
        and subdiretorio is not None
        and subdiretorio.startswith(PASTA_PLUGINS)
        and _sem_sufixo(url) == _sem_sufixo(url_motor)
    )


def plugins_instalados(
    pontos: Callable[[str], Iterable[EntryPoint]] = _pontos_do_grupo,
) -> list[PluginInstalado]:
    achados = []
    for grupo in GrupoPlugin:
        for ep in pontos(grupo):
            assert ep.dist is not None
            pacote = ep.dist.metadata["Name"]
            origem = (
                Origem(TipoOrigem.EMBUTIDO)
                if pacote == PACOTE_MOTOR
                else origem_do_pacote(ep.dist)
            )
            achados.append(
                PluginInstalado(grupo, ep.name, pacote, ep.dist.version, origem)
            )
    return sorted(achados, key=lambda p: (p.grupo, p.nome))


def origens_instaladas() -> dict[str, Origem]:
    """Origem de cada pacote instalado; a do motor vem do próprio metadado."""
    origens = {p.pacote: p.origem for p in plugins_instalados()}
    origens[PACOTE_MOTOR] = origem_do_pacote(distribution(PACOTE_MOTOR))
    return origens


def _requisito(linha: Mapping[str, object]) -> Requisito:
    nome = str(linha[ChaveRegistro.NOME])
    if any(chave in linha for chave in _FONTES_SEM_SUPORTE):
        raise OrigemRecusada(
            f"{nome} veio de arquivo, editável ou URL de arquivo; as ações de "
            "plugin só lidam com pasta local, origem git ou nome publicado"
        )
    bruto = linha.get(ChaveRegistro.GIT)
    git = ref = subdiretorio = None
    if isinstance(bruto, str):
        partes = urlsplit(bruto)
        resto = []
        for chave, valor in parse_qsl(partes.query):
            if chave == PARAMETRO_REV:
                ref = valor
            elif chave == PARAMETRO_SUBDIRETORIO:
                subdiretorio = valor
            else:
                resto.append((chave, valor))
        git = partes._replace(query=urlencode(resto)).geturl()
    espec = linha.get(ChaveRegistro.ESPECIFICADOR)
    extras = linha.get(ChaveRegistro.EXTRAS) or []
    if not isinstance(extras, list):
        raise TypeError(f"{nome}: {ChaveRegistro.EXTRAS} não é lista")
    diretorio = linha.get(ChaveRegistro.DIRETORIO)
    return Requisito(
        nome=nome,
        diretorio=str(diretorio) if diretorio is not None else None,
        git=git,
        ref=ref,
        extras=tuple(map(str, extras)),
        especificador=str(espec) if espec is not None else None,
        subdiretorio=subdiretorio,
    )


def ler_registro(prefixo: Path = Path(sys.prefix)) -> Registro | None:
    arquivo = prefixo / ARQUIVO_REGISTRO
    if not arquivo.is_file():
        return None
    try:
        tool = tomllib.loads(arquivo.read_text())[ChaveRegistro.TOOL]
        todos = [_requisito(linha) for linha in tool[ChaveRegistro.REQUISITOS]]
        python = tool.get(ChaveRegistro.PYTHON)
    except (ValueError, LookupError, TypeError, AttributeError) as e:
        raise ErroDeEntrada(f"{arquivo}: registro do uv ilegível ({e})") from e
    motor = next((r for r in todos if r.nome == PACOTE_MOTOR), None)
    if motor is None:
        return None
    return Registro(motor, tuple(r for r in todos if r is not motor), python)


def normalizar(nome: str) -> str:
    """Nome de pacote na forma da PEP 503: o registro e o METADATA grafam diferente."""
    return re.sub(r"[-_.]+", "-", nome).lower()


def ref_fixa(ref: str) -> bool:
    return _REF_FIXA.fullmatch(ref) is not None


def fixar_soltos(reg: Registro, commits: Mapping[str, str]) -> Registro:
    por_nome = {normalizar(nome): commit for nome, commit in commits.items()}

    def fixar(r: Requisito) -> Requisito:
        commit = por_nome.get(normalizar(r.nome))
        if r.git is None or commit is None:
            return r
        if r.ref is not None and ref_fixa(r.ref):
            return r
        return replace(r, ref=commit)

    return replace(
        reg, motor=fixar(reg.motor), plugins=tuple(fixar(p) for p in reg.plugins)
    )


def _escrever(r: Requisito) -> str:
    extras = f"[{','.join(r.extras)}]" if r.extras else ""
    if r.git is not None:
        ref = f"@{r.ref}" if r.ref else ""
        sub = f"#{PARAMETRO_SUBDIRETORIO}={r.subdiretorio}" if r.subdiretorio else ""
        return f"{r.nome}{extras} @ {PREFIXO_GIT}{r.git}{ref}{sub}"
    if r.diretorio is not None:
        return f"{r.nome}{extras} @ {Path(r.diretorio).as_uri()}"
    return f"{r.nome}{extras}{r.especificador or ''}"


def restricoes_do_motor(motor: Requisito) -> str | None:
    """As restrições da mesma ref do motor; None onde não há como achá-las."""
    if motor.diretorio is not None:
        local: Path | None = Path(motor.diretorio)
    elif motor.git is not None:
        partes = urlsplit(motor.git)
        if partes.hostname == HOST_GITHUB:
            repo = partes.path.removesuffix(".git").strip("/")
            ref = motor.ref or REF_PADRAO
            return f"{URL_RAW_GITHUB}/{repo}/{ref}/{ARQUIVO_RESTRICOES}"
        # ponytail: repo local (dev e CI) usa a árvore de trabalho, não a ref; outro
        # host fica sem restrições até alguém instalar o motor de lá.
        local = (
            Path(url2pathname(partes.path))
            if partes.scheme == ESQUEMA_ARQUIVO
            else None
        )
    else:
        local = None
    if local is None or not (local / ARQUIVO_RESTRICOES).is_file():
        return None
    return str(local / ARQUIVO_RESTRICOES)


def comando_reinstalar(reg: Registro) -> list[str]:
    for r in (reg.motor, *reg.plugins):
        if r.diretorio is not None and not Path(r.diretorio).is_dir():
            raise ErroDeEntrada(
                f"{r.nome}: a pasta {r.diretorio} não existe mais; restaure-a "
                f"ou rode `{PACOTE_MOTOR} plugin remover {r.nome}`"
            )
    # O `[tool.uv.sources]` de um plugin (ex.: motor @main para dev) colidiria com a ref do motor.
    comando = [UV, ArgUv.TOOL, ArgUv.INSTALL, ArgUv.REINSTALL, ArgUv.NO_SOURCES]
    if reg.python:
        comando += [ArgUv.PYTHON, reg.python]
    if restricoes := restricoes_do_motor(reg.motor):
        comando += [ArgUv.CONSTRAINTS, restricoes]
    comando.append(_escrever(reg.motor))
    for plugin in reg.plugins:
        comando += [ArgUv.WITH, _escrever(plugin)]
    return comando


def registro_para_json(reg: Registro) -> str:
    return json.dumps(asdict(reg))


def _requisito_de_json(campos: dict[str, Any]) -> Requisito:
    r = Requisito(**campos)
    # O JSON devolve os extras como lista.
    return replace(r, extras=tuple(r.extras))


def registro_de_json(texto: str) -> Registro:
    d = json.loads(texto)
    return Registro(
        motor=_requisito_de_json(d["motor"]),
        plugins=tuple(map(_requisito_de_json, d["plugins"])),
        python=d["python"],
    )
