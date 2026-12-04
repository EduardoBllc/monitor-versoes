from __future__ import annotations

import os
import shutil
import sys
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from motor import ajudante, atualizacao_agendada, cli_instalacao, instalacao, novidades
from motor.__main__ import main
from motor.atualizacao_agendada import (
    ARQUIVO_SAIDA,
    COMANDO_EXECUTAR,
    EstadoAtualizacao,
    Resultado,
    gravar_resultado,
    ler_resultado,
    pasta_atualizacao,
)
from motor.errors import CodigoSaida
from motor.instalacao import Registro, Requisito
from motor.trava import caminho_trava_reinstalacao, ocupado
from tests.test_cli_instalacao import (
    CAMINHO_UV,
    COMMIT_A,
    COMMIT_NOVO,
    MOTOR,
    PLUGIN_A,
    PLUGINS,
    TAG_MOTOR,
    TAG_MOTOR_NOVA,
    URL_A,
    URL_MOTOR,
    Instalacao,
    _remoto,
)

ID = "abc123"
SAIDA_UV = "error: falha de rede no uv"
LINHA_ESTRANHA = "linha do PATH de quem roda"


@pytest.fixture
def inst(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Instalacao]:
    """`uv` e `ls_remote` falsos; a saída vai para o `saida.log` sem `dup2` nos fds do pytest."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("PATH", LINHA_ESTRANHA)
    # Só o PATH ampliado acha o `uv`, como sob o systemd.
    dir_uv = str(Path.home() / ".local" / "bin")
    monkeypatch.setattr(
        shutil,
        "which",
        lambda _nome: (
            CAMINHO_UV if dir_uv in os.environ["PATH"].split(os.pathsep) else None
        ),
    )
    falsa = Instalacao([Registro(MOTOR, (Requisito(PLUGIN_A, git=URL_A),))])
    monkeypatch.setattr(cli_instalacao, "ler_registro", falsa.ler_registro)
    monkeypatch.setattr(cli_instalacao, "rodar_git", falsa.rodar_git)
    monkeypatch.setattr(cli_instalacao, "executar_uv", falsa.executar_uv)
    monkeypatch.setattr(cli_instalacao, "_reinstala_pelo_ajudante", lambda: False)
    monkeypatch.setattr(novidades, "ler_registro", falsa.ler_registro)
    monkeypatch.setattr(cli_instalacao, "plugins_instalados", lambda: PLUGINS)
    monkeypatch.setattr(instalacao, "plugins_instalados", lambda: PLUGINS)
    monkeypatch.setattr(cli_instalacao, "url_do_motor", lambda: URL_MOTOR)
    abertos: list[Any] = []

    def redirecionar(log: Path) -> None:
        saida = log.open("w", encoding="utf-8", buffering=1)
        abertos.append(saida)
        monkeypatch.setattr(sys, "stdout", saida)
        monkeypatch.setattr(sys, "stderr", saida)

    monkeypatch.setattr(atualizacao_agendada, "_redirecionar", redirecionar)
    yield falsa
    for saida in abertos:
        saida.close()


def _com_novidade(inst: Instalacao) -> None:
    inst.remotos[URL_A] = _remoto(head=COMMIT_NOVO)
    inst.remotos[URL_MOTOR] = _remoto(tags=(TAG_MOTOR, TAG_MOTOR_NOVA))


def _executar_com_falha() -> None:
    with pytest.raises(SystemExit) as saiu:
        main([COMANDO_EXECUTAR, "--id", ID])
    assert saiu.value.code == CodigoSaida.ERRO


def _resultado() -> Resultado:
    r = ler_resultado()
    assert r is not None
    return r


@pytest.mark.parametrize(
    ("no_windows", "estado"),
    [(False, EstadoAtualizacao.SUCESSO), (True, EstadoAtualizacao.ENTREGUE)],
    ids=["linux-macos", "windows"],
)
def test_executar_com_novidade_grava_o_desfecho_com_o_lock_tomado(
    inst: Instalacao,
    monkeypatch: pytest.MonkeyPatch,
    no_windows: bool,
    estado: EstadoAtualizacao,
) -> None:
    _com_novidade(inst)
    monkeypatch.setattr(cli_instalacao, "_reinstala_pelo_ajudante", lambda: no_windows)
    entregues: list[dict[str, Any]] = []
    monkeypatch.setattr(
        ajudante, "entregar", lambda antes, cmd, **kw: entregues.append(kw)
    )
    gravados: list[tuple[EstadoAtualizacao, bool]] = []
    gravar = atualizacao_agendada.gravar_resultado

    def gravar_conferindo(r: Resultado) -> None:
        gravados.append((r.estado, ocupado(caminho_trava_reinstalacao())))
        gravar(r)

    monkeypatch.setattr(atualizacao_agendada, "gravar_resultado", gravar_conferindo)

    main([COMANDO_EXECUTAR, "--id", ID])

    assert gravados == [(EstadoAtualizacao.EM_CURSO, True), (estado, True)]
    r = _resultado()
    assert (r.id, r.estado) == (ID, estado)
    assert (r.fim is None) is no_windows
    assert len(inst.comandos) == (0 if no_windows else 1)
    assert entregues == (
        [{"saida": sys.stdout, "agendada": True}] if no_windows else []
    )
    assert not ocupado(caminho_trava_reinstalacao())


def test_executar_sem_novidade_grava_nada_a_reinstalar(inst: Instalacao) -> None:
    inst.remotos[URL_A] = _remoto(head=COMMIT_A)
    inst.remotos[URL_MOTOR] = _remoto(tags=(TAG_MOTOR,))

    main([COMANDO_EXECUTAR, "--id", ID])

    r = _resultado()
    assert r.estado is EstadoAtualizacao.NADA_A_REINSTALAR
    assert "nada a reinstalar" in r.mensagem
    assert inst.comandos == []


def test_executar_com_falha_do_uv_grava_falha_com_a_saida_do_uv(
    inst: Instalacao, monkeypatch: pytest.MonkeyPatch
) -> None:
    _com_novidade(inst)

    def uv_falho(cmd: list[str]) -> int:
        print(SAIDA_UV)
        return 1

    monkeypatch.setattr(cli_instalacao, "executar_uv", uv_falho)

    _executar_com_falha()

    r = _resultado()
    assert r.estado is EstadoAtualizacao.FALHA
    assert SAIDA_UV in r.mensagem
    assert r.fim is not None


def test_executar_sem_uv_no_path_ampliado_grava_falha_com_a_mensagem(
    inst: Instalacao, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(shutil, "which", lambda _nome: None)

    _executar_com_falha()

    r = _resultado()
    assert r.estado is EstadoAtualizacao.FALHA
    assert "`uv` não encontrado no PATH" in r.mensagem


def test_executar_que_nao_grava_o_desfecho_grava_falha(
    inst: Instalacao, monkeypatch: pytest.MonkeyPatch
) -> None:
    _com_novidade(inst)
    monkeypatch.setattr(cli_instalacao, "_reinstala_pelo_ajudante", lambda: True)
    monkeypatch.setattr(ajudante, "entregar", lambda antes, cmd, **kw: None)
    gravar = atualizacao_agendada.gravar_resultado

    def gravar_sem_entregue(r: Resultado) -> None:
        if r.estado is EstadoAtualizacao.ENTREGUE:
            raise PermissionError("resultado.json aberto por outro processo")
        gravar(r)

    monkeypatch.setattr(atualizacao_agendada, "gravar_resultado", gravar_sem_entregue)

    _executar_com_falha()

    r = _resultado()
    assert r.estado is EstadoAtualizacao.FALHA
    assert "PermissionError" in r.mensagem


def test_gravar_resultado_espera_o_leitor_soltar_o_arquivo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Windows: o daemon lendo o resultado.json impede a troca por instantes.
    substituir = os.replace
    recusas = [PermissionError(), PermissionError()]

    def replace_com_leitor(origem: str, destino: Path) -> None:
        if recusas:
            raise recusas.pop()
        substituir(origem, destino)

    monkeypatch.setattr(os, "replace", replace_com_leitor)
    agora = datetime.now(UTC)

    gravar_resultado(Resultado(ID, EstadoAtualizacao.SUCESSO, "", agora, agora))

    assert _resultado().estado is EstadoAtualizacao.SUCESSO


def test_executar_com_excecao_inesperada_grava_falha(
    inst: Instalacao, monkeypatch: pytest.MonkeyPatch
) -> None:
    def quebra(args: list[str], env: object) -> str:
        raise RuntimeError("bug no meio")

    monkeypatch.setattr(cli_instalacao, "rodar_git", quebra)

    _executar_com_falha()

    r = _resultado()
    assert r.estado is EstadoAtualizacao.FALHA
    assert "RuntimeError: bug no meio" in r.mensagem


@pytest.mark.parametrize(
    ("codigo", "atraso_s", "estado"),
    [
        ("0", 0, EstadoAtualizacao.SUCESSO),
        ("1", 0, EstadoAtualizacao.FALHA),
        # De um ajudante anterior, que perdeu a corrida pelo lock: não é desta entrega.
        ("1", -60, EstadoAtualizacao.ENTREGUE),
    ],
    ids=["ajudante-ok", "ajudante-falhou", "resultado-antigo"],
)
def test_ler_resultado_resolve_entregue_pelo_ajudante(
    codigo: str, atraso_s: int, estado: EstadoAtualizacao
) -> None:
    inicio = datetime.now(UTC) - timedelta(seconds=10)
    gravar_resultado(Resultado(ID, EstadoAtualizacao.ENTREGUE, "", inicio, None))
    pasta_atualizacao().joinpath(ARQUIVO_SAIDA).write_text(
        "saída do ajudante\n", encoding="utf-8"
    )
    assert _resultado().estado is EstadoAtualizacao.ENTREGUE
    arquivo = ajudante.pasta_reinstalacao() / ajudante.ARQUIVO_RESULTADO
    arquivo.parent.mkdir(parents=True)
    arquivo.write_text(codigo)
    momento = inicio.timestamp() + 5 + atraso_s
    os.utime(arquivo, (momento, momento))

    r = _resultado()

    assert (r.id, r.estado) == (ID, estado)
    if estado is not EstadoAtualizacao.ENTREGUE:
        assert r.mensagem == "saída do ajudante"
        assert r.fim is not None


def test_ler_resultado_invalido_conta_como_ausente() -> None:
    assert ler_resultado() is None
    pasta_atualizacao().mkdir(parents=True)
    pasta_atualizacao().joinpath("resultado.json").write_text("{nao e json")
    assert ler_resultado() is None
