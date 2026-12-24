"""Double em memória de GitRepo, para testes de services/engine.

Não simula merge de verdade: conflitos e previsão de merge são configurados
explicitamente via os atributos públicos abaixo.
"""

from __future__ import annotations

import datetime
import re
from dataclasses import dataclass, field, replace

from motor.domain.commits import origens_de_pick
from motor.domain.conflito import Estagios
from motor.domain.types import CommitRef, SituacaoDaBranch, TipsDaBranch
from motor.domain.worktrees import worktrees_a_remover
from motor.errors import MotorError, NaoEncontrado, RecusaDeInvariante
from motor.ports import CherryPickOutcome, MergePrediction

# refs/remotes/<remoto>/<nome> — igual ao adapter real, o remoto e arbitrario.
_PREFIXO_REF_REMOTA = re.compile(r"^refs/remotes/origin/")
PREFIXO_ORIGIN = "origin/"


FAKE_WORKTREES = "/fake-worktrees"
ARQUIVO_CONFLITO_PADRAO = "arquivo-conflito.txt"
_ESTAGIOS_PADRAO = Estagios(None, None, None, None, binario=False)


@dataclass
class FakeCommit:
    hash: str
    parent: str
    msg: str
    date: datetime.datetime
    origem_hash: str = ""  # preenchido quando este commit foi criado via cherry_pick_x


@dataclass
class FakeGit:
    commits: dict[str, FakeCommit] = field(default_factory=dict)
    branches: dict[str, str] = field(default_factory=dict)
    # refs/remotes/<remoto>/<nome> -> hash: o que o `git fetch` cria para uma
    # branch que existe no remoto e nao tem head local. Separado de `branches`
    # de proposito — no git de verdade o nome puro NAO resolve para uma ref de
    # rastreamento (rev-parse olha refs/heads e refs/tags, nunca
    # refs/remotes/<remoto>/X), e um fake que resolvesse esconderia o bug.
    remote_refs: dict[str, str] = field(default_factory=dict)
    tags: dict[str, bool] = field(default_factory=dict)
    # tag -> hash do commit apontado. Sem entrada, a tag resolve como hoje
    # (branch homonima ou o proprio nome como hash).
    tag_commits: dict[str, str] = field(default_factory=dict)
    remotes: dict[str, bool] = field(default_factory=dict)
    # refs/heads/<nome> -> hash no proprio remoto: o que o `ls-remote` responde.
    # `remote_refs` e a copia local dele, que pode estar velha.
    origin_tips: dict[str, str] = field(default_factory=dict)
    # fixture: branch com alteracao nao commitada na worktree.
    alteracoes_pendentes: set[str] = field(default_factory=set)
    # fixture: branch -> checkout dela fora das worktrees do motor.
    presas: dict[str, str] = field(default_factory=dict)
    remote_urls: dict[str, str] = field(default_factory=dict)
    files: dict[str, dict[str, bytes]] = field(default_factory=dict)

    conflict_on: dict[str, bool] = field(default_factory=dict)
    # fixture: hash do commit -> arquivos do conflito; sem entrada, o conflito
    # é só ARQUIVO_CONFLITO_PADRAO.
    estagios_on: dict[str, dict[str, Estagios]] = field(default_factory=dict)
    # fixture: commit cujo pick nao deixa alteracao. Combinado com conflict_on
    # no mesmo hash, reproduz o caso real de "resolvi o conflito e nao sobrou
    # diff": o pick da CONFLITO e o --continue devolve VAZIO.
    vazio_on: dict[str, bool] = field(default_factory=dict)
    file_changes: dict[str, frozenset[str]] = field(
        default_factory=dict
    )  # fixture: arquivos alterados por commit (nivel 4)
    # fixture: patch-id por commit; ausente = "patchid-<hash>". Existe porque
    # dois commits distintos com o MESMO patch (branch rebasada e depois
    # mergeada de volta) e caso real, e o default por hash nao o representa.
    patch_id_por_commit: dict[str, str] = field(default_factory=dict)
    merge_predictions: dict[str, MergePrediction] = field(default_factory=dict)
    # fixture: commit conflitante -> arquivo -> commits culpados por linha.
    culpados_por_linha_por_commit: dict[str, dict[str, list[CommitRef]]] = field(
        default_factory=dict
    )
    commits_in_range_err: Exception | None = (
        # fixture: forca commits_in_range a falhar (fallback "ausente" de
        # docs/decisoes/003-definicao-de-presente.md)
        None
    )
    pulled: list[str] = field(
        default_factory=list
    )  # espiao de teste: branches avancadas por avancar_para_remota
    fetched: list[str] = field(
        default_factory=list
    )  # espiao de teste: remotos que sofreram fetch
    removed_worktrees: list[str] = field(
        default_factory=list
    )  # espiao de teste: branches com worktree removida
    # Worktrees "em disco" por uso recente, mais recente primeiro — o que o
    # adapter real guarda no arquivo .motor-mru. Serve de `existentes` e de
    # `mru` ao mesmo tempo: no fake nao ha worktree que o motor nao criou.
    worktrees_mru: list[str] = field(default_factory=list)

    _current_branch: str = ""
    _pending_pick: str = ""
    _conflicted: list[str] = field(default_factory=list)
    _arquivos_pick: dict[str, Estagios] = field(default_factory=dict)

    def add_commit(
        self, hash: str, parent: str, msg: str, date: datetime.datetime
    ) -> None:
        """Registra um commit direto no grafo (fixture de teste).

        Data naive vira UTC: o adapter real le %cI, que sempre tem fuso, e um
        fake que aceitasse naive deixaria passar a comparacao mista que estoura
        em producao.
        """
        if date.tzinfo is None:
            date = date.replace(tzinfo=datetime.UTC)
        self.commits[hash] = FakeCommit(hash=hash, parent=parent, msg=msg, date=date)

    def set_branch(self, branch: str, hash: str) -> None:
        """Posiciona o tip de uma branch e a torna a branch ativa (fixture de teste)."""
        self.branches[branch] = hash
        self._current_branch = branch

    def merge_base(self, a: str, b: str, /) -> str:
        ancestors_of_a: dict[str, bool] = {}
        h = self._resolve_ref_local(a)
        while h != "":
            ancestors_of_a[h] = True
            c = self.commits.get(h)
            if c is None:
                break
            h = c.parent

        h = self._resolve_ref_local(b)
        while h != "":
            if ancestors_of_a.get(h):
                return h
            c = self.commits.get(h)
            if c is None:
                break
            h = c.parent
        raise NaoEncontrado(f"merge-base nao encontrado entre {a} e {b}")

    def _resolve_ref_local(self, ref: str) -> str:
        return self.branches.get(ref, ref)

    def is_ancestor(self, commit: str, branch: str, /) -> bool:
        h = self.resolve_ref(branch)
        while h != "":
            if h == commit:
                return True
            c = self.commits.get(h)
            if c is None:
                break
            h = c.parent
        return False

    def search_commits(self, padroes: list[str], refs: str, /) -> list[CommitRef]:
        h = self._resolve_ref_local(refs)
        resultado: list[CommitRef] = []
        while h != "":
            c = self.commits.get(h)
            if c is None:
                break
            for p in padroes:
                # casefold em par com o `-i` do adapter real.
                if p != "" and p.casefold() in c.msg.casefold():
                    resultado.append(
                        CommitRef(
                            hash_origem=c.hash,
                            parent=c.parent,
                            msg=c.msg,
                            commit_date=c.date,
                        )
                    )
                    break
            h = c.parent
        return resultado

    def commits_in_range(self, from_: str, to: str, /) -> list[CommitRef]:
        if self.commits_in_range_err is not None:
            raise self.commits_in_range_err
        stop_at = self._resolve_ref_local(from_)
        h = self._resolve_ref_local(to)
        resultado: list[CommitRef] = []
        while h != "" and h != stop_at:
            c = self.commits.get(h)
            if c is None:
                break
            resultado.append(
                CommitRef(
                    hash_origem=c.hash, parent=c.parent, msg=c.msg, commit_date=c.date
                )
            )
            h = c.parent
        return resultado

    def commit_meta(self, hash: str, /) -> CommitRef:
        c = self.commits.get(hash)
        if c is None:
            raise NaoEncontrado(f"commit {hash} nao encontrado")
        return CommitRef(
            hash_origem=c.hash, parent=c.parent, msg=c.msg, commit_date=c.date
        )

    def commits_meta(self, hashes: list[str], /) -> dict[str, CommitRef]:
        # Hash ausente falta no retorno, nao levanta: e o git com
        # --ignore-missing, nao um commit_meta em laco.
        return {
            c.hash: CommitRef(
                hash_origem=c.hash, parent=c.parent, msg=c.msg, commit_date=c.date
            )
            for h in hashes
            if (c := self.commits.get(h)) is not None
        }

    def ordem_topologica(self, hashes: list[str], /) -> list[str]:
        # Grafo de pai unico: a profundidade ja e uma ordem topologica. Empate
        # (linhas sem parentesco) fica na ordem pedida.
        def profundidade(h: str) -> int:
            n = 0
            while (c := self.commits.get(h)) is not None and c.parent:
                h, n = c.parent, n + 1
            return n

        return sorted((h for h in hashes if h in self.commits), key=profundidade)

    def patch_id(self, hash: str, /) -> str:
        if hash not in self.commits:
            raise NaoEncontrado(f"commit {hash} nao encontrado")
        return self._patch_id_conhecido(hash)

    def _patch_id_conhecido(self, hash: str) -> str:
        return self.patch_id_por_commit.get(hash, "patchid-" + hash)

    def changed_files(self, hash: str, /) -> frozenset[str]:
        if hash not in self.commits:
            raise NaoEncontrado(f"commit {hash} nao encontrado")
        return self.file_changes.get(hash, frozenset())

    def patch_ids(self, hashes: list[str], /) -> dict[str, str]:
        # sem passar por `patch_id` (nem `changed_files` no outro): espiao de
        # teste conta unitario e lote em separado
        return {h: self._patch_id_conhecido(h) for h in hashes if h in self.commits}

    def changed_files_lote(self, hashes: list[str], /) -> dict[str, frozenset[str]]:
        return {
            h: self.file_changes.get(h, frozenset())
            for h in hashes
            if h in self.commits
        }

    def resolve_ref(self, ref: str, /) -> str:
        if (m := _PREFIXO_REF_REMOTA.match(ref)) is not None:
            # O nome puro nao resolve a ref de rastreamento, como no git de verdade.
            remota = self.remote_refs.get(ref[m.end() :])
            if remota is None:
                raise NaoEncontrado(f"ref {ref} nao encontrada")
            return remota
        if ref.startswith("refs/tags/") and ref[10:] in self.tag_commits:
            return self.tag_commits[ref[10:]]
        nome = ref.removeprefix("refs/tags/").removeprefix("refs/heads/")
        if nome in self.branches:
            return self.branches[nome]
        if nome in self.commits:
            return nome
        # `origin/X` resolve pela ref de rastreamento, como no git; uma branch
        # local com esse nome literal vem antes, também como no git.
        if (
            ref.startswith(PREFIXO_ORIGIN)
            and (remota := self.remote_refs.get(ref.removeprefix(PREFIXO_ORIGIN)))
            is not None
        ):
            return remota
        raise NaoEncontrado(f"ref {ref} nao encontrada")

    def use_worktree(self, branch: str, /) -> None:
        if branch not in self.branches:
            raise NaoEncontrado(f"branch {branch} nao existe")
        self._registrar_uso(branch)
        self._current_branch = branch

    def worktree_atual(self, /) -> str:
        return f"{FAKE_WORKTREES}/{self._current_branch}"

    def _registrar_uso(self, branch: str) -> None:
        """Move a branch para o topo do mru (espelha o `_registrar_uso` real)."""
        if branch in self.worktrees_mru:
            self.worktrees_mru.remove(branch)
        self.worktrees_mru.insert(0, branch)

    def cherry_pick_x(self, hash: str, /) -> CherryPickOutcome:
        origem = self.commits.get(hash)
        if origem is None:
            raise NaoEncontrado(f"commit {hash} nao encontrado")
        if self._pending_pick:
            # O git recusa e o pick aberto fica intacto; o adapter pode devolver
            # VAZIO pelo índice, que o fake não modela.
            return CherryPickOutcome.CONFLITO
        if self.conflict_on.get(hash):
            self._pending_pick = hash
            self._arquivos_pick = dict(self._estagios_originais())
            self._conflicted = list(self._arquivos_pick)
            return CherryPickOutcome.CONFLITO
        if self.vazio_on.get(hash):
            # Espelha o git: o pick vazio fica pendente esperando decisao
            # (commit vazio ou abort), nao se resolve sozinho.
            self._pending_pick = hash
            self._conflicted = []
            return CherryPickOutcome.VAZIO
        self._aplicar_pick(origem)
        return CherryPickOutcome.APLICADO

    def _aplicar_pick(self, origem: FakeCommit) -> None:
        novo_hash = "pick-" + origem.hash
        tip = self.branches[self._current_branch]
        self.commits[novo_hash] = FakeCommit(
            hash=novo_hash,
            parent=tip,
            msg=origem.msg + f"\n\n(cherry picked from commit {origem.hash})",
            date=origem.date,
            origem_hash=origem.hash,
        )
        self.branches[self._current_branch] = novo_hash

    def conflicted_paths(self) -> list[str]:
        return self._conflicted

    def _estagios_originais(self) -> dict[str, Estagios]:
        return self.estagios_on.get(
            self._pending_pick, {ARQUIVO_CONFLITO_PADRAO: _ESTAGIOS_PADRAO}
        )

    def _arquivo_do_pick(self, caminho: str) -> Estagios:
        e = self._arquivos_pick.get(caminho)
        if e is None:
            raise NaoEncontrado(f"{caminho} nao esta no conflito do pick")
        return e

    def arquivos_do_pick(self) -> dict[str, bool]:
        return {c: c not in self._conflicted for c in self._arquivos_pick}

    def estagios(self, caminho: str, /) -> Estagios:
        return self._arquivo_do_pick(caminho)

    def disco_bytes(self, caminho: str, /) -> bytes | None:
        disco = self._arquivo_do_pick(caminho).disco
        return None if disco is None else disco.encode()

    def resolver(self, caminho: str, conteudo: str | None, /) -> None:
        e = self._arquivo_do_pick(caminho)
        self._arquivos_pick[caminho] = replace(e, disco=conteudo)
        if caminho in self._conflicted:
            self._conflicted.remove(caminho)

    def reabrir(self, caminho: str, /) -> None:
        self._arquivo_do_pick(caminho)
        self._arquivos_pick[caminho] = self._estagios_originais()[caminho]
        if caminho not in self._conflicted:
            self._conflicted.append(caminho)

    def pending_cherry_pick(self) -> tuple[str, bool]:
        if self._pending_pick == "":
            return "", False
        return self._pending_pick, True

    def continue_cherry_pick(self) -> CherryPickOutcome:
        if self._pending_pick == "":
            raise MotorError("nenhum cherry-pick pendente")
        if self.vazio_on.get(self._pending_pick):
            # Igual ao git: --continue nao fecha pick vazio e nao muda nada.
            self._conflicted = []
            return CherryPickOutcome.VAZIO
        origem = self.commits[self._pending_pick]
        self._aplicar_pick(origem)
        self._pending_pick = ""
        self._conflicted = []
        self._arquivos_pick = {}
        return CherryPickOutcome.APLICADO

    def commit_pick_vazio(self) -> None:
        if self._pending_pick == "":
            raise MotorError("nenhum cherry-pick pendente")
        origem = self.commits[self._pending_pick]
        # Commit sem diff, mas com o trailer -x: e por ele que o nivel 2 do
        # oraculo passa a reconhecer o commit. O fake nao modela conteudo, so
        # o trailer, que e o que o oraculo le.
        self._aplicar_pick(origem)
        self._pending_pick = ""
        self._conflicted = []
        self._arquivos_pick = {}

    def abort_cherry_pick(self) -> None:
        self._pending_pick = ""
        self._conflicted = []
        self._arquivos_pick = {}

    def predict_merge(
        self, parent: str, branch_tip: str, commit: str, /
    ) -> MergePrediction:
        pred = self.merge_predictions.get(
            commit, MergePrediction(conflita=False, arquivos_conflito=[])
        )
        if not pred.conflita and not pred.arvore_resultante:
            return replace(pred, arvore_resultante=f"arvore-{commit}")
        return pred

    def culpados_por_linha(
        self, base: str, parent: str, commit: str, arquivos: list[str], /
    ) -> dict[str, list[CommitRef]]:
        por_arquivo = self.culpados_por_linha_por_commit.get(commit, {})
        # Filtra pelos arquivos pedidos como o real faz: sem isso um engine que
        # esquecesse de passar arquivos_conflito ainda veria culpados aqui.
        pedidos = set(arquivos)
        return {a: c for a, c in por_arquivo.items() if a in pedidos}

    def worktree_add(self, branch: str, base: str, /) -> None:
        if branch in self.branches:
            raise RecusaDeInvariante(f"branch {branch} ja existe")
        self.branches[branch] = self._resolve_ref_local(base)
        self._registrar_uso(branch)
        self._current_branch = branch

    def worktree_gc(self, manter: int, atual: str, nossas: list[str], /) -> list[str]:
        # So desanexa as worktrees (como o git de verdade) - as branches em si
        # continuam existindo, pra use_worktree poder recria-las sob demanda.
        # Sem as guardas do adapter real (cherry-pick pendente e alteracao
        # nao commitada): o fake nao tem disco onde isso exista.
        aceitas = {*nossas, atual}
        removidas = worktrees_a_remover(
            [b for b in self.worktrees_mru if b in aceitas],
            mru=self.worktrees_mru,
            manter=manter,
            atual=atual,
        )
        for branch in removidas:
            self.worktrees_mru.remove(branch)
        self.removed_worktrees.extend(removidas)
        return removidas

    def tag_exists(self, tag: str, /) -> bool:
        return self.tags.get(tag, False)

    def remote_branch_exists(self, remote: str, branch: str, /) -> bool:
        return self.remotes.get(branch, False)

    def remote_url(self, remote: str, /) -> str:
        url = self.remote_urls.get(remote)
        if url is None:
            raise NaoEncontrado(f"remoto {remote} nao configurado")
        return url

    def push_branch(self, remote: str, branch: str, /) -> None:
        if branch not in self.branches:
            raise NaoEncontrado(f"branch {branch} nao existe")
        self.remotes[branch] = True
        self.origin_tips[branch] = self.branches[branch]

    def situacao_da_branch(self, branch: str, /) -> SituacaoDaBranch:
        return SituacaoDaBranch(
            tips=TipsDaBranch(
                local=self.branches.get(branch, ""),
                remoto=self.origin_tips.get(branch, ""),
            ),
            pick_aberto=self._pick_aberto_em(branch),
            alteracoes_pendentes=branch in self.alteracoes_pendentes,
            presa_em=self.presas.get(branch, ""),
        )

    def _pick_aberto_em(self, branch: str) -> bool:
        return self._pending_pick != "" and self._current_branch == branch

    def _ancestrais(self, tips: list[str]) -> dict[str, None]:
        """Os tips e seus ancestrais, sem repeticao, na ordem em que aparecem."""
        vistos: dict[str, None] = {}
        for tip in tips:
            h = tip
            while h in self.commits and h not in vistos:
                vistos[h] = None
                h = self.commits[h].parent
        return vistos

    def commits_proprios(
        self, principal: str, branch: str, tip_remoto: str, /
    ) -> list[CommitRef]:
        refs = [self.branches, self.remote_refs]
        tips = [r[branch] for r in refs if branch in r]
        if tip_remoto:
            if tip_remoto not in self.commits:
                raise NaoEncontrado(f"commit {tip_remoto} nao esta no clone")
            tips.append(tip_remoto)
        outros = [h for r in refs for nome, h in r.items() if nome != branch]
        alheios = self._ancestrais([*outros, *self.tag_commits.values()])
        da_principal = self._ancestrais([self.resolve_ref(principal)])
        patches = {self._patch_id_conhecido(h) for h in da_principal}
        return [
            self.commit_meta(h)
            for h in self._ancestrais(tips)
            if h not in alheios
            and self._patch_id_conhecido(h) not in patches
            and da_principal.keys().isdisjoint(origens_de_pick(self.commits[h].msg))
        ]

    def apagar_branch_remota(self, remote: str, branch: str, tip: str, /) -> None:
        if self.origin_tips.get(branch) != tip:
            raise MotorError(f"{branch} nao esta em {tip} no remoto {remote}")
        del self.origin_tips[branch]
        self.remotes.pop(branch, None)
        self.remote_refs.pop(branch, None)

    def apagar_branch_local(self, branch: str, /) -> None:
        if self._pick_aberto_em(branch):
            self.abort_cherry_pick()
        self.branches.pop(branch, None)
        self.remote_refs.pop(branch, None)
        self.files.pop(branch, None)
        self.alteracoes_pendentes.discard(branch)
        if branch in self.worktrees_mru:
            self.worktrees_mru.remove(branch)
            self.removed_worktrees.append(branch)

    def avancar_para_remota(self, branch: str, /) -> None:
        if branch in self.remote_refs:
            if self._pending_pick:
                # Espelha o git: `merge --ff-only` recusa com CHERRY_PICK_HEAD.
                raise MotorError(f"merge --ff-only em {branch} com pick aberto")
            self.pulled.append(branch)

    def fetch(self, remote: str, /) -> None:
        self.fetched.append(remote)

    def listar_branches(self) -> list[str]:
        # Espelha o adapter real: heads UNIAO refs de rastreamento, sem filtro
        # e sem tags.
        return sorted({*self.branches, *self.remote_refs})

    def listar_tags(self) -> list[str]:
        return sorted(t for t, existe in self.tags.items() if existe)

    def read_file(self, branch: str, path: str, /) -> bytes:
        arquivos = self.files.get(branch)
        if arquivos is None:
            raise NaoEncontrado(f"branch {branch} nao tem arquivos")
        conteudo = arquivos.get(path)
        if conteudo is None:
            raise NaoEncontrado(f"arquivo {path} nao encontrado em {branch}")
        return conteudo

    def write_file(
        self, branch: str, path: str, content: bytes, mensagem_commit: str, /
    ) -> None:
        if branch not in self.files:
            self.files[branch] = {}
        self.files[branch][path] = content
