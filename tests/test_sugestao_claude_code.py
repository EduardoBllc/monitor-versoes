"""Provedor `claude-code` sobre um `claude` falso: sem rede e sem a conta do dono."""

from __future__ import annotations

import json
import stat
import sys
import tempfile
from http import HTTPStatus
from pathlib import Path

import pytest

from motor.adapters.sugestao import claude_code as modulo
from motor.adapters.sugestao.claude_code import ProvedorClaudeCode, Var
from motor.adapters.sugestao.comum import (
    CHAVE_MODELO,
    ESQUEMA,
    INSTRUCAO,
    MODELO_PADRAO,
)
from motor.config import Chave
from motor.domain.conflito import LadosDoBloco, PedidoAoProvedor, PropostaDeBloco
from motor.errors import BackendIndisponivel, ErroDeEntrada, RespostaInvalida

NOME_PLUGIN = "claude-code"
OUTRO_MODELO = "claude-sonnet-5-5"
TOKEN = "tok-SEGREDO"
STATUS_SOBRECARGA = 529

PEDIDO = PedidoAoProvedor(
    caminho="app/x.py",
    mensagem="fix: corrige o cálculo do frete (T-12)",
    chamado="T-12",
    blocos=[
        LadosDoBloco(ordem=0, base="a = 1\n", ours="a = 2\n", theirs="a = 3\n"),
        LadosDoBloco(ordem=2, base=None, ours="b = 1\n", theirs="b = 2\nc = 3\n"),
    ],
)

CONTEUDO_ESPERADO = {
    "caminho": "app/x.py",
    "mensagem": "fix: corrige o cálculo do frete (T-12)",
    "chamado": "T-12",
    "blocos": [
        {"ordem": 0, "base": "a = 1\n", "ours": "a = 2\n", "theirs": "a = 3\n"},
        {"ordem": 2, "ours": "b = 1\n", "theirs": "b = 2\nc = 3\n"},
    ],
}

PROPOSTAS = [
    PropostaDeBloco(ordem=0, conteudo="a = 3\n", justificativa="o commit corrige a"),
    PropostaDeBloco(ordem=2, conteudo="", justificativa="o commit remove b"),
]

# Anota o que recebeu e responde o que o teste configurou.
_SCRIPT = """\
import json, os, sys, time
d = os.environ["CLAUDE_FALSO_DIR"]
with open(os.path.join(d, "registro.json"), "w", encoding="utf-8") as f:
    json.dump({
        "args": sys.argv[1:],
        "cwd": os.getcwd(),
        "entrada": sys.stdin.buffer.read().decode("utf-8"),
        "env": {k: os.environ.get(k) for k in %r},
    }, f)
with open(os.path.join(d, "resposta.json"), encoding="utf-8") as f:
    r = json.load(f)
time.sleep(r.get("dorme", 0))
if "bytes" in r:
    sys.stdout.buffer.write(bytes.fromhex(r["bytes"]))
else:
    sys.stdout.write(r["saida"])
sys.exit(r.get("rc", 0))
"""

# As que levariam o uso para fora do plano: outra chave, outro backend, outro destino.
VARS_DE_OUTRA_CONTA = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_BASE_URL",
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX",
    "CLAUDE_CODE_USE_FOUNDRY",
)
_VARS_ANOTADAS = [*VARS_DE_OUTRA_CONTA, str(Var.TOKEN)]


class ClaudeFalso:
    def __init__(self, dados: Path) -> None:
        self.dados = dados

    def responder(self, saida: object, rc: int = 0, dorme: float = 0) -> None:
        if isinstance(saida, bytes):
            resposta: dict[str, object] = {"bytes": saida.hex()}
        else:
            texto = saida if isinstance(saida, str) else json.dumps(saida)
            resposta = {"saida": texto}
        (self.dados / "resposta.json").write_text(
            json.dumps({**resposta, "rc": rc, "dorme": dorme}), encoding="utf-8"
        )

    def registro(self) -> dict[str, object]:
        dados: dict[str, object] = json.loads(
            (self.dados / "registro.json").read_text(encoding="utf-8")
        )
        return dados


def _instalar_lancador(pasta: Path, script: Path) -> None:
    pasta.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        (pasta / "claude.cmd").write_text(
            f'@"{sys.executable}" "{script}" %*\r\n', encoding="utf-8"
        )
        return
    lancador = pasta / "claude"
    lancador.write_text(
        f"#!{sys.executable}\n{script.read_text(encoding='utf-8')}", encoding="utf-8"
    )
    lancador.chmod(lancador.stat().st_mode | stat.S_IXUSR)


@pytest.fixture
def ambiente(tmp_path: Path, monkeypatch) -> Path:
    """`PATH` vazio e a casa do conftest: nem o `claude` real da máquina é achado."""
    vazio = tmp_path / "vazio"
    vazio.mkdir()
    monkeypatch.setenv("PATH", str(vazio))
    for var in _VARS_ANOTADAS:
        monkeypatch.delenv(var, raising=False)
    return tmp_path


def _claude_em(tmp_path: Path, monkeypatch, pasta: Path) -> ClaudeFalso:
    dados = tmp_path / "dados"
    dados.mkdir()
    script = dados / "claude_falso.py"
    script.write_text(_SCRIPT % (_VARS_ANOTADAS,), encoding="utf-8")
    _instalar_lancador(pasta, script)
    monkeypatch.setenv("CLAUDE_FALSO_DIR", str(dados))
    falso = ClaudeFalso(dados)
    falso.responder({"is_error": False, "structured_output": _blocos_de(PROPOSTAS)})
    return falso


@pytest.fixture
def claude(ambiente, monkeypatch) -> ClaudeFalso:
    pasta = ambiente / "bin"
    falso = _claude_em(ambiente, monkeypatch, pasta)
    monkeypatch.setenv("PATH", str(pasta))
    return falso


def _blocos_de(propostas: list[PropostaDeBloco]) -> dict[str, object]:
    return {"blocos": [vars(p) for p in propostas]}


def _provedor(**sugestao: object) -> ProvedorClaudeCode:
    return ProvedorClaudeCode(
        sugestao={Chave.PROVEDOR: NOME_PLUGIN, **sugestao}, arquivos=()
    )


@pytest.mark.parametrize(
    ("sugestao", "modelo"),
    [({}, MODELO_PADRAO), ({CHAVE_MODELO: OUTRO_MODELO}, OUTRO_MODELO)],
)
def test_monta_a_chamada_isolada(claude, sugestao, modelo):
    _provedor(**sugestao).propor(PEDIDO)

    registro = claude.registro()
    assert registro["args"] == [
        "-p",
        "--output-format",
        "json",
        "--tools",
        "",
        "--strict-mcp-config",
        "--setting-sources",
        "",
        "--disable-slash-commands",
        "--no-session-persistence",
        "--model",
        modelo,
        "--system-prompt",
        INSTRUCAO,
        "--json-schema",
        json.dumps(ESQUEMA),
    ]
    assert json.loads(str(registro["entrada"])) == CONTEUDO_ESPERADO
    cwd = Path(str(registro["cwd"])).resolve()
    assert Path.cwd().resolve() not in [cwd, *cwd.parents]
    assert not cwd.exists()


def test_resposta_vira_proposta_por_bloco(claude):
    assert _provedor().propor(PEDIDO) == PROPOSTAS


def test_filho_nao_recebe_o_que_desviaria_do_plano(claude, monkeypatch):
    for var in VARS_DE_OUTRA_CONTA:
        monkeypatch.setenv(var, "1")
    monkeypatch.setenv(Var.TOKEN, TOKEN)

    _provedor().propor(PEDIDO)

    env = claude.registro()["env"]
    assert env == {**dict.fromkeys(VARS_DE_OUTRA_CONTA), Var.TOKEN: TOKEN}


def test_acha_o_claude_em_local_bin(ambiente, monkeypatch):
    _claude_em(ambiente, monkeypatch, Path.home() / ".local" / "bin")

    assert _provedor().propor(PEDIDO) == PROPOSTAS


def test_sem_claude_erro_de_entrada_sem_rodar(ambiente):
    provedor = _provedor()

    for chamada in (lambda: provedor.propor(PEDIDO), provedor.verificar_credenciais):
        with pytest.raises(ErroDeEntrada) as erro:
            chamada()
        assert ".local" in str(erro.value)


def _erro_da_api(status: int | None, tipo: str | None = None) -> dict[str, object]:
    return {
        "is_error": True,
        "api_error_status": status,
        "api_error": tipo,
        "result": "falhou",
    }


@pytest.mark.parametrize(
    ("saida", "rc", "esperado"),
    [
        (_erro_da_api(HTTPStatus.TOO_MANY_REQUESTS), 1, BackendIndisponivel),
        (_erro_da_api(STATUS_SOBRECARGA), 1, BackendIndisponivel),
        (_erro_da_api(HTTPStatus.UNAUTHORIZED), 1, ErroDeEntrada),
        (_erro_da_api(None), 1, RespostaInvalida),
        # Sem status: o tipo do `api_error` decide (saída real sem login: no_credential).
        (_erro_da_api(None, "no_credential"), 1, ErroDeEntrada),
        (_erro_da_api(None, "token_revoked"), 1, ErroDeEntrada),
        (_erro_da_api(None, "connection_failed"), 1, BackendIndisponivel),
        (_erro_da_api(None, "request_timeout"), 1, BackendIndisponivel),
        (_erro_da_api(None, "usage_limit_reached"), 1, BackendIndisponivel),
        (b"\xff\xfe n\xe3o utf-8", 1, RespostaInvalida),
        ("não é json", 1, RespostaInvalida),
        ({"is_error": False, "result": "{}"}, 0, RespostaInvalida),
        (
            {"is_error": False, "structured_output": {"blocos": [{"ordem": 0}]}},
            0,
            RespostaInvalida,
        ),
    ],
)
def test_falhas_por_tipo(claude, saida, rc, esperado):
    claude.responder(saida, rc=rc)

    with pytest.raises(esperado):
        _provedor().propor(PEDIDO)


def test_timeout_vira_indisponivel_e_limpa_a_pasta(claude, monkeypatch):
    monkeypatch.setattr(modulo, "TIMEOUT_S", 0.5)
    claude.responder({"is_error": False}, dorme=3)
    # A pasta vem do lado do provedor: sob carga, o fake pode nem gravar o registro
    # antes do timeout.
    real = tempfile.TemporaryDirectory
    pastas: list[Path] = []

    def anotada(*args: object, **kwargs: object) -> tempfile.TemporaryDirectory[str]:
        pasta: tempfile.TemporaryDirectory[str] = real(*args, **kwargs)  # type: ignore[call-overload]
        pastas.append(Path(pasta.name))
        return pasta

    monkeypatch.setattr(tempfile, "TemporaryDirectory", anotada)

    with pytest.raises(BackendIndisponivel):
        _provedor().propor(PEDIDO)

    assert len(pastas) == 1
    assert not pastas[0].exists()


def test_pasta_temporaria_que_falha_vira_indisponivel(claude, monkeypatch):
    def sem_disco(*_: object, **__: object) -> object:
        raise OSError("disco cheio")

    monkeypatch.setattr(tempfile, "TemporaryDirectory", sem_disco)

    with pytest.raises(BackendIndisponivel):
        _provedor().propor(PEDIDO)
