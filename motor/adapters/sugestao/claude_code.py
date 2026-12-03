"""ProvedorClaudeCode: plugin `ProvedorSugestao` pelo Claude Code (`[sugestao] provedor = "claude-code"`).

Roda `claude -p` isolado e usa a credencial do Claude Code (login ou
`CLAUDE_CODE_OAUTH_TOKEN`), ou seja, a assinatura em vez da chave da API. O porquê
e o que sai da máquina a mais: decisão 046.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from collections.abc import Mapping
from enum import StrEnum
from http import HTTPStatus
from pathlib import Path

from motor.adapters.sugestao.comum import (
    CHAVE_MODELO,
    ESQUEMA,
    INSTRUCAO,
    MODELO_PADRAO,
    dados_do_pedido,
    propostas_de,
)
from motor.config import TABELA_AMBIENTE
from motor.config_edicao import Campo, Escopo, TipoCampo
from motor.domain.conflito import PedidoAoProvedor, PropostaDeBloco
from motor.errors import BackendIndisponivel, ErroDeEntrada, RespostaInvalida


class Var(StrEnum):
    """Variáveis do `[ambiente]` que este plugin declara."""

    TOKEN = "CLAUDE_CODE_OAUTH_TOKEN"


EXECUTAVEL = "claude"
TIMEOUT_S = 300.0
# Com elas no ambiente, o Claude Code usaria outra chave, outro backend ou outro
# destino em vez do plano.
VARS_REMOVIDAS = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_BASE_URL",
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX",
    "CLAUDE_CODE_USE_FOUNDRY",
)
# Sem ferramentas, MCP, configuração, skills nem sessão gravada: o modelo vê só o
# pedido. O `--bare` isolaria mais, mas recusa OAuth.
ARGS_ISOLAMENTO = (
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
)
STATUS_LIMITE = HTTPStatus.TOO_MANY_REQUESTS
# Sem `api_error_status`, o tipo em `api_error` decide. Os dois campos são internos do
# Claude Code (`@internal` no esquema dele) e podem mudar entre versões; tipo
# desconhecido cai em resposta inválida.
ERROS_DE_CREDENCIAL = frozenset(
    {
        "no_credential",
        "token_revoked",
        "stored_login_refused",
        "oauth_refresh_store_refused",
    }
)
ERROS_DE_REDE = frozenset(
    {
        "connection_failed",
        "request_timeout",
        "no_response",
        "stream_idle_timeout",
        "usage_limit_reached",
    }
)
FIM_STDERR = 500


def _local_bin() -> Path:
    # Onde o instalador oficial põe o `claude`; o daemon do login roda com `PATH` mínimo.
    return Path.home() / ".local" / "bin"


def _executavel() -> str:
    achado = shutil.which(EXECUTAVEL) or shutil.which(
        EXECUTAVEL, path=str(_local_bin())
    )
    if achado is None:
        raise ErroDeEntrada(
            f'[sugestao] provedor = "claude-code" precisa do Claude Code: '
            f"`{EXECUTAVEL}` não está no PATH nem em {_local_bin()}"
        )
    return achado


def _erro_da_api(saida: Mapping[str, object]) -> Exception:
    status = saida.get("api_error_status")
    motivo = f"Claude Code: {saida.get('result')}"
    if not isinstance(status, int) or isinstance(status, bool):
        tipo = saida.get("api_error")
        if tipo in ERROS_DE_CREDENCIAL:
            return ErroDeEntrada(motivo)
        if tipo in ERROS_DE_REDE:
            return BackendIndisponivel(motivo)
        return RespostaInvalida(motivo)
    if status == STATUS_LIMITE or status >= HTTPStatus.INTERNAL_SERVER_ERROR:
        return BackendIndisponivel(f"{motivo} ({status})")
    return ErroDeEntrada(f"{motivo} ({status})")


class ProvedorClaudeCode:
    """`ProvedorSugestao` pelo `claude -p`, com a assinatura do Claude."""

    campos_config = (
        Campo(
            Escopo.AMBIENTE,
            TABELA_AMBIENTE,
            Var.TOKEN,
            TipoCampo.TEXTO,
            "Token OAuth do Claude Code",
            segredo=True,
            descricao=(
                "Opcional, de `claude setup-token`; sem ele, vale o login do Claude Code"
            ),
        ),
    )

    def __init__(
        self, *, sugestao: Mapping[str, object], arquivos: tuple[str, ...]
    ) -> None:
        self._sugestao = sugestao
        self._arquivos = arquivos

    def verificar_credenciais(self) -> None:
        """Só acha o `claude`: sem rede e sem rodá-lo."""
        _executavel()

    def _modelo(self) -> str:
        modelo = self._sugestao.get(CHAVE_MODELO, MODELO_PADRAO)
        if not isinstance(modelo, str) or not modelo.strip():
            lida = " e ".join(self._arquivos) or "nenhuma"
            raise ErroDeEntrada(
                f"[sugestao] {CHAVE_MODELO} tem de ser texto não vazio "
                f"(config lida: {lida})"
            )
        return modelo

    def propor(self, pedido: PedidoAoProvedor, /) -> list[PropostaDeBloco]:
        cmd = [
            _executavel(),
            *ARGS_ISOLAMENTO,
            "--model",
            self._modelo(),
            "--system-prompt",
            INSTRUCAO,
            "--json-schema",
            json.dumps(ESQUEMA),
        ]
        env = {k: v for k, v in os.environ.items() if k not in VARS_REMOVIDAS}
        try:
            # Limpeza que falha (no Windows, um neto ainda na pasta) não troca o erro.
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as pasta:
                rodada = subprocess.run(
                    cmd,
                    input=json.dumps(dados_do_pedido(pedido), ensure_ascii=False),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=TIMEOUT_S,
                    cwd=pasta,
                    env=env,
                    check=False,
                )
        except subprocess.TimeoutExpired as e:
            raise BackendIndisponivel(
                f"Claude Code não respondeu em {TIMEOUT_S:.0f} s"
            ) from e
        except OSError as e:
            raise BackendIndisponivel(f"Claude Code não rodou: {e}") from e
        # Decide pelo JSON, não pelo rc: o 401 real sai com rc 1 e JSON válido.
        try:
            saida = json.loads(rodada.stdout)
        except ValueError as e:
            raise RespostaInvalida(
                f"Claude Code não devolveu JSON (rc {rodada.returncode}): "
                f"{rodada.stderr[-FIM_STDERR:].strip()}"
            ) from e
        if not isinstance(saida, dict):
            raise RespostaInvalida("saída do Claude Code não é um objeto JSON")
        if saida.get("is_error"):
            raise _erro_da_api(saida)
        if "structured_output" not in saida:
            raise RespostaInvalida("Claude Code não devolveu a saída estruturada")
        return propostas_de(saida["structured_output"])
