"""Segura o lock do clone de um repo do cenário até o SIGTERM; imprime `pronto` ao travar.

Com `--reinstalacao` no lugar do repo, segura o `reinstalacao.lock`: para a
web, é uma atualização do monitor-versoes em curso.
"""

from __future__ import annotations

import signal
import sys
import threading

from motor.operacoes import repos_do_ambiente, travar_repo
from motor.trava import (
    NOME_TRAVA_REINSTALACAO,
    Trava,
    caminho_trava_reinstalacao,
    tomar_dono,
)

PRONTO = "pronto"
FLAG_REINSTALACAO = "--reinstalacao"


def _travar(alvo: str) -> Trava:
    if alvo == FLAG_REINSTALACAO:
        return tomar_dono(NOME_TRAVA_REINSTALACAO, caminho_trava_reinstalacao())
    repo = next(r for r in repos_do_ambiente() if r.nome == alvo)
    trava = travar_repo(repo)
    if trava is None:
        raise SystemExit(f"repo {alvo} sem checkout: nada a travar")
    return trava


def main(alvo: str) -> None:
    parar = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: parar.set())
    with _travar(alvo):
        print(PRONTO, flush=True)
        parar.wait()


if __name__ == "__main__":
    main(sys.argv[1])
