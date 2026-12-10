from pathlib import Path

import pytest

from motor.errors import RespostaInvalida
from motor.previstas import Prevista, carregar, podar, prever, retirar

PREVISTA = Prevista("r", "17.3.0")


@pytest.fixture
def arq(tmp_path: Path) -> Path:
    return tmp_path / "previstas.json"


def test_arquivo_ausente_da_lista_vazia(arq: Path) -> None:
    assert carregar(arq) == []


@pytest.mark.parametrize("conteudo", ["{", '[{"repo": 1}]'])
def test_arquivo_corrompido_da_resposta_invalida(arq: Path, conteudo: str) -> None:
    arq.write_text(conteudo, encoding="utf-8")

    with pytest.raises(RespostaInvalida):
        carregar(arq)


def test_prever_grava_uma_vez(arq: Path) -> None:
    assert prever(arq, PREVISTA) is True
    assert prever(arq, PREVISTA) is False

    assert carregar(arq) == [PREVISTA]


def test_retirar_tira_so_a_escolhida_e_e_idempotente(arq: Path) -> None:
    outra = Prevista("r", "17.4.0")
    prever(arq, PREVISTA)
    prever(arq, outra)

    retirar(arq, PREVISTA)
    retirar(arq, PREVISTA)

    assert carregar(arq) == [outra]


def test_podar_retira_so_do_repo_as_existentes(arq: Path) -> None:
    for p in [Prevista("a", "1.0.0"), Prevista("a", "2.0.0"), Prevista("b", "1.0.0")]:
        prever(arq, p)

    podar(arq, "a", ["1.0.0"])

    assert carregar(arq) == [Prevista("a", "2.0.0"), Prevista("b", "1.0.0")]


def test_podar_sem_mudanca_nao_grava(arq: Path) -> None:
    podar(arq, "a", ["1.0.0"])

    assert not arq.exists()
