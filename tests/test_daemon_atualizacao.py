"""Atualização agendada pela web: agendamento, trava, disparo do executor e desfecho."""

from __future__ import annotations

import contextlib
import json
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from http import HTTPStatus
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import motor.novidades as modulo_novidades
from motor import ajudante
from motor.adapters.notificador.fake import FakeNotificador
from motor.atualizacao_agendada import (
    ARQUIVO_RESULTADO,
    EstadoAtualizacao,
    Resultado,
    gravar_resultado,
    pasta_atualizacao,
)
from motor.daemon.app import criar_app
from motor.daemon.atualizacao import (
    MENSAGEM_AJUDANTE,
    MENSAGEM_NAO_INICIOU,
    MENSAGEM_SEM_RESULTADO,
    PRAZO_AJUDANTE_S,
    PRAZO_INICIO_EXECUTOR_S,
    Agendamento,
    FaseAtualizacao,
)
from motor.daemon.erros import TipoErro
from motor.daemon.execucoes import Execucoes
from motor.domain.types import VersionStatus
from motor.errors import AtualizacaoPendente, MotorError
from motor.inscricoes import NOME_TRAVA_INSCRICOES
from motor.instalacao import PACOTE_MOTOR
from motor.novidades import Novidade
from motor.operacoes import RepoOption, Runners
from motor.servico import EstadoServico
from motor.trava import (
    NOME_TRAVA_REINSTALACAO,
    caminho_trava_inscricoes,
    caminho_trava_reinstalacao,
    tomar_dono,
    travar,
)

PORTA = 8765
REPO = "meu-repo"
URL = "/api/atualizacao"
NOME_DONO = "outro processo"
PRAZO_S = 5
NOVIDADE = Novidade(PACOTE_MOTOR, "0.2.0", "0.3.0", f"{PACOTE_MOTOR} atualizar-motor")
SAIDA_EXECUTOR = "Está tudo em dia; nada a reinstalar."


@dataclass
class Fakes:
    """`lancar`, `situacao` e relógio do `Agendamento`, controlados pelo teste."""

    lancados: list[str] = field(default_factory=list)
    estado: EstadoServico = EstadoServico.ATIVO
    agora: float = 0.0
    erro_lancar: MotorError | None = None
    notificador: FakeNotificador = field(default_factory=FakeNotificador)
    execucoes: Execucoes = field(default_factory=Execucoes)
    # Segura a verificação da web até o teste soltar.
    verificacao: threading.Event = field(default_factory=threading.Event)

    def lancar(self, id: str) -> None:
        if self.erro_lancar is not None:
            raise self.erro_lancar
        self.lancados.append(id)

    def verificar(self, *_: object) -> VersionStatus:
        self.verificacao.wait(PRAZO_S)
        return VersionStatus()

    def agendamento(self) -> Agendamento:
        return Agendamento(
            self.lancar,
            lambda: self.estado,
            self.notificador,
            lambda: self.agora,
            self.execucoes.repos_rodando,
        )


@pytest.fixture
def fakes(monkeypatch: pytest.MonkeyPatch) -> Fakes:
    monkeypatch.setattr(modulo_novidades, "novidades_para_exibir", lambda: (NOVIDADE,))
    return Fakes()


@pytest.fixture
def clone(tmp_path: Path) -> str:
    caminho = tmp_path / "clone"
    caminho.mkdir()
    return str(caminho)


@pytest.fixture
def cliente(fakes: Fakes, clone: str, tmp_path: Path) -> TestClient:
    app = criar_app(
        lambda relatar: Runners(
            lambda: [RepoOption(REPO, clone)],
            lambda repo: [],
            fakes.verificar,
        ),
        porta=PORTA,
        estaticos=tmp_path,
        inscricoes_em=tmp_path / "inscricoes.json",
        previstas_em=tmp_path / "previstas.json",
        agendamento=fakes.agendamento(),
        execucoes=fakes.execucoes,
    )
    return TestClient(app, base_url=f"http://127.0.0.1:{PORTA}")


def _vista(c: TestClient) -> dict[str, Any]:
    r = c.get(URL)
    assert r.status_code == HTTPStatus.OK
    corpo: dict[str, Any] = r.json()
    return corpo


def _agendar(c: TestClient) -> dict[str, Any]:
    r = c.post(URL)
    assert r.status_code == HTTPStatus.ACCEPTED, r.text
    corpo: dict[str, Any] = r.json()
    return corpo


def _gravar(id: str, estado: EstadoAtualizacao, **campos: Any) -> None:
    agora = datetime.now(UTC)
    gravar_resultado(Resultado(id, estado, SAIDA_EXECUTOR, agora, agora, **campos))


@contextlib.contextmanager
def _ajudante_sem_resultado() -> Iterator[None]:
    # O que a CLI do Windows deixa ao sair: o ajudante ainda não gravou o resultado.
    pasta = ajudante.pasta_reinstalacao()
    pasta.mkdir(parents=True)
    (pasta / ajudante.ARQUIVO_COMANDO).write_text(json.dumps(["uv"]))
    yield
    (pasta / ajudante.ARQUIVO_RESULTADO).write_text("0")


@contextlib.contextmanager
def _auditando(c: TestClient, fakes: Fakes) -> Iterator[None]:
    # A verificação com auditoria roda sem o lock do repo: só o daemon a vê.
    r = c.post(f"/api/repos/{REPO}/versoes/1.0/verificacao", json={"auditar": True})
    assert r.status_code == HTTPStatus.ACCEPTED, r.text
    yield
    fakes.verificacao.set()
    assert fakes.execucoes.aguardar(REPO, PRAZO_S)


@pytest.mark.parametrize(
    ("estado", "pode"),
    [(EstadoServico.ATIVO, True), (EstadoServico.NO_TERMINAL, False)],
)
def test_pode_agendar_so_com_o_servico_gerido_ativo(
    cliente: TestClient, fakes: Fakes, estado: EstadoServico, pode: bool
) -> None:
    fakes.estado = estado

    assert _vista(cliente)["pode_agendar"] is pode


def test_agendar_sem_poder_responde_422_sem_agendar(
    cliente: TestClient, fakes: Fakes
) -> None:
    fakes.estado = EstadoServico.NO_TERMINAL

    r = cliente.post(URL)

    assert r.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert r.json()["tipo"] == TipoErro.ENTRADA
    assert _vista(cliente)["estado"] == FaseAtualizacao.NENHUMA
    assert fakes.lancados == []


_DONOS: dict[str, tuple[Callable[[TestClient, Fakes, str], Any], str]] = {
    "repo": (lambda c, f, clone: travar(REPO, clone), REPO),
    "inscricoes": (
        lambda c, f, _: tomar_dono(NOME_DONO, caminho_trava_inscricoes()),
        NOME_TRAVA_INSCRICOES,
    ),
    "reinstalacao": (
        lambda c, f, _: tomar_dono(NOME_DONO, caminho_trava_reinstalacao()),
        NOME_TRAVA_REINSTALACAO,
    ),
    "ajudante_windows": (
        lambda c, f, _: _ajudante_sem_resultado(),
        NOME_TRAVA_REINSTALACAO,
    ),
    "auditoria_da_web": (lambda c, f, _: _auditando(c, f), REPO),
}


@pytest.mark.parametrize("dono", list(_DONOS))
def test_operacao_em_curso_atrasa_o_inicio_e_ele_vem_uma_vez_so(
    cliente: TestClient, fakes: Fakes, clone: str, dono: str
) -> None:
    segurar, nome = _DONOS[dono]

    with segurar(cliente, fakes, clone):
        agendada = _agendar(cliente)
        assert agendada["estado"] == FaseAtualizacao.AGENDADA
        assert agendada["aguardando"] == [nome]
        assert fakes.lancados == []

    em_curso = _agendar(cliente)
    assert em_curso["estado"] == FaseAtualizacao.EM_CURSO
    assert em_curso["id"] == agendada["id"]
    # O clique repetido devolve o agendamento, mesmo que já não desse para agendar.
    fakes.estado = EstadoServico.NO_TERMINAL
    assert _agendar(cliente)["id"] == agendada["id"]
    assert fakes.lancados == [agendada["id"]]


def test_cancelar_libera_as_operacoes_na_hora(
    cliente: TestClient, fakes: Fakes, clone: str
) -> None:
    with tomar_dono(NOME_DONO, caminho_trava_inscricoes()):
        assert _agendar(cliente)["estado"] == FaseAtualizacao.AGENDADA
        with pytest.raises(AtualizacaoPendente):
            travar(REPO, clone)

        assert cliente.delete(URL).status_code == HTTPStatus.NO_CONTENT

        with travar(REPO, clone):
            pass
        assert _vista(cliente)["estado"] == FaseAtualizacao.NENHUMA
    assert fakes.lancados == []


def test_desfecho_solta_a_trava_e_notifica_uma_vez(
    cliente: TestClient, fakes: Fakes, clone: str
) -> None:
    id = _agendar(cliente)["id"]
    assert fakes.lancados == [id]
    with pytest.raises(AtualizacaoPendente):
        travar(REPO, clone)

    # O executor grava o desfecho com o lock ainda tomado.
    with tomar_dono(NOME_DONO, caminho_trava_reinstalacao()):
        _gravar(id, EstadoAtualizacao.NADA_A_REINSTALAR)
        assert _vista(cliente)["estado"] == FaseAtualizacao.EM_CURSO
        assert fakes.notificador.enviadas == []
    primeira = _vista(cliente)
    segunda = _vista(cliente)

    assert primeira["estado"] == segunda["estado"] == FaseAtualizacao.NENHUMA
    assert segunda["resultado"]["estado"] == EstadoAtualizacao.NADA_A_REINSTALAR
    with travar(REPO, clone):
        pass
    assert len(fakes.notificador.enviadas) == 1
    assert SAIDA_EXECUTOR in fakes.notificador.enviadas[0][1]


@pytest.mark.parametrize(
    "agendado_aqui", [True, False], ids=["deste_daemon", "de_antes_do_reinicio"]
)
def test_executor_que_saiu_em_curso_vira_falha(
    cliente: TestClient, agendado_aqui: bool
) -> None:
    id = _agendar(cliente)["id"] if agendado_aqui else "anterior"

    with tomar_dono(NOME_DONO, caminho_trava_reinstalacao()):
        _gravar(id, EstadoAtualizacao.EM_CURSO)
        assert _vista(cliente)["estado"] == FaseAtualizacao.EM_CURSO
    vista = _vista(cliente)

    assert vista["estado"] == FaseAtualizacao.NENHUMA
    assert vista["resultado"]["estado"] == EstadoAtualizacao.FALHA
    assert MENSAGEM_SEM_RESULTADO in vista["resultado"]["mensagem"]


@pytest.mark.parametrize("ilegivel", [False, True], ids=["sem_resultado", "ilegivel"])
def test_executor_que_nao_grava_no_prazo_vira_falha(
    cliente: TestClient, fakes: Fakes, ilegivel: bool
) -> None:
    _agendar(cliente)
    if ilegivel:
        pasta_atualizacao().mkdir(parents=True)
        (pasta_atualizacao() / ARQUIVO_RESULTADO).write_text("{cortado")
    fakes.agora += PRAZO_INICIO_EXECUTOR_S - 1
    assert _vista(cliente)["estado"] == FaseAtualizacao.EM_CURSO

    fakes.agora += 1
    vista = _vista(cliente)

    assert vista["estado"] == FaseAtualizacao.NENHUMA
    assert vista["resultado"]["estado"] == EstadoAtualizacao.FALHA
    assert vista["resultado"]["mensagem"] == MENSAGEM_NAO_INICIOU


def test_entregue_ao_ajudante_segura_a_trava_ate_o_prazo(
    cliente: TestClient, fakes: Fakes, clone: str
) -> None:
    id = _agendar(cliente)["id"]
    _gravar(id, EstadoAtualizacao.ENTREGUE)
    assert _vista(cliente)["estado"] == FaseAtualizacao.EM_CURSO

    fakes.agora += PRAZO_AJUDANTE_S - 1
    assert _vista(cliente)["estado"] == FaseAtualizacao.EM_CURSO
    with pytest.raises(AtualizacaoPendente):
        travar(REPO, clone)

    fakes.agora += 1
    vista = _vista(cliente)
    assert vista["estado"] == FaseAtualizacao.NENHUMA
    assert MENSAGEM_AJUDANTE in vista["resultado"]["mensagem"]


def test_executor_que_nao_lanca_vira_falha_e_solta_a_trava(
    cliente: TestClient, fakes: Fakes, clone: str
) -> None:
    fakes.erro_lancar = MotorError("sem breakaway")

    vista = _agendar(cliente)

    assert vista["estado"] == FaseAtualizacao.NENHUMA
    assert vista["resultado"]["estado"] == EstadoAtualizacao.FALHA
    assert vista["resultado"]["mensagem"] == "sem breakaway"
    with travar(REPO, clone):
        pass


def test_dispensar_some_com_o_resultado(cliente: TestClient) -> None:
    _gravar("anterior", EstadoAtualizacao.SUCESSO, notificado=True)
    assert _vista(cliente)["resultado"]["estado"] == EstadoAtualizacao.SUCESSO

    r = cliente.delete(f"{URL}/resultado")

    assert r.status_code == HTTPStatus.NO_CONTENT
    assert _vista(cliente)["resultado"] is None
