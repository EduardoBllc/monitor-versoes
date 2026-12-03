"""Reinstalação no Windows: um PowerShell destacado troca o ambiente depois que o motor sai (decisão 043)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from enum import StrEnum
from pathlib import Path
from typing import IO, Any

from motor import console, servico
from motor.config import diretorio_dados
from motor.errors import ErroDeEntrada, MotorError, RepoOcupado
from motor.inscricoes import NOME_TRAVA_INSCRICOES
from motor.instalacao import (
    PACOTE_MOTOR,
    UV,
    ArgUv,
    Registro,
    registro_de_json,
    registro_para_json,
)
from motor.trava import (
    BYTE_TRAVADO_WINDOWS,
    caminho_trava_inscricoes,
    caminho_trava_reinstalacao,
    travar_arquivo,
)

PASTA_REINSTALACAO = "reinstalacao"
ARQUIVO_ANTES = "antes.json"
ARQUIVO_COMANDO = "comando.json"
ARQUIVO_RESULTADO = "resultado"
ARQUIVO_SCRIPT = "ajudante_windows.ps1"
PRAZO_PROCESSOS_S = 60
VAR_ESTADO = "MONITOR_VERSOES_AJUDANTE_ESTADO"
POWERSHELL = "powershell.exe"
POLITICA_BYPASS = "Bypass"
CODIFICACAO = "utf-8"


class ArgPowershell(StrEnum):
    NO_PROFILE = "-NoProfile"
    EXECUTION_POLICY = "-ExecutionPolicy"
    FILE = "-File"
    PASTA = "-Pasta"
    MOTOR = "-Motor"
    AMBIENTE = "-Ambiente"
    BIN = "-Bin"
    PIDS = "-Pids"
    PRAZO_PROCESSOS = "-PrazoProcessos"
    TRAVA = "-Trava"
    BYTE_TRAVA = "-ByteTrava"


def pasta_reinstalacao() -> Path:
    return Path(diretorio_dados()) / PASTA_REINSTALACAO


def ler_antes() -> Registro:
    arquivo = pasta_reinstalacao() / ARQUIVO_ANTES
    return registro_de_json(arquivo.read_text(encoding=CODIFICACAO))


def _bin_uv() -> Path:
    # O mesmo do Get-DirUv do install.ps1: o `which` pode achar outra instalação ou nenhuma.
    try:
        feito = subprocess.run(
            [UV, ArgUv.TOOL, ArgUv.DIR, ArgUv.BIN],
            capture_output=True,
            text=True,
            check=True,
            creationflags=console.FLAGS_SEM_JANELA,
        )
    except subprocess.CalledProcessError, OSError:
        feito = None
    if feito and (pasta := feito.stdout.strip()):
        return Path(pasta.splitlines()[0])
    return Path(shutil.which(PACOTE_MOTOR) or servico.executavel_motor()).parent


Disparar = Callable[[list[str], IO[Any] | None, bool], int]


def _disparar(cmd: list[str], saida: IO[Any] | None, exigir_breakaway: bool) -> int:
    erros = subprocess.STDOUT if saida is not None else None
    # Ramo literal: as flags só existem no Windows (ver `trava.py`).
    if sys.platform != "win32":
        return subprocess.Popen(cmd, stdout=saida, stderr=erros).pid
    # Com console, FLAGS_SEM_JANELA é 0: o ajudante escreve no console de quem chamou.
    grupo = subprocess.CREATE_NEW_PROCESS_GROUP | console.FLAGS_SEM_JANELA
    try:
        # Fora do job do terminal, para não morrer junto com o trampolim.
        return subprocess.Popen(
            cmd,
            stdout=saida,
            stderr=erros,
            creationflags=grupo | subprocess.CREATE_BREAKAWAY_FROM_JOB,
        ).pid
    except OSError as e:
        if exigir_breakaway:
            # Preso ao job, o ajudante morreria com o `schtasks /end` do daemon
            # e deixaria a tarefa desativada.
            raise MotorError(
                f"não deu para disparar o ajudante fora do job do processo: {e}"
            ) from e
        # Job que não deixa sair: o ajudante fica nele e torce.
        return subprocess.Popen(
            cmd, stdout=saida, stderr=erros, creationflags=grupo
        ).pid


def entregar(
    antes: Registro,
    cmd: list[str],
    *,
    saida: IO[Any] | None = None,
    agendada: bool = False,
    disparar: Disparar = _disparar,
) -> None:
    try:
        travar_arquivo(NOME_TRAVA_INSCRICOES, caminho_trava_inscricoes()).soltar()
    except RepoOcupado:
        raise ErroDeEntrada(
            "há uma inscrição em andamento; espere ela terminar e rode de novo"
        ) from None
    pasta = pasta_reinstalacao()
    pasta.mkdir(parents=True, exist_ok=True)
    for nome in (ARQUIVO_RESULTADO, ARQUIVO_ANTES, ARQUIVO_COMANDO, ARQUIVO_SCRIPT):
        (pasta / nome).unlink(missing_ok=True)
    (pasta / ARQUIVO_ANTES).write_text(registro_para_json(antes), encoding=CODIFICACAO)
    (pasta / ARQUIVO_COMANDO).write_text(json.dumps(cmd), encoding=CODIFICACAO)
    # O original mora no ambiente que o `uv` vai trocar.
    script = pasta / ARQUIVO_SCRIPT
    shutil.copyfile(Path(__file__).with_name(ARQUIVO_SCRIPT), script)
    # O `uv tool install` também sobrescreve os `monitor-versoes*.exe` desta pasta.
    bin_uv = _bin_uv()
    pid = disparar(
        [
            POWERSHELL,
            ArgPowershell.NO_PROFILE,
            ArgPowershell.EXECUTION_POLICY,
            POLITICA_BYPASS,
            ArgPowershell.FILE,
            str(script),
            ArgPowershell.PASTA,
            str(pasta),
            ArgPowershell.MOTOR,
            servico.executavel_motor(),
            ArgPowershell.AMBIENTE,
            sys.prefix,
            ArgPowershell.BIN,
            str(bin_uv),
            ArgPowershell.PIDS,
            # O pai é o trampolim `monitor-versoes.exe`, que também trava a troca.
            f"{os.getpid()},{os.getppid()}",
            ArgPowershell.PRAZO_PROCESSOS,
            str(PRAZO_PROCESSOS_S),
            ArgPowershell.TRAVA,
            str(caminho_trava_reinstalacao()),
            ArgPowershell.BYTE_TRAVA,
            str(BYTE_TRAVADO_WINDOWS),
        ],
        saida,
        agendada,
    )
    if estado := os.environ.get(VAR_ESTADO):
        Path(estado).write_text(str(pid), encoding=CODIFICACAO)
