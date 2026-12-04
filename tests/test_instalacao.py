from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from motor.config_edicao import GrupoPlugin
from motor.errors import ErroDeEntrada, OrigemRecusada
from motor.instalacao import (
    ARQUIVO_REGISTRO,
    ARQUIVO_RESTRICOES,
    PACOTE_MOTOR,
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
    origem_do_pacote,
    plugins_instalados,
    registro_de_json,
    registro_para_json,
    restricoes_do_motor,
)

URL_MOTOR = "https://github.com/EduardoBllc/monitor-versoes"
PLUGIN = "monitor-versoes-extra"
URL_PLUGIN = "https://github.com/EduardoBllc/monitor-versoes-extra"
TAG = "v0.2.0"
SUBDIR_JIRA = "plugins/jira"
RAW_MOTOR = "https://raw.githubusercontent.com/EduardoBllc/monitor-versoes"
EXTRAS = ("anthropic", "dev")

# Formato real do `uv tool install`: a revisão vai na própria URL, em `?rev=`.
RECIBO = f"""\
[tool]
requirements = [
    {{ name = "{PACOTE_MOTOR}", extras = ["anthropic"], git = "{URL_MOTOR}?rev={TAG}" }},
    {{ name = "{PLUGIN}", git = "{URL_PLUGIN}" }},
    {{ name = "six", specifier = ">=1.10" }},
]
"""


def test_registro_ida_e_volta_preserva_extra_e_plugins(tmp_path: Path) -> None:
    (tmp_path / ARQUIVO_REGISTRO).write_text(RECIBO)
    reg = ler_registro(tmp_path)
    assert reg is not None
    assert comando_reinstalar(reg) == [
        UV,
        ArgUv.TOOL,
        ArgUv.INSTALL,
        ArgUv.REINSTALL,
        ArgUv.NO_SOURCES,
        ArgUv.CONSTRAINTS,
        f"{RAW_MOTOR}/{TAG}/{ARQUIVO_RESTRICOES}",
        f"{PACOTE_MOTOR}[anthropic] @ git+{URL_MOTOR}@{TAG}",
        ArgUv.WITH,
        f"{PLUGIN} @ git+{URL_PLUGIN}",
        ArgUv.WITH,
        "six>=1.10",
    ]


def test_ler_registro_fora_de_uv_tool(tmp_path: Path) -> None:
    assert ler_registro(tmp_path) is None


def test_fixar_soltos_usa_o_commit_instalado(tmp_path: Path) -> None:
    (tmp_path / ARQUIVO_REGISTRO).write_text(RECIBO)
    reg = ler_registro(tmp_path)
    assert reg is not None
    fixado = fixar_soltos(reg, {PLUGIN: "abc123", PACOTE_MOTOR: "zzz"})
    assert fixado.plugins[0] == Requisito(PLUGIN, git=URL_PLUGIN, ref="abc123")
    assert fixado.motor.ref == TAG


class DistFalsa:
    def __init__(self, direct_url: dict[str, Any] | None) -> None:
        self._texto = None if direct_url is None else json.dumps(direct_url)

    def read_text(self, nome: str) -> str | None:
        return self._texto


@pytest.mark.parametrize(
    ("direct_url", "esperado"),
    [
        (
            {
                "url": URL_PLUGIN,
                "vcs_info": {
                    "vcs": "git",
                    "requested_revision": TAG,
                    "commit_id": "abc123",
                },
            },
            Origem(TipoOrigem.GIT, url=URL_PLUGIN, ref=TAG, commit="abc123"),
        ),
        (
            {"url": URL_PLUGIN, "vcs_info": {"vcs": "git", "commit_id": "abc123"}},
            Origem(TipoOrigem.GIT, url=URL_PLUGIN, commit="abc123"),
        ),
        (
            {
                "url": URL_MOTOR,
                "vcs_info": {"vcs": "git", "commit_id": "abc123"},
                "subdirectory": SUBDIR_JIRA,
            },
            Origem(
                TipoOrigem.GIT, url=URL_MOTOR, commit="abc123", subdiretorio=SUBDIR_JIRA
            ),
        ),
        (None, Origem(TipoOrigem.INDICE)),
        ({"url": "file:///x/p", "dir_info": {}}, Origem(TipoOrigem.LOCAL, url="/x/p")),
    ],
)
def test_origem_do_pacote(direct_url: dict[str, Any] | None, esperado: Origem) -> None:
    assert origem_do_pacote(DistFalsa(direct_url)) == esperado  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("url", "subdiretorio", "esperado"),
    [
        (URL_MOTOR, SUBDIR_JIRA, True),
        (f"{URL_MOTOR}.git", SUBDIR_JIRA, True),
        (f"{URL_MOTOR}/", SUBDIR_JIRA, True),
        (f"{URL_MOTOR}.git/", SUBDIR_JIRA, True),
        (URL_PLUGIN, SUBDIR_JIRA, False),
        (URL_MOTOR, "docs/jira", False),
        (URL_MOTOR, None, False),
        (None, SUBDIR_JIRA, False),
    ],
)
def test_do_repo_do_motor(
    url: str | None, subdiretorio: str | None, esperado: bool
) -> None:
    assert do_repo_do_motor(url, subdiretorio, URL_MOTOR) is esperado


def _ponto(grupo: str, nome: str, pacote: str, versao: str) -> SimpleNamespace:
    dist = DistFalsa(None)
    dist.metadata = {"Name": pacote}  # type: ignore[attr-defined]
    dist.version = versao  # type: ignore[attr-defined]
    return SimpleNamespace(group=grupo, name=nome, dist=dist)


def test_plugins_instalados_marca_embutidos() -> None:
    todos = [
        _ponto(GrupoPlugin.PRS, "gh", "outro-pacote", "2.0"),
        _ponto(GrupoPlugin.PRS, "bb", PACOTE_MOTOR, "0.2.0"),
        _ponto(GrupoPlugin.ESQUEMAS, "x", PACOTE_MOTOR, "0.2.0"),
    ]
    achados = plugins_instalados(lambda g: [p for p in todos if p.group == g])  # type: ignore[misc]
    assert [(p.grupo, p.nome, p.origem.tipo) for p in achados] == [
        (GrupoPlugin.ESQUEMAS, "x", TipoOrigem.EMBUTIDO),
        (GrupoPlugin.PRS, "bb", TipoOrigem.EMBUTIDO),
        (GrupoPlugin.PRS, "gh", TipoOrigem.INDICE),
    ]
    assert achados[2].pacote == "outro-pacote"
    assert achados[2].versao == "2.0"


def test_registro_preserva_subdiretorio_e_python(tmp_path: Path) -> None:
    (tmp_path / ARQUIVO_REGISTRO).write_text(
        f"""\
[tool]
requirements = [
    {{ name = "{PACOTE_MOTOR}", git = "{URL_MOTOR}?rev={TAG}" }},
    {{ name = "mono", git = "{URL_PLUGIN}?subdirectory=sub%2Fpk&rev={TAG}" }},
]
python = "3.12"
"""
    )
    reg = ler_registro(tmp_path)
    assert reg is not None
    assert comando_reinstalar(reg) == [
        UV,
        ArgUv.TOOL,
        ArgUv.INSTALL,
        ArgUv.REINSTALL,
        ArgUv.NO_SOURCES,
        ArgUv.PYTHON,
        "3.12",
        ArgUv.CONSTRAINTS,
        f"{RAW_MOTOR}/{TAG}/{ARQUIVO_RESTRICOES}",
        f"{PACOTE_MOTOR} @ git+{URL_MOTOR}@{TAG}",
        ArgUv.WITH,
        f"mono @ git+{URL_PLUGIN}@{TAG}#subdirectory=sub/pk",
    ]


@pytest.mark.parametrize("ref", ["main", "v1.2", "abc123", None])
def test_fixar_soltos_trata_branch_como_solta(ref: str | None) -> None:
    reg = Registro(
        Requisito(PACOTE_MOTOR, git=URL_MOTOR, ref=TAG),
        (Requisito("p", git=URL_PLUGIN, ref=ref),),
    )
    assert fixar_soltos(reg, {"p": "f" * 40}).plugins[0].ref == "f" * 40


@pytest.mark.parametrize("ref", [TAG, "a" * 40])
def test_fixar_soltos_mantem_tag_e_commit(ref: str) -> None:
    reg = Registro(
        Requisito(PACOTE_MOTOR, git=URL_MOTOR, ref=TAG),
        (Requisito("p", git=URL_PLUGIN, ref=ref),),
    )
    assert fixar_soltos(reg, {"p": "f" * 40}).plugins[0].ref == ref


@pytest.mark.parametrize(
    "fonte",
    [
        'editable = "/home/x/meu-plugin"',
        'path = "/home/x/meu_plugin-1.0-py3-none-any.whl"',
        'url = "https://example.com/meu_plugin-1.0.tar.gz"',
    ],
)
def test_registro_com_fonte_local_ou_url_recusa(tmp_path: Path, fonte: str) -> None:
    (tmp_path / ARQUIVO_REGISTRO).write_text(
        f"""\
[tool]
requirements = [
    {{ name = "{PACOTE_MOTOR}", git = "{URL_MOTOR}?rev={TAG}" }},
    {{ name = "{PLUGIN}", {fonte} }},
]
"""
    )
    with pytest.raises(OrigemRecusada, match=f"{PLUGIN}.*git ou nome publicado"):
        ler_registro(tmp_path)


def test_registro_com_pasta_local_vira_requisito(tmp_path: Path) -> None:
    pasta = tmp_path / "p"
    pasta.mkdir()
    (tmp_path / ARQUIVO_REGISTRO).write_text(
        f"""\
[tool]
requirements = [
    {{ name = "{PACOTE_MOTOR}", git = "{URL_MOTOR}?rev={TAG}" }},
    {{ name = "{PLUGIN}", directory = '{pasta}' }},
]
"""
    )
    reg = ler_registro(tmp_path)
    assert reg is not None
    assert reg.plugins == (Requisito(PLUGIN, diretorio=str(pasta)),)
    assert comando_reinstalar(reg)[-2:] == [ArgUv.WITH, f"{PLUGIN} @ {pasta.as_uri()}"]


@pytest.mark.parametrize(
    "conteudo", ["[tool\n", "[tool]\npython = '3.12'\n", "tool = 1\n"]
)
def test_registro_ilegivel_vira_erro_de_entrada(tmp_path: Path, conteudo: str) -> None:
    (tmp_path / ARQUIVO_REGISTRO).write_text(conteudo)
    with pytest.raises(ErroDeEntrada, match="registro do uv ilegível"):
        ler_registro(tmp_path)


def test_registro_ida_e_volta_em_json(tmp_path: Path) -> None:
    reg = Registro(
        Requisito(PACOTE_MOTOR, git=URL_MOTOR, ref=TAG),
        (
            Requisito(PLUGIN, git=URL_PLUGIN, ref=TAG, extras=EXTRAS),
            Requisito(PLUGIN, diretorio=str(tmp_path)),
        ),
    )
    assert registro_de_json(registro_para_json(reg)) == reg


@pytest.mark.parametrize(
    ("git", "ref", "esperado"),
    [
        (URL_MOTOR, TAG, f"{RAW_MOTOR}/{TAG}/{ARQUIVO_RESTRICOES}"),
        (f"{URL_MOTOR}.git", None, f"{RAW_MOTOR}/HEAD/{ARQUIVO_RESTRICOES}"),
        ("https://gitlab.com/exemplo/monitor-versoes", TAG, None),
    ],
)
def test_restricoes_do_motor_no_github_vem_da_ref(
    git: str, ref: str | None, esperado: str | None
) -> None:
    assert restricoes_do_motor(Requisito(PACOTE_MOTOR, git=git, ref=ref)) == esperado


def test_restricoes_do_motor_local_vem_da_pasta(tmp_path: Path) -> None:
    pasta = Requisito(PACOTE_MOTOR, diretorio=str(tmp_path))
    repo = Requisito(PACOTE_MOTOR, git=tmp_path.as_uri(), ref=TAG)
    assert restricoes_do_motor(pasta) is None
    assert restricoes_do_motor(repo) is None

    (tmp_path / ARQUIVO_RESTRICOES).write_text("")

    assert restricoes_do_motor(pasta) == str(tmp_path / ARQUIVO_RESTRICOES)
    assert restricoes_do_motor(repo) == str(tmp_path / ARQUIVO_RESTRICOES)
