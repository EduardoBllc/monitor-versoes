"""Arquivo local das versões previstas: avisadas por um sistema externo e ainda sem branch.

Fica fora do estado, como as inscrições: não se recupera do git
(docs/decisoes/049-versoes-previstas-por-aviso-externo.md).
"""

from __future__ import annotations

import json
import threading
from collections.abc import Collection
from dataclasses import asdict, dataclass
from pathlib import Path

from motor.arquivo_json import gravar_atomico
from motor.config import diretorio_dados
from motor.errors import RespostaInvalida

ARQUIVO_PREVISTAS = "previstas.json"

# Só o daemon escreve no arquivo; as rotas síncronas rodam na threadpool.
_trava = threading.Lock()


@dataclass(frozen=True)
class Prevista:
    repo: str
    versao: str


def caminho_arquivo() -> Path:
    return Path(diretorio_dados()) / ARQUIVO_PREVISTAS


def _de_json(d: dict[str, object]) -> Prevista:
    repo, versao = d["repo"], d["versao"]
    if not isinstance(repo, str) or not isinstance(versao, str):
        raise TypeError(f"campo com tipo errado: {d!r}")
    return Prevista(repo, versao)


def carregar(caminho: Path) -> list[Prevista]:
    try:
        return [_de_json(d) for d in json.loads(caminho.read_text(encoding="utf-8"))]
    except FileNotFoundError:
        return []
    except OSError as e:
        raise RespostaInvalida(f"{caminho}: não foi possível ler ({e})") from e
    except (ValueError, KeyError, TypeError) as e:
        raise RespostaInvalida(
            f"{caminho}: arquivo de previstas inválido ({e!r})"
        ) from e


def _salvar(caminho: Path, previstas: list[Prevista]) -> None:
    gravar_atomico(caminho, [asdict(p) for p in previstas])


def prever(caminho: Path, prevista: Prevista) -> bool:
    """Registra a prevista; False se ela já estava registrada."""
    with _trava:
        atuais = carregar(caminho)
        if prevista in atuais:
            return False
        _salvar(caminho, [*atuais, prevista])
        return True


def retirar(caminho: Path, prevista: Prevista) -> None:
    with _trava:
        atuais = carregar(caminho)
        if prevista in atuais:
            _salvar(caminho, [p for p in atuais if p != prevista])


def podar(caminho: Path, repo: str, existentes: Collection[str]) -> None:
    """Retira as previstas do `repo` que já existem como versão."""
    with _trava:
        atuais = carregar(caminho)
        restantes = [
            p for p in atuais if not (p.repo == repo and p.versao in existentes)
        ]
        if len(restantes) != len(atuais):
            _salvar(caminho, restantes)
