"""GitSubprocess fala com git via subprocess.

Assume git >= 2.38 (`merge-tree --write-tree`). rerere.enabled/autoUpdate
são configurados aqui, no construtor (`new_git_subprocess`) — não no
engine.
"""

from __future__ import annotations

import contextlib
import datetime
import logging
import os
import re
import subprocess
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from enum import IntEnum, StrEnum
from typing import Any, NamedTuple

from motor import console
from motor.domain.commits import origens_de_pick
from motor.domain.conflito import Estagios
from motor.domain.types import CommitRef, SituacaoDaBranch, TipsDaBranch
from motor.domain.worktrees import worktrees_a_remover
from motor.errors import (
    BackendIndisponivel,
    ErroDeEntrada,
    MotorError,
    NaoEncontrado,
    RespostaInvalida,
)
from motor.ports import CherryPickOutcome, MergePrediction
from motor.progresso import Progresso, RelatorProgresso, silencioso

logger = logging.getLogger(__name__)

SEPARADOR_CAMPO = "\x1f"
SEPARADOR_REGISTRO = "\x1e"


@contextlib.contextmanager
def _cronometrar(*args: str) -> Iterator[None]:
    inicio = time.monotonic()
    try:
        yield
    finally:
        logger.debug("git %s: %.3fs", " ".join(args), time.monotonic() - inicio)


#: Hashes por processo nas leituras em lote (`commits_meta`, `patch_ids`,
#: `changed_files_lote`). Existe pelo limite de tamanho de
#: linha de comando do SO (ARG_MAX): 500 hashes de 40 caracteres dao ~20 KB,
#: ordens de magnitude abaixo do limite de qualquer plataforma que rode isto.
_LOTE_META = 500

_PADRAO_CONFLITO = re.compile(r"^CONFLICT \([^)]*\): .* in (\S.*)$")
_PADRAO_HUNK_ORIGEM = re.compile(r"^@@ -(\d+)(?:,(\d+))? ")
# So refs/remotes/origin/: e o unico remoto que o motor usa (todo entry point
# faz fetch("origin"), os chamadores de push/remote_branch_exists passam o
# literal e avancar_para_remota o fixa).
# Aceitar qualquer remoto aqui punha no conjunto aberto uma versao que o
# BaseResolver depois nao resolve — ele so tenta refs/remotes/origin/.
_PREFIXO_REF_REMOTA = re.compile(r"^refs/remotes/origin/")
_PADRAO_VERSAO_GIT = re.compile(r"git version (\d+)\.(\d+)")
_CREDENCIAL_EM_URL = re.compile(r"(https?://)[^/@\s]+@", re.IGNORECASE)

#: Uso recente das worktrees, uma branch por linha, mais recente primeiro.
#: Fica ao lado das worktrees que descreve: e do clone, nao do estado.
_ARQUIVO_MRU = ".motor-mru"


class _Estagio(IntEnum):
    BASE = 1
    OURS = 2
    THEIRS = 3


#: Modo de entrada do índice para submódulo: o oid é commit, não blob.
_MODO_GITLINK = "160000"

#: `%(objecttype)` do `cat-file --batch-check` para objeto que é commit.
_TIPO_COMMIT = "commit"


class _Entrada(NamedTuple):
    modo: str
    oid: str


class _ListaDoIndice(StrEnum):
    ABERTOS = "--unmerged"
    RESOLVIDOS = "--resolve-undo"


#: Quadro de progresso do git: "remote: Counting objects:  25% (1/4)". A parte
#: "remote: " so aparece no que o outro lado conta.
_PADRAO_PROGRESSO_GIT = re.compile(r"^(?:remote: )?(.+?):\s+\d+% \((\d+)/(\d+)\)")

#: O git escreve a fase em ingles (e a traduziria pelo locale, dai o LC_ALL=C
#: em `_run_progresso`). Fase que nao esteja aqui passa como veio.
_FASES_GIT = {
    "Enumerating objects": "enumerando objetos",
    "Counting objects": "contando objetos",
    "Compressing objects": "comprimindo objetos",
    "Receiving objects": "recebendo objetos",
    "Resolving deltas": "resolvendo deltas",
    "Unpacking objects": "desempacotando objetos",
    "Writing objects": "escrevendo objetos",
    "Updating files": "escrevendo os arquivos da worktree",
}


def _progresso_de_quadro(quadro: str) -> Progresso | None:
    m = _PADRAO_PROGRESSO_GIT.match(quadro.strip())
    if m is None:
        return None
    fase = m.group(1)
    return Progresso(_FASES_GIT.get(fase, fase), int(m.group(2)), int(m.group(3)))


def _quadros(fd: int) -> Iterator[str]:
    """Quadros do stderr do git, que ele separa com `\r` e nao com `\n`.

    `os.read` em vez de iterar o arquivo: devolve o que ja chegou no pipe, e
    linha nenhuma termina — o progresso so apareceria quando o git acabasse.
    """
    resto = ""
    while pedaco := os.read(fd, 4096):
        resto += pedaco.decode(errors="replace")
        *quadros, resto = re.split(r"[\r\n]", resto)
        yield from quadros
    if resto:
        yield resto


def _saida_git_publica(saida: str) -> str:
    return _CREDENCIAL_EM_URL.sub(r"\1[credenciais]@", saida)


def _rodar_git(
    args: list[str], *, cwd: str | None = None, **extra: Any
) -> subprocess.CompletedProcess[str]:
    """Todo `subprocess.run` de saida textual deste adapter passa por aqui.

    Duas coisas que o contrato de `motor.ports` exige — adapter levanta
    `MotorError` ou subclasse, e nada mais — e que o subprocess nao da de graca:

    - **`OSError`.** O processo nem comeca: git ausente do PATH, `cwd` que sumiu
      (worktree apagada debaixo do run), fd esgotado. Sai como
      `BackendIndisponivel` em vez de vazar cru. Importa mais desde que os
      `except` dos services estreitaram para `MotorError`: o que esta fora do
      contrato deixou de degradar e passou a virar traceback.
    - **`errors="replace"`.** `text=True` decodifica em modo ESTRITO, entao um
      byte invalido na saida do git levanta `UnicodeDecodeError` no meio de uma
      varredura e mata o comando inteiro. Historico alheio nao e nosso para
      reescrever, e perder um acento e melhor que perder o commit.
    """
    try:
        return subprocess.run(
            args,
            cwd=cwd,
            capture_output=True,
            text=True,
            # Sem `encoding`, o Windows decodificaria em cp1252 a saída UTF-8 do git.
            encoding="utf-8",
            errors="replace",
            check=False,
            creationflags=console.FLAGS_SEM_JANELA,
            **extra,
        )
    except OSError as e:
        raise BackendIndisponivel(f"git {' '.join(args[1:])}: {e}") from e


def _rodar_git_bytes(
    args: list[str], *, cwd: str | None = None
) -> subprocess.CompletedProcess[bytes]:
    """`_rodar_git` sem decode: `read_file` devolve bytes por contrato da porta,
    e `diff --quiet` so olha o returncode. A guarda de `OSError` e a mesma.
    """
    try:
        return subprocess.run(
            args,
            cwd=cwd,
            capture_output=True,
            check=False,
            creationflags=console.FLAGS_SEM_JANELA,
        )
    except OSError as e:
        raise BackendIndisponivel(f"git {' '.join(args[1:])}: {e}") from e


# merge-tree --write-tree
_GIT_MINIMO = (2, 38)


def _checar_versao_git() -> None:
    proc = _rodar_git(["git", "version"])
    if proc.returncode != 0:
        raise BackendIndisponivel(f"git nao encontrado: exit status {proc.returncode}")
    m = _PADRAO_VERSAO_GIT.match(proc.stdout.strip())
    if not m:
        return  # formato inesperado - nao bloqueia, so nao valida
    major, minor = int(m.group(1)), int(m.group(2))
    if (major, minor) < _GIT_MINIMO:
        raise BackendIndisponivel(
            f"git {major}.{minor} encontrado, motor precisa de >= 2.38 "
            "(merge-tree --write-tree)"
        )


def _parse_log(out: str) -> list[CommitRef]:
    if out == "":
        return []
    resultado: list[CommitRef] = []
    for bruta in out.split(SEPARADOR_REGISTRO):
        entrada = bruta.strip("\n")
        if entrada == "":
            continue
        campos = entrada.split(SEPARADOR_CAMPO, 2)
        if len(campos) != 3:  # noqa: PLR2004 - campos do --format, split(..., 2)
            continue
        try:
            data = datetime.datetime.fromisoformat(campos[1])
        except ValueError as e:
            raise RespostaInvalida(f"parseando data do commit {campos[0]}: {e}") from e
        resultado.append(
            CommitRef(hash_origem=campos[0], commit_date=data, msg=campos[2])
        )
    return resultado


def _parse_metas(out: str) -> dict[str, CommitRef]:
    """Igual ao `_parse_log`, com o campo de parent no meio.

    Separado em vez de generalizar o outro: as varreduras de range nao pedem
    parent, e formato de log e o tipo de codigo em que um parametro booleano
    depois vira o bug de campo trocado.
    """
    resultado: dict[str, CommitRef] = {}
    for bruta in out.split(SEPARADOR_REGISTRO):
        entrada = bruta.strip("\n")
        if entrada == "":
            continue
        campos = entrada.split(SEPARADOR_CAMPO, 3)
        if len(campos) != 4:  # noqa: PLR2004 - campos do --format, split(..., 3)
            continue
        try:
            data = datetime.datetime.fromisoformat(campos[1])
        except ValueError as e:
            raise RespostaInvalida(f"parseando data do commit {campos[0]}: {e}") from e
        # %P traz todos os pais separados por espaco; commit_meta usa `hash^`,
        # que e o primeiro. Commit raiz nao tem nenhum e cai em "" — mesmo
        # fallback do rev-parse que falha la.
        resultado[campos[0]] = CommitRef(
            hash_origem=campos[0],
            commit_date=data,
            msg=campos[3],
            parent=campos[2].split(" ")[0],
        )
    return resultado


def _por_hash[T](metodo: Callable[[str], T], lote: list[str]) -> dict[str, T]:
    """Fallback de lote que falhou: um processo por hash, omitindo os que falham."""
    resultado: dict[str, T] = {}
    for h in lote:
        try:
            resultado[h] = metodo(h)
        except MotorError:
            continue
    return resultado


def _ranges_de_hunks(diff: str) -> list[tuple[int, int]]:
    """Ranges do lado `a` de um diff -U0 — coordenadas do lado esquerdo, que e
    exatamente o que o `log -L` exige (ele rastreia a partir da revisao final
    do range, e nas nossas chamadas essa revisao e o proprio lado `a`).

    Comprimento 0 aparece em dois casos e os dois precisam de tratamento:
    insercao pura (`@@ -3,0 +4 @@`, ancorada *depois* da linha 3) e arquivo
    inexistente no lado `a` (`@@ -0,0 +1,5 @@`). O primeiro colapsa na linha de
    ancoragem; o segundo devolve inicio 0, que o chamador usa para saber que
    nao ha linha nenhuma a rastrear.
    """
    ranges: list[tuple[int, int]] = []
    for linha in diff.split("\n"):
        m = _PADRAO_HUNK_ORIGEM.match(linha)
        if m is None:
            continue
        inicio = int(m.group(1))
        tamanho = 1 if m.group(2) is None else int(m.group(2))
        if tamanho == 0:
            ranges.append((inicio, inicio))
        else:
            ranges.append((inicio, inicio + tamanho - 1))
    return ranges


def _parse_conflict_files(out: str) -> list[str]:
    arquivos: list[str] = []
    for linha in out.split("\n"):
        m = _PADRAO_CONFLITO.match(linha)
        if m:
            arquivos.append(m.group(1))
    return arquivos


@dataclass
class GitSubprocess:
    repo_path: str
    #: Relator do `fetch`, que e a espera mais longa do motor. Entra por
    #: construtor e nao pela porta, como todo relator (ver motor/progresso.py).
    progresso: RelatorProgresso = silencioso
    _current_branch: str = field(default="", repr=False)

    def _dir_worktrees(self) -> str:
        base = os.path.basename(self.repo_path.rstrip(os.sep))
        parent = os.path.dirname(self.repo_path.rstrip(os.sep))
        return os.path.join(parent, base + "-worktrees")

    def _worktree_dir(self, branch: str) -> str:
        return os.path.join(self._dir_worktrees(), branch)

    def _ler_mru(self) -> list[str]:
        """Uso recente, mais recente primeiro. Arquivo ausente ou ilegivel vira
        lista vazia: e cache local, nao estado. Quem cai no fallback so perde a
        ordem por uso, e `worktrees_a_remover` degrada para a ordem do esquema.
        """
        try:
            with open(self._caminho_mru(), encoding="utf-8") as f:
                return [linha.strip() for linha in f if linha.strip()]
        except OSError, UnicodeDecodeError:
            return []

    def _caminho_mru(self) -> str:
        return os.path.join(self._dir_worktrees(), _ARQUIVO_MRU)

    def _gravar_mru(self, ordem: list[str]) -> None:
        """Temp + os.replace: dois `motor` no mesmo repo trocam o arquivo
        inteiro de uma vez em vez de deixar meia linha escrita. Falha de
        escrita e engolida — derrubar a operacao do operador por causa de um
        cache de ordenacao seria pior que perder a ordem.
        """
        caminho = self._caminho_mru()
        temp = f"{caminho}.{os.getpid()}.tmp"
        try:
            os.makedirs(os.path.dirname(caminho), exist_ok=True)
            with open(temp, "w", encoding="utf-8") as f:
                f.write("".join(f"{v}\n" for v in ordem))
            os.replace(temp, caminho)
        except OSError:
            with contextlib.suppress(OSError):
                os.unlink(temp)

    def _registrar_uso(self, branch: str) -> None:
        """Move a branch para o topo do mru. Chamado nos dois momentos "agora
        estou trabalhando aqui": `use_worktree` e `worktree_add`.
        """
        self._gravar_mru([branch, *(v for v in self._ler_mru() if v != branch)])

    def _run(self, dir_: str, *args: str) -> None:
        with _cronometrar(*args):
            proc = _rodar_git(["git", *args], cwd=dir_)
        if proc.returncode != 0:
            saida = _saida_git_publica((proc.stdout or "") + (proc.stderr or ""))
            raise MotorError(
                f"git {' '.join(args)}: exit status {proc.returncode}: {saida}"
            )

    def _run_progresso(self, dir_: str, *args: str) -> None:
        """`_run` que relata as fases pelo caminho.

        Nem todo comando conta sozinho num pipe: o `fetch` so conta com
        `--progress` (o default e contar apenas em TTY), enquanto o checkout do
        `worktree add` conta de qualquer jeito, depois de uns 2s de trabalho.
        """
        with _cronometrar(*args):
            try:
                proc = subprocess.Popen(
                    ["git", *args],
                    cwd=dir_,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    env={**os.environ, "LC_ALL": "C"},
                    creationflags=console.FLAGS_SEM_JANELA,
                )
            except OSError as e:
                raise BackendIndisponivel(f"git {' '.join(args)}: {e}") from e
            assert proc.stdout is not None
            saida: list[str] = []
            for quadro in _quadros(proc.stdout.fileno()):
                saida.append(quadro)
                relato = _progresso_de_quadro(quadro)
                if relato is not None:
                    self.progresso(relato)
            codigo = proc.wait()
        if codigo != 0:
            texto = _saida_git_publica("\n".join(saida))
            raise MotorError(f"git {' '.join(args)}: exit status {codigo}: {texto}")

    def _output(self, dir_: str, *args: str) -> str:
        with _cronometrar(*args):
            proc = _rodar_git(["git", *args], cwd=dir_)
        if proc.returncode != 0:
            raise MotorError(
                f"git {' '.join(args)}: exit status {proc.returncode}: "
                f"{_saida_git_publica(proc.stderr)}"
            )
        return proc.stdout.strip()

    # -- GitRepo --------------------------------------------------------

    def merge_base(self, a: str, b: str, /) -> str:
        return self._output(self.repo_path, "merge-base", a, b)

    def is_ancestor(self, commit: str, branch: str, /) -> bool:
        with _cronometrar("merge-base", "--is-ancestor", commit, branch):
            proc = _rodar_git(
                ["git", "merge-base", "--is-ancestor", commit, branch],
                cwd=self.repo_path,
            )
        if proc.returncode == 0:
            return True
        if proc.returncode == 1:
            return False
        # Commit que não existe no clone (PR rebaseada, squash, fetch parcial) dá
        # exit 128 como qualquer outra falha: só ele vira False, e só se a branch
        # existe; branch ausente continua erro.
        commit_existe = _rodar_git(
            ["git", "cat-file", "-e", f"{commit}^{{commit}}"], cwd=self.repo_path
        )
        branch_existe = _rodar_git(
            ["git", "rev-parse", "--verify", "--quiet", f"{branch}^{{commit}}"],
            cwd=self.repo_path,
        )
        if commit_existe.returncode != 0 and branch_existe.returncode == 0:
            return False
        raise MotorError(
            "git merge-base --is-ancestor: exit status "
            f"{proc.returncode}: {_saida_git_publica(proc.stderr)}"
        )

    def search_commits(self, padroes: list[str], refs: str, /) -> list[CommitRef]:
        args = [
            "log",
            refs,
            "--no-merges",
            # -i: a referencia da tarefa e digitada a mao, e a caixa dela nao e
            # dado. O match exato (match_exato) tambem ignora caixa — os dois
            # andam juntos.
            "-i",
            # -F: o termo vem do padrao de referencia e do ID, que sao texto,
            # nao regex. Sem ele, `[PAY-12]` vira classe de caracteres e o git
            # recusa o intervalo `Y-1`.
            "-F",
            f"--format=%H{SEPARADOR_CAMPO}%aI{SEPARADOR_CAMPO}%B{SEPARADOR_REGISTRO}",
        ]
        for p in padroes:
            if p != "":
                args.append(f"--grep={p}")
        out = self._output(self.repo_path, *args)
        return _parse_log(out)

    def commits_in_range(self, from_: str, to: str, /) -> list[CommitRef]:
        out = self._output(
            self.repo_path,
            "log",
            f"{from_}..{to}",
            f"--format=%H{SEPARADOR_CAMPO}%aI{SEPARADOR_CAMPO}%B{SEPARADOR_REGISTRO}",
        )
        return _parse_log(out)

    def commit_meta(self, hash: str, /) -> CommitRef:
        # %cI (data do COMMITTER), nao %aI como nas varreduras de range: o unico
        # consumidor de commit_date daqui e a data de liberacao (a tag aponta um
        # commit, e "quando essa versao saiu" e quando o commit entrou nesta
        # branch). Num cherry-pick a data do autor e a da escrita original, que
        # pode ser de meses antes. As varreduras seguem em %aI, a mesma data
        # que o host de PR devolve.
        out = self._output(
            self.repo_path,
            "show",
            "-s",
            f"--format=%H{SEPARADOR_CAMPO}%cI{SEPARADOR_CAMPO}%B",
            hash,
        )
        campos = out.split(SEPARADOR_CAMPO, 2)
        if len(campos) != 3:  # noqa: PLR2004 - campos do --format, split(..., 2)
            raise RespostaInvalida(f"saida inesperada de git show: {out!r}")
        try:
            data = datetime.datetime.fromisoformat(campos[1])
        except ValueError as e:
            raise RespostaInvalida(f"parseando data do commit {campos[0]}: {e}") from e
        try:
            parent = self._output(self.repo_path, "rev-parse", hash + "^")
        except MotorError:
            parent = ""
        return CommitRef(
            hash_origem=campos[0], commit_date=data, msg=campos[2], parent=parent
        )

    def commits_meta(self, hashes: list[str], /) -> dict[str, CommitRef]:
        # `--no-walk=unsorted` para nao andar pelos ancestrais e devolver so os
        # hashes pedidos; `--ignore-missing` para um hash que nao existe mais no
        # repo (rebase, gc) nao derrubar o lote inteiro.
        #
        # A lista vazia sai daqui sem chamar git de proposito: `git log` sem
        # revisao nenhuma assume HEAD, e o lote todo invalido cairia no mesmo
        # caminho. Como o retorno e chaveado pelo %H que voltou, um HEAD
        # intrometido some no lookup de quem chamou — mas gastar processo para
        # nada nao.
        encontrados: dict[str, CommitRef] = {}
        for inicio in range(0, len(hashes), _LOTE_META):
            lote = hashes[inicio : inicio + _LOTE_META]
            with _cronometrar("log", "--no-walk", f"({len(lote)} hashes)"):
                out = self._output(
                    self.repo_path,
                    "log",
                    "--no-walk=unsorted",
                    "--ignore-missing",
                    f"--format=%H{SEPARADOR_CAMPO}%cI{SEPARADOR_CAMPO}%P"
                    f"{SEPARADOR_CAMPO}%B{SEPARADOR_REGISTRO}",
                    *lote,
                )
            encontrados.update(_parse_metas(out))
        return encontrados

    def ordem_topologica(self, hashes: list[str], /) -> list[str]:
        # Lista vazia sai sem git: `rev-list` sem revisao nenhuma e erro.
        if not hashes:
            return []
        # Sem `--not <merge-base --octopus>`: quando o commit mais antigo do lote
        # e ancestral dos outros, ele E a base, e o `--not` o tiraria do retorno.
        # ponytail: anda o historico inteiro (~0,2s em 40 mil commits); limitar
        # o walk se um repo crescer a ponto de pesar.
        pedidos = set(hashes)
        out = self._output(
            self.repo_path,
            "rev-list",
            "--topo-order",
            "--reverse",
            "--ignore-missing",
            *hashes,
        )
        return [h for h in out.splitlines() if h in pedidos]

    def patch_id(self, hash: str, /) -> str:
        pids = self._patch_ids_do_lote([hash])
        if not pids:
            raise RespostaInvalida(f"patch-id vazio para {hash}")
        # next(iter) e nao pids[hash]: o git devolve o hash completo, e quem
        # chama pode ter passado um abreviado.
        return next(iter(pids.values()))

    def changed_files(self, hash: str, /) -> frozenset[str]:
        out = self._output(
            self.repo_path, "diff-tree", "--no-commit-id", "--name-only", "-r", hash
        )
        return frozenset(nome for nome in out.split("\n") if nome != "")

    def patch_ids(self, hashes: list[str], /) -> dict[str, str]:
        return self._em_lotes(hashes, self._patch_ids_do_lote, self.patch_id)

    def _em_lotes[T](
        self,
        hashes: list[str],
        ler_lote: Callable[[list[str]], dict[str, T]],
        ler_um: Callable[[str], T],
    ) -> dict[str, T]:
        encontrados: dict[str, T] = {}
        for inicio in range(0, len(hashes), _LOTE_META):
            lote = hashes[inicio : inicio + _LOTE_META]
            try:
                encontrados.update(ler_lote(lote))
                continue
            except MotorError:
                # um hash desconhecido derruba o lote inteiro: refaz so com os
                # commits que existem, e o por hash fica de ultimo recurso
                try:
                    conhecidos = self._commits_conhecidos(lote)
                except MotorError:
                    encontrados.update(_por_hash(ler_um, lote))
                    continue
            # lista vazia nao vai ao git: `show`/`log` sem revisao assumem HEAD
            if not conhecidos:
                continue
            try:
                encontrados.update(ler_lote(conhecidos))
            except MotorError:
                encontrados.update(_por_hash(ler_um, conhecidos))
        return encontrados

    def _commits_conhecidos(self, lote: list[str]) -> list[str]:
        with _cronometrar("cat-file", "--batch-check", f"({len(lote)} hashes)"):
            proc = _rodar_git(
                ["git", "cat-file", "--batch-check=%(objecttype)"],
                cwd=self.repo_path,
                input="".join(f"{h}\n" for h in lote),
            )
        if proc.returncode != 0:
            raise MotorError(
                f"git cat-file --batch-check: exit status {proc.returncode}: "
                f"{_saida_git_publica(proc.stderr)}"
            )
        # uma linha por hash, na ordem; o desconhecido sai "<hash> missing"
        tipos = proc.stdout.splitlines()
        if len(tipos) != len(lote):
            raise RespostaInvalida(
                f"cat-file --batch-check: {len(tipos)} linhas para {len(lote)} hashes"
            )
        return [h for h, tipo in zip(lote, tipos, strict=True) if tipo == _TIPO_COMMIT]

    def _patch_ids_do_lote(self, lote: list[str]) -> dict[str, str]:
        with _cronometrar("show", f"({len(lote)} hashes)", "|", "patch-id"):
            try:
                show = subprocess.Popen(
                    ["git", "show", *lote],
                    cwd=self.repo_path,
                    stdout=subprocess.PIPE,
                    # O erro levantado abaixo so usa o returncode, entao esse
                    # stderr nunca foi lido — sem DEVNULL ele era herdado e ia
                    # direto para o terminal, rasgando o desenho da TUI.
                    stderr=subprocess.DEVNULL,
                    creationflags=console.FLAGS_SEM_JANELA,
                )
            except OSError as e:
                raise BackendIndisponivel(f"git show {' '.join(lote)}: {e}") from e
            try:
                patch = _rodar_git(
                    ["git", "patch-id", "--stable"],
                    cwd=self.repo_path,
                    stdin=show.stdout,
                )
            finally:
                if show.stdout is not None:
                    show.stdout.close()
                show_ret = show.wait()
        if show_ret != 0:
            raise MotorError(f"git show {' '.join(lote)}: exit status {show_ret}")
        if patch.returncode != 0:
            raise MotorError(
                "git patch-id --stable: exit status "
                f"{patch.returncode}: {_saida_git_publica(patch.stderr)}"
            )
        # uma linha `<patch-id> <commit>` por commit com patch
        pids: dict[str, str] = {}
        for linha in patch.stdout.splitlines():
            match linha.split():
                case [pid, commit]:
                    pids[commit] = pid
                case _:
                    raise RespostaInvalida(f"linha inesperada do patch-id: {linha!r}")
        return pids

    def changed_files_lote(self, hashes: list[str], /) -> dict[str, frozenset[str]]:
        return self._em_lotes(hashes, self._changed_files_do_lote, self.changed_files)

    def _changed_files_do_lote(self, lote: list[str]) -> dict[str, frozenset[str]]:
        # Sem `--ignore-missing`: o hash desconhecido tem de faltar no
        # retorno, e so a falha do lote o distingue de commit sem arquivo.
        # showRoot=false e --no-renames imitam o `diff-tree` unitario.
        out = self._output(
            self.repo_path,
            "-c",
            "log.showRoot=false",
            "log",
            "--no-walk=unsorted",
            "--no-renames",
            "--no-show-signature",
            "--name-only",
            f"--format={SEPARADOR_REGISTRO}%H",
            *lote,
        )
        # `_output` faz strip(), e o Python conta \x1e como espaço: o
        # separador do primeiro registro some, por isso o filtro e nao [1:].
        encontrados: dict[str, frozenset[str]] = {}
        for bruta in filter(None, out.split(SEPARADOR_REGISTRO)):
            commit, *nomes = bruta.split("\n")
            encontrados[commit] = frozenset(n for n in nomes if n != "")
        return encontrados

    def resolve_ref(self, ref: str, /) -> str:
        # ^{commit} descasca tag anotada: as tags de release deste projeto sao
        # anotadas, e `rev-parse refs/tags/X` devolve o SHA do OBJETO DE TAG,
        # nao do commit. Sem descascar, BaseResolver gravaria esse SHA em
        # versao.base_commit (coluna de auditoria que entao nao nomeia commit
        # nenhum: `git show` mostra a tag e o join com
        # atribuicao_commit.hash_origem nao acha nada) e commit_meta devolveria
        # "tag X\nTagger: ...". No-op para branch, tag leve e hash cru — X^{commit}
        # nao muda nada quando X ja resolve para um commit.
        return self._output(self.repo_path, "rev-parse", f"{ref}^{{commit}}")

    def use_worktree(self, branch: str, /) -> None:
        """Se a worktree ja existe em disco, so usa. Senao, tenta adotar uma
        branch ja existente (local ou remota) - caso de branch de versao
        criada manualmente (ex: pela interface do host) sem passar por `criar`."""
        dir_ = self._worktree_dir(branch)
        if not os.path.exists(dir_):
            try:
                self._run_progresso(self.repo_path, "worktree", "add", dir_, branch)
            except MotorError as e:
                raise NaoEncontrado(
                    f"worktree de {branch} nao encontrada em {dir_} e branch "
                    f"{branch} nao existe pra adotar (rode 'monitor-versoes criar {branch}' "
                    f"primeiro): {e}"
                ) from e
        self._registrar_uso(branch)
        self._current_branch = branch

    def worktree_atual(self, /) -> str:
        return self._worktree_dir(self._current_branch)

    def cherry_pick_x(self, hash: str, /) -> CherryPickOutcome:
        dir_ = self._worktree_dir(self._current_branch)
        with _cronometrar("cherry-pick", "-x", hash):
            proc = _rodar_git(["git", "cherry-pick", "-x", hash], cwd=dir_)
        if proc.returncode == 0:
            return CherryPickOutcome.APLICADO
        _, pendente = self.pending_cherry_pick()
        if pendente:
            return self._conflito_ou_vazio(dir_)
        saida = _saida_git_publica((proc.stdout or "") + (proc.stderr or ""))
        raise MotorError(
            f"git cherry-pick -x {hash}: exit status {proc.returncode}: {saida}"
        )

    def _conflito_ou_vazio(self, dir_: str) -> CherryPickOutcome:
        """Separa "conflito a resolver" de "pick vazio" — os dois saem com erro
        e deixam CHERRY_PICK_HEAD aberto.

        A decisao e estrutural, nao pela mensagem: "The previous cherry-pick is
        now empty" e traduzida pelo locale do operador, e casar substring de
        saida de git aqui quebraria em maquina que nao esta em ingles.

        Vazio = nenhum path em conflito E indice igual ao HEAD (nada a
        commitar). O caminho do rerere.autoUpdate (docs/decisoes/013-conflito-e-checkpoint.md)
        tambem nao tem path em
        conflito, mas deixa a resolucao staged, entao o diff contra o HEAD nao e
        vazio e ele continua CONFLITO — que e o que o `atualizar` espera para
        chamar o --continue.
        """
        if self.conflicted_paths():
            return CherryPickOutcome.CONFLITO
        with _cronometrar("diff", "--cached", "--quiet"):
            proc = _rodar_git(["git", "diff", "--cached", "--quiet", "HEAD"], cwd=dir_)
        if proc.returncode == 0:
            return CherryPickOutcome.VAZIO
        return CherryPickOutcome.CONFLITO

    def conflicted_paths(self) -> list[str]:
        dir_ = self._worktree_dir(self._current_branch)
        out = self._output(dir_, "diff", "--name-only", "--diff-filter=U")
        if out == "":
            return []
        return out.split("\n")

    def pending_cherry_pick(self) -> tuple[str, bool]:
        return self._pendencia_pick(self._worktree_dir(self._current_branch))

    def _pendencia_pick(self, dir_: str) -> tuple[str, bool]:
        try:
            hash_ = self._output(dir_, "rev-parse", "CHERRY_PICK_HEAD")
        except MotorError:
            return "", False
        return hash_, True

    def _caminho_na_worktree(self, caminho: str) -> str:
        raiz = os.path.realpath(self._worktree_dir(self._current_branch))
        if os.path.islink(os.path.join(raiz, caminho)):
            raise ErroDeEntrada(f"caminho e link simbolico: {caminho}")
        completo = os.path.realpath(os.path.join(raiz, caminho))
        if os.path.commonpath([raiz, completo]) != raiz or completo == raiz:
            raise ErroDeEntrada(f"caminho fora da worktree: {caminho}")
        return completo

    def _git_literal(self, *args: str) -> str:
        # Sem pathspec mágico: o caminho é sempre um arquivo, nunca um glob.
        dir_ = self._worktree_dir(self._current_branch)
        return self._output(dir_, "--literal-pathspecs", *args)

    def _entradas(
        self, lista: _ListaDoIndice, *caminho: str
    ) -> dict[str, dict[int, _Entrada]]:
        """`ls-files <opcao> -z`: caminho -> estágio -> (modo, oid)."""
        entradas: dict[str, dict[int, _Entrada]] = {}
        for registro in self._git_literal(
            "ls-files", lista, "-z", "--", *caminho
        ).split("\0"):
            if registro:
                info, nome = registro.split("\t", 1)
                modo, oid, estagio = info.split(" ")
                entradas.setdefault(nome, {})[int(estagio)] = _Entrada(modo, oid)
        return entradas

    def arquivos_do_pick(self) -> dict[str, bool]:
        # O resolve-undo sobrevive ao commit do pick; sem pick aberto, não vale.
        if not self.pending_cherry_pick()[1]:
            return {}
        abertos = self._entradas(_ListaDoIndice.ABERTOS)
        resolvidos = self._entradas(_ListaDoIndice.RESOLVIDOS)
        return {**{c: True for c in resolvidos}, **{c: False for c in abertos}}

    def _blob(self, oid: str) -> bytes:
        dir_ = self._worktree_dir(self._current_branch)
        proc = _rodar_git_bytes(["git", "cat-file", "blob", oid], cwd=dir_)
        if proc.returncode != 0:
            raise MotorError(
                f"git cat-file blob {oid}: exit status {proc.returncode}: "
                f"{_saida_git_publica(proc.stderr.decode(errors='replace'))}"
            )
        return proc.stdout

    def _oids(self, caminho: str) -> dict[int, _Entrada]:
        oids = (
            self._entradas(_ListaDoIndice.ABERTOS, caminho).get(caminho)
            or self._entradas(_ListaDoIndice.RESOLVIDOS, caminho).get(caminho)
            if self.pending_cherry_pick()[1]
            else None
        )
        if not oids:
            raise NaoEncontrado(f"{caminho} nao esta no conflito do pick")
        return oids

    def disco_bytes(self, caminho: str, /) -> bytes | None:
        if os.path.islink(
            os.path.join(self._worktree_dir(self._current_branch), caminho)
        ):
            return None
        completo = self._caminho_na_worktree(caminho)
        if not os.path.isfile(completo):
            return None
        with open(completo, "rb") as f:
            return f.read()

    def estagios(self, caminho: str, /) -> Estagios:
        oids = self._oids(caminho)
        disco = self.disco_bytes(caminho)
        no_disco = os.path.join(self._worktree_dir(self._current_branch), caminho)
        # Submódulo, link e diretório viram OUTRO: listados e nunca resolvidos pela web.
        if (disco is None and os.path.lexists(no_disco)) or any(
            e.modo == _MODO_GITLINK for e in oids.values()
        ):
            return Estagios(None, None, None, None, binario=True)
        lados = [self._blob(oids[e].oid) if e in oids else None for e in _Estagio]
        try:
            base, ours, theirs, texto = (
                None if b is None else b.decode("utf-8") for b in [*lados, disco]
            )
        except UnicodeDecodeError:
            return Estagios(None, None, None, None, binario=True)
        return Estagios(base, ours, theirs, texto, binario=False)

    def resolver(self, caminho: str, conteudo: str | None, /) -> None:
        completo = self._caminho_na_worktree(caminho)
        if conteudo is None:
            self._git_literal("rm", "-q", "--cached", "--", caminho)
            with contextlib.suppress(FileNotFoundError):
                os.remove(completo)
            return
        os.makedirs(os.path.dirname(completo), exist_ok=True)
        with open(completo, "wb") as f:
            f.write(conteudo.encode())
        self._git_literal("add", "--", caminho)

    def reabrir(self, caminho: str, /) -> None:
        completo = self._caminho_na_worktree(caminho)
        oids = self._oids(caminho)
        self._git_literal("update-index", "--unresolve", "--", caminho)
        if _Estagio.OURS in oids and _Estagio.THEIRS in oids:
            self._git_literal("checkout", "-m", "--", caminho)
            return
        # checkout -m recusa modify/delete; o pick deixou no disco o lado que restou.
        presente = oids.get(_Estagio.OURS) or oids[_Estagio.THEIRS]
        os.makedirs(os.path.dirname(completo), exist_ok=True)
        with open(completo, "wb") as f:
            f.write(self._blob(presente.oid))

    def continue_cherry_pick(self) -> CherryPickOutcome:
        dir_ = self._worktree_dir(self._current_branch)
        self._run(dir_, "add", "-A")
        env = os.environ.copy()
        env["GIT_EDITOR"] = "true"
        with _cronometrar("cherry-pick", "--continue"):
            proc = _rodar_git(["git", "cherry-pick", "--continue"], cwd=dir_, env=env)
        if proc.returncode == 0:
            return CherryPickOutcome.APLICADO
        # Resolucao que zerou o diff: o --continue nunca fecha esse pick, por
        # mais vezes que o operador tente. Sem devolver VAZIO aqui, o motor
        # levantava MotorError e deixava o pick aberto na worktree — o
        # `atualizar` seguinte morria na mesma pedra.
        _, pendente = self.pending_cherry_pick()
        if pendente and self._conflito_ou_vazio(dir_) == CherryPickOutcome.VAZIO:
            return CherryPickOutcome.VAZIO
        saida = _saida_git_publica((proc.stdout or "") + (proc.stderr or ""))
        raise MotorError(
            f"git cherry-pick --continue: exit status {proc.returncode}: {saida}"
        )

    def commit_pick_vazio(self) -> None:
        """`git commit --allow-empty` do pick pendente.

        Fecha o pick com um commit sem diff, mas com a mensagem original e o
        trailer `(cherry picked from commit X)` — que e o que faz o nivel 2 do
        oraculo de presenca reconhecer o commit nos runs seguintes. Sem isso o
        `--skip` deixaria o commit fora do historico e sem trailer, e todo
        `verificar` o devolveria como faltante para sempre.

        `--cleanup=strip` tira as linhas "# Conflicts:" que o git deixa na
        mensagem preparada quando o vazio vem de resolucao de conflito.
        """
        dir_ = self._worktree_dir(self._current_branch)
        env = os.environ.copy()
        env["GIT_EDITOR"] = "true"
        with _cronometrar("commit", "--allow-empty"):
            proc = _rodar_git(
                ["git", "commit", "--allow-empty", "--no-edit", "--cleanup=strip"],
                cwd=dir_,
                env=env,
            )
        if proc.returncode != 0:
            saida = _saida_git_publica((proc.stdout or "") + (proc.stderr or ""))
            raise MotorError(
                f"git commit --allow-empty: exit status {proc.returncode}: {saida}"
            )

    def abort_cherry_pick(self) -> None:
        self._run(self._worktree_dir(self._current_branch), "cherry-pick", "--abort")

    def predict_merge(
        self, parent: str, branch_tip: str, commit: str, /
    ) -> MergePrediction:
        args = (
            "merge-tree",
            "--write-tree",
            f"--merge-base={parent}",
            branch_tip,
            commit,
        )
        with _cronometrar(*args):
            proc = _rodar_git(["git", *args], cwd=self.repo_path)
        if proc.returncode == 0:
            return MergePrediction(
                conflita=False,
                arquivos_conflito=[],
                arvore_resultante=proc.stdout.strip(),
            )
        saida = _saida_git_publica((proc.stdout or "") + (proc.stderr or ""))
        if proc.returncode == 1:
            return MergePrediction(
                conflita=True, arquivos_conflito=_parse_conflict_files(saida)
            )
        raise MotorError(
            f"git merge-tree --write-tree --merge-base={parent} {branch_tip} {commit}: "
            f"exit status {proc.returncode}: {saida}"
        )

    def culpados_por_linha(
        self, base: str, parent: str, commit: str, arquivos: list[str], /
    ) -> dict[str, list[CommitRef]]:
        formato = (
            f"--format=%H{SEPARADOR_CAMPO}%aI{SEPARADOR_CAMPO}%B{SEPARADOR_REGISTRO}"
        )
        resultado: dict[str, list[CommitRef]] = {}
        for arquivo in arquivos:
            diff = self._output(
                self.repo_path, "diff", "-U0", parent, commit, "--", arquivo
            )
            ranges = _ranges_de_hunks(diff)
            if not ranges:
                continue
            if any(inicio == 0 for inicio, _ in ranges):
                # Arquivo nao existe em `parent` (conflito modify/delete, ou
                # arquivo que so o `commit` cria): nao ha linha a rastrear e o
                # `-L` erraria com "there is no path". Quem tocou o arquivo no
                # range e o candidato — e num modify/delete e literalmente quem
                # o apagou.
                commits = _parse_log(
                    self._output(
                        self.repo_path,
                        "log",
                        formato,
                        f"{base}..{parent}",
                        "--",
                        arquivo,
                    )
                )
            else:
                # -s: sem ele o `log -L` imprime o patch das linhas rastreadas
                # dentro do campo %B, e extrair_chamado passaria a casar a
                # referencia da tarefa que estivesse no *codigo*, nao na mensagem.
                args = ["log", "-s", formato]
                args += [f"-L{a},{b}:{arquivo}" for a, b in ranges]
                args.append(f"{base}..{parent}")
                commits = _parse_log(self._output(self.repo_path, *args))
            if commits:
                resultado[arquivo] = commits
        return resultado

    def worktree_add(self, branch: str, base: str, /) -> None:
        dir_ = self._worktree_dir(branch)
        self._run_progresso(self.repo_path, "worktree", "add", "-b", branch, dir_, base)
        self._registrar_uso(branch)
        self._current_branch = branch

    def worktree_gc(self, manter: int, atual: str, nossas: list[str], /) -> list[str]:
        """Descarta worktrees de versao alem das `manter` de uso mais recente.

        A politica (quem morre) e do dominio; aqui ficam as duas coisas que so
        o disco sabe: quais worktrees existem, e quais podem sair sem levar
        trabalho embora.
        """
        existentes = self._worktrees_de_versao([*nossas, atual])
        candidatas = worktrees_a_remover(
            existentes, mru=self._ler_mru(), manter=manter, atual=atual
        )
        removidas = [b for b in candidatas if self._descartavel(b)]
        for branch in removidas:
            self._worktree_remove(branch)
        if removidas:
            # Mantem o arquivo do tamanho do que existe em disco.
            vivas = set(existentes) - set(removidas)
            self._gravar_mru([v for v in self._ler_mru() if v in vivas])
        return removidas

    def _worktrees_de_versao(self, nossas: list[str]) -> list[str]:
        """Branches de `nossas` com worktree dentro de `<repo>-worktrees/`,
        pelo registro do proprio git, na ordem de `nossas`.

        Identifica pelo **caminho relativo** a `<repo>-worktrees/`, nao pela
        linha `branch` nem pelo basename: `use_worktree` em versao ja lancada
        pode criar a worktree em detached HEAD, sem branch, e uma branch com
        `/` (`release/1.2.0`) vira diretorio aninhado. So aceita os nomes de
        `nossas`: worktree que o operador criou na mao nao e nossa para
        apagar. O proprio repo principal cai fora pelo filtro de caminho.
        """
        # realpath nos dois lados: com um symlink no caminho (o classico
        # /tmp -> /private/tmp do macOS) o git reporta o caminho resolvido e a
        # comparacao textual nao casa — o GC viraria no-op silencioso, que e
        # pior que falhar, porque ninguem descobre.
        raiz = os.path.realpath(self._dir_worktrees())
        aceitas = {b for b in nossas if b}
        em_disco: set[str] = set()
        for caminho in self._worktrees_registradas():
            if os.path.commonpath([caminho, raiz]) != raiz or caminho == raiz:
                continue
            nome = os.path.relpath(caminho, raiz).replace(os.sep, "/")
            if nome in aceitas:
                em_disco.add(nome)
        return [b for b in dict.fromkeys(nossas) if b in em_disco]

    def _descartavel(self, branch: str) -> bool:
        """Worktree que pode ser apagada sem perder trabalho.

        Com branch, commit nao entra na conta: `worktree remove` desanexa o
        checkout e a branch continua em refs/heads. O que morre com o diretorio
        e alteracao nao commitada e resolucao de conflito em andamento. Em
        detached HEAD nao ha branch, entao commit inalcancavel por qualquer
        ref tambem conta.
        """
        dir_ = self._worktree_dir(branch)
        if not os.path.isdir(dir_):
            # Diretorio apagado a mao, registro do git orfao. Todo comando de
            # git aqui morreria no `cwd` inexistente antes de rodar — e nao ha
            # nada a perder nem a remover. Deixa para o `git worktree prune`.
            logger.debug("worktree %s sem diretorio, pulando no gc", branch)
            return False
        if self._pendencia_pick(dir_)[1]:
            # checkpoint resumivel de um atualizar BLOCKED
            # (docs/decisoes/013-conflito-e-checkpoint.md)
            return False
        try:
            # -uno: cruft nao rastreado (deps instaladas, .env) e justamente o
            # que o --force existe para descartar - nao pode prender a worktree
            # viva.
            if self._output(dir_, "status", "--porcelain", "-uno") != "":
                return False
            if self._output(dir_, "rev-parse", "--abbrev-ref", "HEAD") == "HEAD":
                # Detached: sem branch para guardar commit local. Se o HEAD
                # tem commit que nenhuma ref alcanca, remover o diretorio o
                # perde. (`--all` incluiria o proprio HEAD, por isso a lista.)
                return (
                    self._output(
                        dir_,
                        "rev-list",
                        "-n1",
                        "HEAD",
                        "--not",
                        "--branches",
                        "--tags",
                        "--remotes",
                    )
                    == ""
                )
            return True
        except MotorError:
            # Diretorio existe mas o git nao consegue le-lo (metadado de
            # worktree corrompido). O `worktree_remove` antigo so tocava a
            # versao do run; o GC olha as outras, entao um registro quebrado
            # pararia todo comando do motor.
            logger.debug("worktree %s inacessivel, pulando no gc", branch)
            return False

    def _worktree_remove(self, branch: str) -> None:
        # --force: descarta o cruft nao rastreado que bloquearia a remocao. O
        # `_descartavel` ja garantiu que nao ha alteracao rastreada nem
        # cherry-pick pendente para levar embora junto.
        self._run(
            self.repo_path, "worktree", "remove", "--force", self._worktree_dir(branch)
        )

    def tag_exists(self, tag: str, /) -> bool:
        out = self._output(self.repo_path, "tag", "-l", tag)
        return out != ""

    def remote_branch_exists(self, remote: str, branch: str, /) -> bool:
        out = self._output(self.repo_path, "ls-remote", "--heads", remote, branch)
        return out != ""

    def remote_url(self, remote: str, /) -> str:
        return self._output(self.repo_path, "remote", "get-url", remote)

    def push_branch(self, remote: str, branch: str, /) -> None:
        self._run_progresso(
            self._worktree_dir(branch), "push", "--progress", "-u", remote, branch
        )

    def _tip(self, ref: str) -> str:
        """Hash da ref completa; vazio se ela não existe."""
        with _cronometrar("rev-parse", ref):
            proc = _rodar_git(
                ["git", "rev-parse", "--verify", "--quiet", ref], cwd=self.repo_path
            )
        if proc.returncode == 1:
            return ""
        if proc.returncode != 0:
            raise MotorError(
                f"git rev-parse --verify --quiet {ref}: exit status "
                f"{proc.returncode}: {_saida_git_publica(proc.stderr)}"
            )
        return proc.stdout.strip()

    def situacao_da_branch(self, branch: str, /) -> SituacaoDaBranch:
        ref = f"refs/heads/{branch}"
        # O padrao do ls-remote casa por sufixo: confere o nome inteiro.
        tips_remotos: dict[str, str] = {}
        for linha in self._output(
            self.repo_path, "ls-remote", "origin", ref
        ).splitlines():
            tip, _, nome = linha.partition("\t")
            tips_remotos[nome] = tip
        dir_ = self._worktree_dir(branch)
        nossa = os.path.realpath(dir_)
        return SituacaoDaBranch(
            tips=TipsDaBranch(local=self._tip(ref), remoto=tips_remotos.get(ref, "")),
            pick_aberto=self._pendencia_pick(dir_)[1],
            # -uno, como no `_descartavel`: cruft nao rastreado nao e trabalho.
            alteracoes_pendentes=os.path.isdir(dir_)
            and self._output(dir_, "status", "--porcelain", "-uno") != "",
            presa_em=next(
                (
                    caminho
                    for caminho, em_checkout in self._worktrees_registradas().items()
                    if em_checkout == ref and caminho != nossa
                ),
                "",
            ),
        )

    def _worktrees_registradas(self) -> dict[str, str]:
        """Caminho resolvido -> ref em checkout; vazio em detached HEAD."""
        registradas: dict[str, str] = {}
        caminho = ""
        for linha in self._output(
            self.repo_path, "worktree", "list", "--porcelain"
        ).splitlines():
            chave, _, valor = linha.partition(" ")
            if chave == "worktree":
                caminho = os.path.realpath(valor)
                registradas[caminho] = ""
            elif chave == "branch":
                registradas[caminho] = valor
        return registradas

    def commits_proprios(
        self, principal: str, branch: str, tip_remoto: str, /
    ) -> list[CommitRef]:
        tips = [
            tip
            for ref in (f"refs/heads/{branch}", f"refs/remotes/origin/{branch}")
            if (tip := self._tip(ref))
        ]
        if tip_remoto:
            if not self._tip(f"{tip_remoto}^{{commit}}"):
                raise NaoEncontrado(
                    f"o commit {tip_remoto[:8]} de {branch} esta no origin e nao "
                    f"neste clone - rode `git fetch origin {branch}` nele e tente de "
                    "novo"
                )
            tips.append(tip_remoto)
        if not tips:
            return []
        so_dela = _parse_log(
            self._output(
                self.repo_path,
                "log",
                "--no-merges",
                f"--format=%H{SEPARADOR_CAMPO}%aI{SEPARADOR_CAMPO}%B{SEPARADOR_REGISTRO}",
                *tips,
                "--not",
                f"--exclude={branch}",
                "--branches",
                f"--exclude=origin/{branch}",
                "--remotes",
                "--tags",
            )
        )
        if not so_dela:
            return []
        # Em separado do log acima: la a principal esta entre as refs excluidas,
        # e sem os commits dela o --cherry-pick nao teria com o que comparar.
        sem_patch_igual: set[str] = set()
        for tip in tips:
            sem_patch_igual.update(
                self._output(
                    self.repo_path,
                    "rev-list",
                    "--cherry-pick",
                    "--right-only",
                    f"{principal}...{tip}",
                ).splitlines()
            )
        # ponytail: le o historico inteiro da principal, como `ordem_topologica`.
        da_principal = set(
            self._output(self.repo_path, "rev-list", principal).splitlines()
        )
        return [
            c
            for c in so_dela
            if c.hash_origem in sem_patch_igual
            and da_principal.isdisjoint(origens_de_pick(c.msg))
        ]

    def apagar_branch_remota(self, remote: str, branch: str, tip: str, /) -> None:
        ref = f"refs/heads/{branch}"
        self._run_progresso(
            self.repo_path,
            "push",
            "--progress",
            f"--force-with-lease={ref}:{tip}",
            remote,
            f":{ref}",
        )

    def apagar_branch_local(self, branch: str, /) -> None:
        dir_ = self._worktree_dir(branch)
        if os.path.realpath(dir_) in self._worktrees_registradas():
            # Dois --force: o segundo passa por worktree travada (`worktree lock`).
            self._run(self.repo_path, "worktree", "remove", "--force", "--force", dir_)
        if self._tip(f"refs/heads/{branch}"):
            self._run(self.repo_path, "branch", "-D", branch)
        rastreamento = f"refs/remotes/origin/{branch}"
        if self._tip(rastreamento):
            # O `fetch` nao poda: a ref velha manteria a versao na listagem.
            self._run(self.repo_path, "update-ref", "-d", rastreamento)
        mru = self._ler_mru()
        if branch in mru:
            self._gravar_mru([v for v in mru if v != branch])

    def avancar_para_remota(self, branch: str, /) -> None:
        ref = f"refs/remotes/origin/{branch}"
        if self._tip(ref):
            self._run(self._worktree_dir(branch), "merge", "--ff-only", ref)

    def fetch(self, remote: str, /) -> None:
        self._run_progresso(self.repo_path, "fetch", "--progress", remote)

    def listar_branches(self) -> list[str]:
        # %(refname) + strip manual do prefixo, nao %(refname:short): quando
        # branch e tag tem o mesmo nome (versao liberada cuja branch ainda nao
        # foi apagada), o short-name fica ambiguo entre refs/heads/X e
        # refs/tags/X e o git devolve "heads/X" em vez de "X", e a versao
        # sumiria do template. Inclui refs/remotes/origin/ porque `git fetch
        # origin` cria refs/remotes/origin/X e NENHUM head local: uma versao
        # aberta e empurrada de outra maquina so aparece por ai — sem isso o
        # conjunto aberto seria uma visao local, e a politica de atribuicao
        # omitiria essa versao em silencio.
        # Preco aceito: refs/remotes/origin/X velho de branch apagada e nunca
        # liberada le como aberta ate alguem rodar `git fetch --prune`.
        out = self._output(
            self.repo_path,
            "for-each-ref",
            "--format=%(refname)",
            "refs/heads/",
            "refs/remotes/origin/",
        )
        if out == "":
            return []
        # set: a mesma branch aparece como head local E ref de rastreamento.
        nomes = set()
        for linha in out.split("\n"):
            nome = _PREFIXO_REF_REMOTA.sub("", linha).removeprefix("refs/heads/")
            # refs/remotes/origin/HEAD e um apontador simbolico, nao branch.
            if nome != "HEAD":
                nomes.add(nome)
        return sorted(nomes)

    def listar_tags(self) -> list[str]:
        out = self._output(
            self.repo_path, "for-each-ref", "--format=%(refname)", "refs/tags/"
        )
        if out == "":
            return []
        return sorted({linha.removeprefix("refs/tags/") for linha in out.split("\n")})

    def read_file(self, branch: str, path: str, /) -> bytes:
        proc = _rodar_git_bytes(["git", "show", f"{branch}:{path}"], cwd=self.repo_path)
        if proc.returncode != 0:
            raise MotorError(
                f"git show {branch}:{path}: exit status {proc.returncode}: "
                f"{_saida_git_publica(proc.stderr.decode(errors='replace'))}"
            )
        return proc.stdout

    def write_file(
        self, branch: str, path: str, content: bytes, mensagem_commit: str, /
    ) -> None:
        dir_ = self._worktree_dir(branch)
        # Arquivo ja versionado nunca conta como ignorado, mesmo casando com o
        # padrao: o check-ignore consulta o index.
        ignorado = _rodar_git_bytes(
            ["git", "check-ignore", "--quiet", "--", path], cwd=dir_
        )
        if ignorado.returncode == 0:
            return
        full_path = os.path.join(dir_, path)
        with open(full_path, "wb") as f:
            f.write(content)
        self._run(dir_, "add", path)

        diff = _rodar_git_bytes(
            ["git", "diff", "--cached", "--quiet", "--", path], cwd=dir_
        )
        if diff.returncode == 0:
            return  # conteudo igual ao ja commitado - nada a fazer

        self._run(dir_, "commit", "-m", mensagem_commit)


def new_git_subprocess(
    repo_path: str, *, progresso: RelatorProgresso = silencioso
) -> GitSubprocess:
    """Espelha git.NewGitSubprocess: valida versão e liga rerere aqui."""
    _checar_versao_git()
    g = GitSubprocess(repo_path=repo_path, progresso=progresso)
    for chave in ("rerere.enabled", "rerere.autoUpdate"):
        # Só escreve se preciso: escrever pega o .git/config.lock, e requisições
        # paralelas do daemon montando o adaptador colidiam nele (#163).
        lido = _rodar_git(
            ["git", "config", "--type=bool", "--get", chave], cwd=repo_path
        )
        if lido.stdout.strip() != "true":
            g._run(repo_path, "config", chave, "true")
    return g
