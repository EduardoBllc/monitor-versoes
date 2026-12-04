"""Atualização do monitor-versoes agendada pela web: o daemon segura a trava e lança o executor.

O agendamento vive em memória, junto com o `atualizacao-agendada.lock`: se o
daemon morre antes de a atualização começar, os dois somem com ele. Depois de
lançado, quem segura o `reinstalacao.lock` é o executor, e o desfecho chega
pelo `resultado.json`.
"""

from __future__ import annotations

import logging
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path

from motor import ajudante, console, novidades, servico
from motor.atualizacao_agendada import (
    ARQUIVO_RESULTADO,
    ARQUIVO_SAIDA,
    COMANDO_EXECUTAR,
    EstadoAtualizacao,
    Resultado,
    _cauda,
    gravar_resultado,
    ler_resultado,
    pasta_atualizacao,
)
from motor.errors import (
    AtualizacaoPendente,
    ErroDeEntrada,
    MotorError,
    RecusaDeInvariante,
    RepoOcupado,
)
from motor.inscricoes import NOME_TRAVA_INSCRICOES, PREFIXO_TITULO
from motor.montagem import montar_notificador
from motor.operacoes import RepoOption
from motor.ports import Notificador
from motor.trava import (
    NOME_TRAVA_REINSTALACAO,
    Trava,
    caminho_trava,
    caminho_trava_agendada,
    caminho_trava_inscricoes,
    caminho_trava_reinstalacao,
    ocupado,
    tomar_dono,
)

log = logging.getLogger(__name__)

PRAZO_INICIO_EXECUTOR_S = 120
PRAZO_AJUDANTE_S = ajudante.PRAZO_PROCESSOS_S + 120
ARG_ID = "--id"
SYSTEMD_RUN = ("systemd-run", "--user", "--collect", "--quiet")
NOME_TRAVA_AGENDADA = "atualização agendada"
MENSAGEM_NAO_PODE = (
    "só dá para agendar com novidade e com o daemon rodando como serviço "
    "(`daemon iniciar`)"
)
MENSAGEM_JA_COMECOU = "a atualização já começou; não dá mais para cancelar"
MENSAGEM_NAO_INICIOU = "o executor não iniciou"
MENSAGEM_SEM_RESULTADO = "o executor saiu sem resultado; veja saida.log"
MENSAGEM_AJUDANTE = "o ajudante do Windows não terminou no prazo; veja saida.log"
DESFECHOS = frozenset(
    {
        EstadoAtualizacao.SUCESSO,
        EstadoAtualizacao.NADA_A_REINSTALAR,
        EstadoAtualizacao.FALHA,
    }
)
_ROTULOS = {
    EstadoAtualizacao.SUCESSO: "atualização concluída",
    EstadoAtualizacao.NADA_A_REINSTALAR: "nada a reinstalar",
    EstadoAtualizacao.FALHA: "atualização falhou",
}
# Muda a cada subida do daemon: a web recarrega quando a vê trocar.
INSTANCIA = uuid.uuid4().hex


class FaseAtualizacao(StrEnum):
    NENHUMA = "nenhuma"
    AGENDADA = "agendada"
    EM_CURSO = "em_curso"


@dataclass(frozen=True)
class VistaAtualizacao:
    estado: FaseAtualizacao
    # O agendamento deste daemon; `None` sem agendamento local.
    id: str | None
    aguardando: list[str]
    pode_agendar: bool
    # O último desfecho ainda não dispensado.
    resultado: Resultado | None
    instancia: str


def lancar_executor(id: str) -> None:
    """Sobe o `atualizacao-executar` fora do daemon, para sobreviver ao reinício dele."""
    cmd = [servico.executavel_motor(), COMANDO_EXECUTAR, ARG_ID, id]
    try:
        # Ramos literais: as flags só existem no Windows (ver `trava.py`).
        if sys.platform == "win32":
            # Pelo trampolim, para o pai que o executor passa ao ajudante não ser
            # o daemon; fora do job, para o `schtasks /end` não matar o ajudante.
            # Sem breakaway não há fallback: o ajudante morreria com o daemon.
            subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP
                | subprocess.CREATE_BREAKAWAY_FROM_JOB
                | console.FLAGS_SEM_JANELA,
            )
        elif sys.platform == "linux":
            # Fora do cgroup da unit: o `restart` do daemon não leva o executor junto.
            subprocess.run(
                [*SYSTEMD_RUN, *cmd],
                check=True,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
            )
        else:
            subprocess.Popen(cmd, stdin=subprocess.DEVNULL, start_new_session=True)
    except subprocess.CalledProcessError as e:
        raise MotorError(
            f"não deu para lançar o executor da atualização: {e.stderr.strip()}"
        ) from e
    except OSError as e:
        raise MotorError(f"não deu para lançar o executor da atualização: {e}") from e


def estado_do_servico() -> servico.EstadoServico:
    # Sem sondar a porta: quem pergunta é o próprio daemon, que responde.
    return servico.situacao(
        Path.home(), servico.consultar_do_sistema, lambda: True
    ).estado


def _ajudante_pendente() -> bool:
    """`comando.json` entregue ao ajudante do Windows que ainda não gravou o resultado.

    Cobre a janela entre a saída da CLI e o lock do ajudante, em que o
    `reinstalacao.lock` está livre.
    """
    pasta = ajudante.pasta_reinstalacao()
    try:
        entregue = (pasta / ajudante.ARQUIVO_COMANDO).stat().st_mtime
    except OSError:
        return False
    try:
        if (pasta / ajudante.ARQUIVO_RESULTADO).stat().st_mtime >= entregue:
            return False
    except OSError:
        pass
    return time.time() - entregue < PRAZO_AJUDANTE_S


def _corpo(r: Resultado) -> str:
    linhas = r.mensagem.strip().splitlines()
    rotulo = _ROTULOS[r.estado]
    return f"{rotulo}: {linhas[-1]}" if linhas else rotulo


class Agendamento:
    """A atualização agendada por este daemon, do clique até o desfecho.

    `rodada` é do laço de disparo: enquanto ele dispara inscrições, nada se lança.
    """

    def __init__(
        self,
        lancar: Callable[[str], None] = lancar_executor,
        situacao: Callable[[], servico.EstadoServico] = estado_do_servico,
        notificador: Notificador | None = None,
        relogio: Callable[[], float] = time.monotonic,
        # Os repos com operação da web rodando: a verificação com auditoria não toma lock.
        executando: Callable[[], list[str]] = list,
    ) -> None:
        self._lancar = lancar
        self._situacao = situacao
        self._notificador = notificador or montar_notificador()
        self._relogio = relogio
        self._executando = executando
        self._lock = threading.Lock()
        self.rodada = threading.Lock()
        self._fase = FaseAtualizacao.NENHUMA
        self._id: str | None = None
        self._trava: Trava | None = None
        self._aguardando: list[str] = []
        self._lancado_em = 0.0
        self._entregue_em: float | None = None

    def pode_agendar(self) -> bool:
        # Novidades primeiro: a situação do serviço é um subprocesso.
        return bool(novidades.novidades_para_exibir()) and (
            self._situacao() is servico.EstadoServico.ATIVO
        )

    def agendar(self) -> None:
        # O agendamento que já existe vale mesmo que não desse mais para agendar.
        # `pode_agendar` fica fora do lock: consulta o gerenciador de serviços.
        with self._lock:
            if self._fase is not FaseAtualizacao.NENHUMA:
                return
        if not self.pode_agendar():
            raise ErroDeEntrada(MENSAGEM_NAO_PODE)
        with self._lock:
            if self._fase is not FaseAtualizacao.NENHUMA:
                return
            try:
                self._trava = tomar_dono(NOME_TRAVA_AGENDADA, caminho_trava_agendada())
            except RepoOcupado as e:
                raise AtualizacaoPendente() from e
            self._fase = FaseAtualizacao.AGENDADA
            self._id = uuid.uuid4().hex

    def cancelar(self) -> None:
        with self._lock:
            if self._fase is FaseAtualizacao.EM_CURSO:
                raise RecusaDeInvariante(MENSAGEM_JA_COMECOU)
            self._soltar()

    def talvez_iniciar(self, repos: list[RepoOption]) -> None:
        if not self.rodada.acquire(blocking=False):
            with self._lock:
                if self._fase is FaseAtualizacao.AGENDADA:
                    self._aguardando = [NOME_TRAVA_INSCRICOES]
            return
        try:
            with self._lock:
                if self._fase is not FaseAtualizacao.AGENDADA:
                    return
                self._aguardando = _ocupados(repos, self._executando())
                if self._aguardando:
                    return
                assert self._id is not None
                self._fase = FaseAtualizacao.EM_CURSO
                try:
                    self._lancar(self._id)
                except MotorError as e:
                    agora = datetime.now(UTC)
                    gravar_resultado(
                        Resultado(
                            self._id, EstadoAtualizacao.FALHA, str(e), agora, agora
                        )
                    )
                self._lancado_em = self._relogio()
                self._conferir()
        finally:
            self.rodada.release()

    def ativo(self) -> bool:
        """Há atualização agendada ou em curso, deste daemon ou de outro processo."""
        with self._lock:
            if self._fase is not FaseAtualizacao.NENHUMA:
                return True
        return ocupado(caminho_trava_reinstalacao()) or ocupado(
            caminho_trava_agendada()
        )

    def conferir(self) -> None:
        with self._lock:
            self._conferir()

    def dispensar(self) -> None:
        with self._lock:
            r = ler_resultado()
            if r is not None and r.estado in DESFECHOS:
                gravar_resultado(replace(r, dispensado=True))

    def vista(self) -> VistaAtualizacao:
        pode = self.pode_agendar()
        with self._lock:
            self._conferir()
            fase, id, aguardando = self._fase, self._id, list(self._aguardando)
        if fase is FaseAtualizacao.NENHUMA:
            # De outro processo: a CLI reinstalando, o executor depois do
            # reinício deste daemon, ou outro daemon com agendamento.
            if ocupado(caminho_trava_reinstalacao()):
                fase = FaseAtualizacao.EM_CURSO
            elif ocupado(caminho_trava_agendada()):
                fase = FaseAtualizacao.AGENDADA
        r = ler_resultado()
        resultado = r if r and r.estado in DESFECHOS and not r.dispensado else None
        return VistaAtualizacao(fase, id, aguardando, pode, resultado, INSTANCIA)

    def _conferir(self) -> None:
        if self._fase is FaseAtualizacao.EM_CURSO:
            self._acompanhar()
        else:
            self._conferir_orfao()
        self._notificar()

    def _conferir_orfao(self) -> None:
        """`em_curso` sem executor deste agendamento: o de antes do reinício deste daemon.

        Lido depois de ver o lock livre, como em `_acompanhar`: se ainda diz
        `em_curso`, o executor morreu sem gravar o desfecho.
        """
        if ocupado(caminho_trava_reinstalacao()):
            return
        r = ler_resultado()
        if r is not None and r.estado is EstadoAtualizacao.EM_CURSO:
            self._falhar(MENSAGEM_SEM_RESULTADO, id=r.id, inicio=r.inicio)

    def _acompanhar(self) -> None:
        # Uma leitura antes e outra depois de conferir o lock: o executor grava
        # todo estado com o lock tomado, então só o que foi lido depois vale como
        # "o que ele deixou", e só o lido antes prova que ele já tinha começado.
        antes = ler_resultado()
        livre = not ocupado(caminho_trava_reinstalacao())
        r = ler_resultado()
        prazo_inicio = self._passou(self._lancado_em, PRAZO_INICIO_EXECUTOR_S)
        if (
            r is None
            and (pasta_atualizacao() / ARQUIVO_RESULTADO).exists()
            and not prazo_inicio
        ):
            # Leitura que cruzou com um `os.replace` (Windows): fica para a
            # próxima. Passado o prazo, ilegível conta como ausente.
            return
        if r is None or r.id != self._id:
            if not (livre and prazo_inicio):
                return
            r = self._falhar(MENSAGEM_NAO_INICIOU, cauda=False)
        elif r.estado is EstadoAtualizacao.EM_CURSO:
            comecou = (
                antes is not None
                and antes.id == r.id
                and antes.estado is EstadoAtualizacao.EM_CURSO
            )
            if not (livre and comecou):
                return
            r = self._falhar(MENSAGEM_SEM_RESULTADO, inicio=r.inicio)
        elif r.estado is EstadoAtualizacao.ENTREGUE:
            # O executor já saiu e o ajudante ainda não tomou o lock: quem
            # resolve é ele (matando este daemon) ou o prazo.
            if self._entregue_em is None:
                self._entregue_em = self._relogio()
            if not (livre and self._passou(self._entregue_em, PRAZO_AJUDANTE_S)):
                return
            r = self._falhar(MENSAGEM_AJUDANTE, inicio=r.inicio)
        if livre:
            self._soltar()

    def _notificar(self) -> None:
        r = ler_resultado()
        if r is None or r.estado not in DESFECHOS or r.notificado:
            return
        if self._fase is FaseAtualizacao.EM_CURSO and r.id != self._id:
            return  # o executor deste agendamento pode estar gravando por cima
        if ocupado(caminho_trava_reinstalacao()):
            return
        try:
            self._notificador.notificar(PREFIXO_TITULO, _corpo(r))
        except MotorError as e:
            log.error("notificação da atualização falhou: %s", e)
        gravar_resultado(replace(r, notificado=True))

    def _falhar(
        self,
        motivo: str,
        *,
        id: str | None = None,
        inicio: datetime | None = None,
        cauda: bool = True,
    ) -> Resultado:
        id = id or self._id
        assert id is not None
        agora = datetime.now(UTC)
        mensagem = motivo
        if cauda and (saida := _cauda(pasta_atualizacao() / ARQUIVO_SAIDA)):
            mensagem = f"{saida}\n{motivo}"
        r = Resultado(id, EstadoAtualizacao.FALHA, mensagem, inicio or agora, agora)
        gravar_resultado(r)
        return r

    def _passou(self, desde: float, prazo_s: float) -> bool:
        return self._relogio() - desde >= prazo_s

    def _soltar(self) -> None:
        if self._trava is not None:
            self._trava.soltar()
        self._trava = None
        self._fase = FaseAtualizacao.NENHUMA
        self._id = None
        self._aguardando = []
        self._entregue_em = None


def _ocupados(repos: list[RepoOption], executando: list[str]) -> list[str]:
    nomes = [
        r.nome
        for r in repos
        if r.caminho is not None and ocupado(caminho_trava(r.caminho))
    ]
    nomes += [n for n in executando if n not in nomes]
    if ocupado(caminho_trava_inscricoes()):
        nomes.append(NOME_TRAVA_INSCRICOES)
    if ocupado(caminho_trava_reinstalacao()) or _ajudante_pendente():
        nomes.append(NOME_TRAVA_REINSTALACAO)
    return nomes
