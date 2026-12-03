"""ProvedorAnthropic: plugin `ProvedorSugestao` pelo SDK oficial (`[sugestao] provedor = "anthropic"`).

O SDK é um extra (`monitor-versoes[anthropic]`) e só se importa no uso: sem ele, a
classe ainda carrega e o catálogo da config vê a chave que ela declara (a máscara).
"""

from __future__ import annotations

import importlib
import json
import os
from collections.abc import Mapping
from enum import StrEnum
from http import HTTPStatus
from typing import TYPE_CHECKING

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

if TYPE_CHECKING:
    import httpx2


class Var(StrEnum):
    """Variáveis do `[ambiente]` que este plugin lê."""

    CHAVE = "ANTHROPIC_API_KEY"


class Parada(StrEnum):
    """`stop_reason` que o provedor distingue."""

    FIM = "end_turn"
    RECUSA = "refusal"


class Papel(StrEnum):
    USUARIO = "user"


class Formato(StrEnum):
    ESQUEMA_JSON = "json_schema"


MAX_TOKENS = 16000
TIMEOUT_S = 300.0
MAX_RETRIES = 2
EXTRA = "monitor-versoes[anthropic]"


def _propostas(texto: str) -> list[PropostaDeBloco]:
    try:
        dados = json.loads(texto)
    except ValueError as e:
        raise RespostaInvalida(f"a Anthropic não devolveu JSON: {e}") from e
    return propostas_de(dados)


class ProvedorAnthropic:
    """`ProvedorSugestao` pela API de mensagens da Anthropic."""

    campos_config = (
        Campo(
            Escopo.AMBIENTE,
            TABELA_AMBIENTE,
            Var.CHAVE,
            TipoCampo.TEXTO,
            "Chave da API da Anthropic",
            segredo=True,
            descricao="Chave da API da Anthropic, usada pela sugestão de resolução",
        ),
    )

    def __init__(
        self,
        *,
        sugestao: Mapping[str, object],
        arquivos: tuple[str, ...],
        http_client: httpx2.Client | None = None,
    ) -> None:
        # Única exceção ao construtor sem I/O (027): sem o extra, o provedor não
        # existe, e a `sugestao_disponivel` tem de dizer isso.
        try:
            importlib.import_module("anthropic")
        except ImportError as e:
            raise ErroDeEntrada(
                f'[sugestao] provedor = "anthropic" precisa do pacote anthropic: '
                f"instale {EXTRA} (ver README, Instalação)"
            ) from e
        self._sugestao = sugestao
        self._arquivos = arquivos
        # Cliente injetado é do teste; sem ele, o SDK cria o próprio.
        self._http_client = http_client

    def _lida(self) -> str:
        return " e ".join(self._arquivos) or "nenhuma"

    def _chave(self) -> str:
        chave = os.environ.get(Var.CHAVE, "").strip()
        if not chave:
            raise ErroDeEntrada(
                f'[sugestao] provedor = "anthropic" sem {Var.CHAVE}: defina-a no '
                f"[{TABELA_AMBIENTE}] do config.toml central (config lida: {self._lida()})"
            )
        return chave

    def verificar_credenciais(self) -> None:
        """Só a presença da chave: sem rede e sem cliente."""
        self._chave()

    def propor(self, pedido: PedidoAoProvedor, /) -> list[PropostaDeBloco]:
        import anthropic  # já em cache: o construtor o importou

        chave = self._chave()
        modelo = self._sugestao.get(CHAVE_MODELO, MODELO_PADRAO)
        if not isinstance(modelo, str) or not modelo.strip():
            raise ErroDeEntrada(
                f"[sugestao] {CHAVE_MODELO} tem de ser texto não vazio "
                f"(config lida: {self._lida()})"
            )
        # Explícita: sozinho, o SDK cairia em ANTHROPIC_AUTH_TOKEN ou num perfil em disco.
        client = anthropic.Anthropic(
            api_key=chave,
            timeout=TIMEOUT_S,
            max_retries=MAX_RETRIES,
            http_client=self._http_client,
        )
        try:
            resposta = client.messages.create(
                model=modelo,
                max_tokens=MAX_TOKENS,
                system=INSTRUCAO,
                messages=[
                    {
                        "role": Papel.USUARIO.value,
                        "content": json.dumps(
                            dados_do_pedido(pedido), ensure_ascii=False
                        ),
                    }
                ],
                output_config={
                    "format": {"type": Formato.ESQUEMA_JSON.value, "schema": ESQUEMA}
                },
            )
        except (
            anthropic.BadRequestError,
            anthropic.AuthenticationError,
            anthropic.PermissionDeniedError,
            anthropic.NotFoundError,
        ) as e:
            raise ErroDeEntrada(
                f"API da Anthropic recusou o pedido ({e.status_code}): {e.message}"
            ) from e
        except (anthropic.RateLimitError, anthropic.InternalServerError) as e:
            raise BackendIndisponivel(
                f"API da Anthropic indisponível ({e.status_code}): {e.message}"
            ) from e
        except anthropic.APIStatusError as e:
            classe = (
                BackendIndisponivel
                if e.status_code >= HTTPStatus.INTERNAL_SERVER_ERROR
                else RespostaInvalida
            )
            raise classe(
                f"API da Anthropic respondeu {e.status_code}: {e.message}"
            ) from e
        except anthropic.APIConnectionError as e:  # inclui o APITimeoutError
            raise BackendIndisponivel(f"API da Anthropic inacessível: {e}") from e
        finally:
            # O `close` do SDK fecha também o cliente HTTP injetado, que é de quem o
            # injetou; só o criado pelo SDK fecha aqui, sem esperar o `__del__`.
            if self._http_client is None:
                client.close()
        if resposta.stop_reason == Parada.RECUSA.value:
            raise RespostaInvalida("o modelo recusou o pedido")
        if resposta.stop_reason != Parada.FIM.value:
            raise RespostaInvalida(
                f"resposta da Anthropic incompleta (stop_reason {resposta.stop_reason})"
            )
        texto = next(
            (
                b.text
                for b in resposta.content
                if isinstance(b, anthropic.types.TextBlock)
            ),
            None,
        )
        if texto is None:
            raise RespostaInvalida("resposta da Anthropic sem bloco de texto")
        return _propostas(texto)
