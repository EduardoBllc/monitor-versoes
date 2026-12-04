"""Disparo das inscrições vencidas pelo daemon."""

from __future__ import annotations

import logging
import threading
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from functools import partial

from fastapi import FastAPI

from motor.daemon.atualizacao import Agendamento
from motor.inscricoes import caminho_arquivo, disparar_subprocesso, rodar
from motor.montagem import montar_notificador
from motor.operacoes import RepoOption

log = logging.getLogger(__name__)

INTERVALO_DISPARO_S = 60


def laco(
    parar: threading.Event,
    executar_rodada: Callable[[], None],
    intervalo_s: float,
    agendamento: Agendamento,
    repos: Callable[[], list[RepoOption]],
) -> None:
    """Roda `executar_rodada` na entrada e a cada `intervalo_s`, até `parar`.

    Com atualização agendada ou em curso, a rodada não dispara: as inscrições
    seriam adiadas uma a uma pela trava. Depois de cada vez, a atualização
    agendada começa se nada mais estiver em curso.
    """
    while not parar.is_set():
        try:
            with agendamento.rodada:
                if not agendamento.ativo():
                    executar_rodada()
        except Exception:
            log.exception("rodada de disparo das inscrições falhou")
        try:
            agendamento.conferir()
            agendamento.talvez_iniciar(repos())
        except Exception:
            log.exception("conferência da atualização agendada falhou")
        parar.wait(intervalo_s)


def rodada(env: Mapping[str, str]) -> None:
    """Dispara as inscrições vencidas agora, cada filho com `env`."""
    rodar(
        caminho_arquivo(),
        datetime.now(UTC),
        partial(disparar_subprocesso, env=env),
        montar_notificador(),
    )


def ligar_disparo(
    app: FastAPI,
    rodada: Callable[[], None],
    agendamento: Agendamento,
    repos: Callable[[], list[RepoOption]],
) -> None:
    """Faz o app disparar as inscrições numa thread enquanto estiver de pé."""

    @asynccontextmanager
    async def ciclo_de_vida(_: FastAPI) -> AsyncIterator[None]:
        parar = threading.Event()
        app.state.disparo = threading.Thread(
            target=laco,
            args=(parar, rodada, INTERVALO_DISPARO_S, agendamento, repos),
            daemon=True,
        )
        app.state.disparo.start()
        try:
            yield
        finally:
            # Sem join: o filho em curso pode durar até o limite de 1h.
            parar.set()

    # Substitui o lifespan do app: se o criar_app ganhar um, encadear aqui.
    app.router.lifespan_context = ciclo_de_vida
