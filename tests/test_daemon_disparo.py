import threading
from http import HTTPStatus
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import motor.novidades as modulo_novidades
from motor.daemon.app import criar_app
from motor.daemon.atualizacao import FaseAtualizacao
from motor.daemon.disparo import laco, ligar_disparo
from motor.domain.types import VersionStatus
from motor.errors import RespostaInvalida
from motor.inscricoes import NOME_TRAVA_INSCRICOES
from motor.operacoes import RepoOption, Runners
from motor.trava import caminho_trava_agendada, tomar_dono
from tests.test_daemon_atualizacao import NOVIDADE, Fakes

PORTA = 8765
TIMEOUT_S = 5
SEM_INTERVALO_S = 0
RODADAS_ATE_PARAR = 2


def test_daemon_dispara_inscricoes_enquanto_de_pe(tmp_path: Path) -> None:
    disparou = threading.Event()
    agendamento = Fakes().agendamento()
    app = criar_app(
        lambda relatar: Runners(
            lambda: [], lambda repo: [], lambda *a: VersionStatus()
        ),
        porta=PORTA,
        estaticos=tmp_path,
        inscricoes_em=tmp_path / "inscricoes.json",
        previstas_em=tmp_path / "previstas.json",
        agendamento=agendamento,
    )
    ligar_disparo(app, disparou.set, agendamento, list)

    with TestClient(app, base_url=f"http://127.0.0.1:{PORTA}"):
        assert disparou.wait(TIMEOUT_S)

    app.state.disparo.join(TIMEOUT_S)
    assert not app.state.disparo.is_alive()


def test_rodada_que_falha_nao_derruba_o_laco() -> None:
    parar = threading.Event()
    chamadas: list[int] = []

    def rodada() -> None:
        chamadas.append(len(chamadas))
        if len(chamadas) == 1:
            raise RespostaInvalida("arquivo corrompido")
        parar.set()

    laco(parar, rodada, SEM_INTERVALO_S, Fakes().agendamento(), list)

    assert len(chamadas) == RODADAS_ATE_PARAR


def test_com_atualizacao_pendente_o_laco_nao_dispara_a_rodada() -> None:
    parar = threading.Event()
    rodadas: list[int] = []

    def repos() -> list[RepoOption]:
        parar.set()
        return []

    with tomar_dono("outro daemon", caminho_trava_agendada()):
        laco(
            parar,
            lambda: rodadas.append(1),
            SEM_INTERVALO_S,
            Fakes().agendamento(),
            repos,
        )

    assert rodadas == []


def test_com_a_rodada_em_curso_agendar_nao_lanca(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(modulo_novidades, "novidades_para_exibir", lambda: (NOVIDADE,))
    fakes = Fakes()
    agendamento = fakes.agendamento()
    app = criar_app(
        lambda relatar: Runners(
            lambda: [], lambda repo: [], lambda *a: VersionStatus()
        ),
        porta=PORTA,
        estaticos=tmp_path,
        inscricoes_em=tmp_path / "inscricoes.json",
        previstas_em=tmp_path / "previstas.json",
        agendamento=agendamento,
    )
    cliente = TestClient(app, base_url=f"http://127.0.0.1:{PORTA}")

    with agendamento.rodada:
        r = cliente.post("/api/atualizacao")

    assert r.status_code == HTTPStatus.ACCEPTED
    assert r.json()["estado"] == FaseAtualizacao.AGENDADA
    assert r.json()["aguardando"] == [NOME_TRAVA_INSCRICOES]
    assert fakes.lancados == []
