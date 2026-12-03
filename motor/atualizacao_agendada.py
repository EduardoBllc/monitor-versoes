"""Atualização do monitor-versoes agendada pela web: o executor e o resultado gravado.

O daemon lança `atualizacao-executar` num processo à parte e acompanha o
desfecho pelo `resultado.json`; a saída do executor (e do `uv`) fica no `saida.log`.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import traceback
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path

from motor import ajudante, cli_instalacao
from motor.config import diretorio_dados
from motor.errors import CodigoSaida, MotorError, formatar_com_notas
from motor.instalacao import normalizar
from motor.trava import (
    NOME_TRAVA_REINSTALACAO,
    caminho_trava_reinstalacao,
    tomar_dono,
)

COMANDO_EXECUTAR = "atualizacao-executar"
PASTA_ATUALIZACAO = "atualizacao"
ARQUIVO_RESULTADO = "resultado.json"
ARQUIVO_SAIDA = "saida.log"
LINHAS_MENSAGEM = 20
CODIFICACAO = "utf-8"
RESULTADO_AJUDANTE_OK = "0"
# Windows: o `os.replace` falha enquanto outro processo (o daemon, a cada GET) lê o resultado.
TENTATIVAS_SUBSTITUIR = 5
ESPERA_SUBSTITUIR_S = 0.05
# ponytail: diretórios padrão do instalador do uv; gravar o caminho do uv na unit se aparecer outro
DIRETORIOS_UV = (
    Path(".local/bin"),
    Path(".cargo/bin"),
    Path("/opt/homebrew/bin"),
    Path("/usr/local/bin"),
)


class EstadoAtualizacao(StrEnum):
    EM_CURSO = "em_curso"
    # Windows: o ajudante ainda vai chamar o `uv`.
    ENTREGUE = "entregue"
    SUCESSO = "sucesso"
    NADA_A_REINSTALAR = "nada_a_reinstalar"
    FALHA = "falha"


@dataclass(frozen=True)
class Resultado:
    id: str
    estado: EstadoAtualizacao
    mensagem: str
    inicio: datetime
    fim: datetime | None
    notificado: bool = False
    dispensado: bool = False


def pasta_atualizacao() -> Path:
    return Path(diretorio_dados()) / PASTA_ATUALIZACAO


def gravar_resultado(r: Resultado) -> None:
    pasta = pasta_atualizacao()
    pasta.mkdir(parents=True, exist_ok=True)
    # Temporário na mesma pasta: o `os.replace` só é atômico no mesmo volume.
    fd, temporario = tempfile.mkstemp(dir=pasta, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding=CODIFICACAO) as f:
            json.dump(asdict(r), f, default=datetime.isoformat)
        for tentativa in range(1, TENTATIVAS_SUBSTITUIR + 1):
            try:
                os.replace(temporario, pasta / ARQUIVO_RESULTADO)
                break
            except PermissionError:
                if tentativa == TENTATIVAS_SUBSTITUIR:
                    raise
                time.sleep(ESPERA_SUBSTITUIR_S)
    except BaseException:
        Path(temporario).unlink(missing_ok=True)
        raise


def ler_resultado() -> Resultado | None:
    """O resultado gravado, com o `entregue` já resolvido pelo ajudante; `None` se não há."""
    try:
        dados = json.loads(
            (pasta_atualizacao() / ARQUIVO_RESULTADO).read_text(encoding=CODIFICACAO)
        )
        fim = dados["fim"]
        r = Resultado(
            **{
                **dados,
                "estado": EstadoAtualizacao(dados["estado"]),
                "inicio": datetime.fromisoformat(dados["inicio"]),
                "fim": fim and datetime.fromisoformat(fim),
            }
        )
    except OSError, ValueError, KeyError, TypeError:
        return None
    return _resolver_entregue(r) if r.estado is EstadoAtualizacao.ENTREGUE else r


def _resolver_entregue(r: Resultado) -> Resultado:
    arquivo = ajudante.pasta_reinstalacao() / ajudante.ARQUIVO_RESULTADO
    try:
        feito = arquivo.stat().st_mtime
        codigo = arquivo.read_text(encoding=CODIFICACAO).strip()
    except OSError:
        return r
    # Um ajudante que perdeu a corrida pelo lock também grava ali; só vale o desta entrega.
    if feito < r.inicio.timestamp():
        return r
    return replace(
        r,
        estado=EstadoAtualizacao.SUCESSO
        if codigo == RESULTADO_AJUDANTE_OK
        else EstadoAtualizacao.FALHA,
        mensagem=_cauda(pasta_atualizacao() / ARQUIVO_SAIDA),
        fim=datetime.fromtimestamp(feito, UTC),
    )


def _cauda(log: Path) -> str:
    try:
        texto = log.read_text(encoding=CODIFICACAO, errors="replace")
    except OSError:
        return ""
    return "\n".join(texto.splitlines()[-LINHAS_MENSAGEM:])


def _redirecionar(log: Path) -> None:
    # `dup2`, não `redirect_stdout`: o `uv` filho herda os fds 1 e 2. Sob o
    # `systemd-run` ou sem console, não há terminal onde a saída apareça.
    fd = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    os.dup2(fd, 1)
    os.dup2(fd, 2)
    os.close(fd)
    # Os objetos antigos podem escrever direto no console (Windows) ou nem existir.
    sys.stdout = open(1, "w", encoding=CODIFICACAO, buffering=1, closefd=False)  # noqa: SIM115
    sys.stderr = open(2, "w", encoding=CODIFICACAO, buffering=1, closefd=False)  # noqa: SIM115


def _ampliar_path() -> None:
    # O ambiente do gerenciador de serviços (systemd, launchd) não tem o PATH do shell.
    # Relativos ao home; os absolutos ficam como estão (`/` de pathlib).
    extras = [str(Path.home() / d) for d in DIRETORIOS_UV]
    os.environ["PATH"] = os.pathsep.join([os.environ.get("PATH", ""), *extras])


def _atualizar_tudo() -> bool:
    _ampliar_path()
    reg, origens = cli_instalacao._preparar()
    nomes = {normalizar(p.nome) for p in reg.plugins}
    if reg.motor.git is not None:
        nomes.add(normalizar(reg.motor.nome))
    return cli_instalacao._atualizar(reg, origens, nomes, pedido=False, agendada=True)


def _desfecho() -> EstadoAtualizacao:
    try:
        reinstalou = _atualizar_tudo()
    except SystemExit as e:
        if e.code not in (CodigoSaida.OK, None):
            raise
        reinstalou = True
    if not reinstalou:
        return EstadoAtualizacao.NADA_A_REINSTALAR
    if cli_instalacao._reinstala_pelo_ajudante():
        return EstadoAtualizacao.ENTREGUE
    return EstadoAtualizacao.SUCESSO


def executar(id: str) -> None:
    pasta = pasta_atualizacao()
    pasta.mkdir(parents=True, exist_ok=True)
    log = pasta / ARQUIVO_SAIDA
    _redirecionar(log)
    with tomar_dono(NOME_TRAVA_REINSTALACAO, caminho_trava_reinstalacao()):
        inicio = datetime.now(UTC)

        def gravar(estado: EstadoAtualizacao) -> None:
            sys.stdout.flush()
            sys.stderr.flush()
            fim = (
                None
                if estado in (EstadoAtualizacao.EM_CURSO, EstadoAtualizacao.ENTREGUE)
                else datetime.now(UTC)
            )
            gravar_resultado(Resultado(id, estado, _cauda(log), inicio, fim))

        gravar(EstadoAtualizacao.EM_CURSO)
        # Todo desfecho se grava com o lock ainda tomado: lock livre com
        # `em_curso` gravado é, para o daemon, executor que morreu. Gravar o
        # desfecho também fica no `try`: se falhar, tenta-se ao menos a falha.
        try:
            gravar(_desfecho())
        except SystemExit:
            gravar(EstadoAtualizacao.FALHA)
            raise
        except BaseException as e:
            if isinstance(e, MotorError):
                print(f"ERROR: {formatar_com_notas(e)}", file=sys.stderr)
            else:
                traceback.print_exc()
            gravar(EstadoAtualizacao.FALHA)
            if isinstance(e, Exception):
                # Já está no log e no resultado; o `main()` o repetiria.
                sys.exit(CodigoSaida.ERRO)
            raise
