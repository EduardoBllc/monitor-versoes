"""Double em memoria de EstadoRepo. Mantem a suite rodando sem banco."""

from __future__ import annotations

import datetime
from dataclasses import dataclass, field, replace

from motor.domain.types import (
    Atribuicao,
    CommitRef,
    Exclusion,
    JulgamentoOrfao,
    PrIndex,
    RepoInfo,
    Verificacao,
    VersaoInfo,
)
from motor.errors import NaoEncontrado, RecusaDeInvariante


@dataclass
class FakeEstado:
    repos: dict[str, RepoInfo] = field(default_factory=dict)
    _versoes: dict[tuple[str, str], VersaoInfo] = field(default_factory=dict)
    _atribuicoes: dict[tuple[str, str], list[Atribuicao]] = field(default_factory=dict)
    _exclusoes: dict[str, list[Exclusion]] = field(default_factory=dict)
    _sem_entrega: dict[str, dict[str, str]] = field(default_factory=dict)
    # (repo, versao, hash) -> julgamento: a chave e a do upsert do adapter.
    _julgamentos: dict[tuple[str, str, str], JulgamentoOrfao] = field(
        default_factory=dict
    )
    # (repo, pr_id) -> hash -> commit. Dict por hash, nao lista: o adapter
    # real usa merge, entao regravar o mesmo hash sobrescreve em vez de somar.
    _pr_commits: dict[tuple[str, int], dict[str, CommitRef]] = field(
        default_factory=dict
    )
    # repo -> pr_id -> PrIndex. Dict por pr_id porque o adapter real usa
    # merge: reentregar a mesma PR sobrescreve em vez de somar.
    _prs: dict[str, dict[int, PrIndex]] = field(default_factory=dict)
    # repo -> (host, ate): a marca so vale para o host que a gravou.
    _marca: dict[str, tuple[str, datetime.datetime]] = field(default_factory=dict)
    _verificacoes: dict[tuple[str, str], Verificacao] = field(default_factory=dict)

    def garantir_repo(self, nome: str, /) -> None:
        self.repos.setdefault(nome, RepoInfo(nome=nome))

    def listar_repos(self) -> list[RepoInfo]:
        return [self.repos[nome] for nome in sorted(self.repos)]

    def registrar_versao(self, repo: str, info: VersaoInfo, /) -> None:
        # Idempotente e nao-destrutivo: base e liberada_em so entram na
        # primeira gravacao. A base e o ponto onde a branch foi cortada, nao
        # algo a recomputar.
        self._exigir_repo(repo)
        if (repo, info.numero) in self._versoes:
            return
        self._versoes[(repo, info.numero)] = info

    def regravar_base(
        self, repo: str, versao: str, base_ref: str, base_commit: str, /
    ) -> None:
        self._exigir_repo(repo)
        atual = self._versoes.get((repo, versao))
        if atual is None:
            raise NaoEncontrado(f"versão {versao} não registrada em {repo}")
        self._versoes[(repo, versao)] = replace(
            atual, base_ref=base_ref, base_commit=base_commit
        )

    def marcar_liberadas(
        self, repo: str, liberadas: dict[str, datetime.datetime], /
    ) -> None:
        self._exigir_repo(repo)
        for numero, recebida in liberadas.items():
            atual = self._versoes.get((repo, numero))
            if atual is None or atual.liberada_em is not None:
                continue
            # Data naive vira UTC, como em `FakeGit.add_commit`: a coluna e
            # `DataComFuso` e o adapter devolve com fuso mesmo recebendo naive.
            # Guardar o que veio deixaria a suite verde numa comparacao mista
            # que estoura so em producao — a distribuicao
            # (docs/decisoes/005-alvo-distribuicao-entre-versoes.md) compara esta
            # data com a data de um commit, que sempre tem fuso.
            quando = recebida
            if quando.tzinfo is None:
                quando = quando.replace(tzinfo=datetime.UTC)
            self._versoes[(repo, numero)] = VersaoInfo(
                numero=atual.numero,
                tipo=atual.tipo,
                base_ref=atual.base_ref,
                base_commit=atual.base_commit,
                liberada_em=quando,
                atualizada_em=atual.atualizada_em,
            )

    def marcar_atualizada(
        self, repo: str, versao: str, quando: datetime.datetime, /
    ) -> None:
        self._exigir_repo(repo)
        atual = self._versoes.get((repo, versao))
        if atual is None:
            raise NaoEncontrado(f"versão {versao} não registrada em {repo}")
        self._versoes[(repo, versao)] = replace(atual, atualizada_em=quando)

    def versoes(self, repo: str, /) -> list[VersaoInfo]:
        self._exigir_repo(repo)
        return sorted(
            (v for (r, _), v in self._versoes.items() if r == repo),
            key=lambda v: v.numero,
        )

    def versao(self, repo: str, numero: str, /) -> VersaoInfo | None:
        self._exigir_repo(repo)
        return self._versoes.get((repo, numero))

    def atribuicoes(self, repo: str, versao: str, /) -> list[Atribuicao]:
        self._exigir_repo(repo)
        # Ordenado por chamado e por hash dentro de cada chamado: o adapter real
        # usa ORDER BY nas duas dimensoes. O dict aqui devolveria ordem de
        # insercao por acidente se nao normalizasse.
        #
        # Reconstroi cada Atribuicao em vez de devolver a armazenada: `commits`
        # e list mutavel dentro de uma dataclass frozen, entao devolver a
        # instancia guardada compartilharia a lista por referencia e o chamador
        # poderia corromper o estado do fake. O adapter materializa linha nova
        # a cada query e nunca tem esse problema.
        return [
            Atribuicao(
                chamado=a.chamado,
                marcada=a.marcada,
                estado=a.estado,
                commits=sorted(a.commits),
            )
            for a in sorted(
                self._atribuicoes.get((repo, versao), []), key=lambda a: a.chamado
            )
        ]

    def substituir_atribuicoes(
        self, repo: str, versao: str, novas: list[Atribuicao], /
    ) -> None:
        # Espelha a trigger do SQLite: o fake nao pode aceitar o que o banco
        # recusa, senao os testes de engine validam um comportamento que nao
        # existe em producao.
        atual = self.versao(repo, versao)
        if atual is None:
            raise NaoEncontrado(f"versao {versao} nao registrada no estado")
        if atual.liberada_em is not None:
            raise RecusaDeInvariante(f"versao {versao} liberada e imutavel")
        self._atribuicoes[(repo, versao)] = list(novas)

    def apagar_versao(self, repo: str, versao: str, /) -> None:
        atual = self.versao(repo, versao)
        if atual is not None and atual.liberada_em is not None:
            raise RecusaDeInvariante(f"versao {versao} liberada e imutavel")
        chave = (repo, versao)
        self._versoes.pop(chave, None)
        self._atribuicoes.pop(chave, None)
        self._verificacoes.pop(chave, None)
        self._julgamentos = {
            k: j for k, j in self._julgamentos.items() if k[:2] != chave
        }
        self._exclusoes[repo] = [
            e for e in self._exclusoes.get(repo, []) if e.versao_numero != versao
        ]

    def exclusoes(self, repo: str, /) -> list[Exclusion]:
        self._exigir_repo(repo)
        return list(self._exclusoes.get(repo, []))

    def sem_entrega(self, repo: str, /) -> dict[str, str]:
        self._exigir_repo(repo)
        return dict(sorted(self._sem_entrega.get(repo, {}).items()))

    def marcar_sem_entrega(self, repo: str, chamado: str, motivo: str, /) -> None:
        self._exigir_repo(repo)
        self._sem_entrega.setdefault(repo, {})[chamado] = motivo

    def desmarcar_sem_entrega(self, repo: str, chamado: str, /) -> None:
        self._exigir_repo(repo)
        if self._sem_entrega.get(repo, {}).pop(chamado, None) is None:
            raise NaoEncontrado(f"chamado {chamado} nao esta marcado sem entrega")

    def julgamentos_orfao(self, repo: str, /) -> list[JulgamentoOrfao]:
        self._exigir_repo(repo)
        return [
            self._julgamentos[chave]
            for chave in sorted(k for k in self._julgamentos if k[0] == repo)
        ]

    def julgar_orfao(self, repo: str, j: JulgamentoOrfao, /) -> None:
        # Sem checar liberada_em, como o adapter: o julgamento nao e atribuicao.
        if self.versao(repo, j.versao_numero) is None:
            raise NaoEncontrado(f"versao {j.versao_numero} nao registrada no estado")
        self._julgamentos[(repo, j.versao_numero, j.hash_origem)] = j

    def commits_de_pr(
        self, repo: str, pr_ids: list[int], /
    ) -> dict[int, list[CommitRef]]:
        self._exigir_repo(repo)
        achados: dict[int, list[CommitRef]] = {}
        for pr_id in pr_ids:
            guardados = self._pr_commits.get((repo, pr_id))
            # ausencia != vazio: PR nunca consultada nao entra no dict, senao a
            # fonte a trataria como "PR sem commit" e nunca mais iria na API.
            if guardados is None:
                continue
            achados[pr_id] = sorted(
                guardados.values(), key=lambda c: (c.commit_date, c.hash_origem)
            )
        return achados

    def gravar_commits_de_pr(
        self, repo: str, commits: dict[int, list[CommitRef]], /
    ) -> None:
        self._exigir_repo(repo)
        for pr_id, refs in commits.items():
            alvo = self._pr_commits.setdefault((repo, pr_id), {})
            for c in refs:
                alvo[c.hash_origem] = c

    def prs_indexadas(self, repo: str, /) -> list[PrIndex]:
        self._exigir_repo(repo)
        guardadas = self._prs.get(repo, {})
        return [guardadas[pr_id] for pr_id in sorted(guardadas)]

    def marca_varredura(self, repo: str, host: str, /) -> datetime.datetime | None:
        self._exigir_repo(repo)
        gravada = self._marca.get(repo)
        if gravada is None or gravada[0] != host:
            return None
        return gravada[1]

    def gravar_varredura(
        self, repo: str, host: str, prs: list[PrIndex], ate: datetime.datetime, /
    ) -> None:
        self._exigir_repo(repo)
        gravada = self._marca.get(repo)
        if gravada is not None and gravada[0] != host:
            self._prs.pop(repo, None)
            for chave in [k for k in self._pr_commits if k[0] == repo]:
                del self._pr_commits[chave]
        alvo = self._prs.setdefault(repo, {})
        for pr in prs:
            alvo[pr.pr_id] = pr
        self._marca[repo] = (host, ate)

    def gravar_verificacao(self, repo: str, versao: str, v: Verificacao, /) -> None:
        if self.versao(repo, versao) is None:
            raise NaoEncontrado(f"versao {versao} nao registrada no estado")
        self._verificacoes[(repo, versao)] = v

    def verificacao(self, repo: str, versao: str, /) -> Verificacao | None:
        self._exigir_repo(repo)
        return self._verificacoes.get((repo, versao))

    # -- internos --------------------------------------------------------

    def _exigir_repo(self, repo: str) -> None:
        """Recusa repo desconhecido, como o Estado._repo_id faz.

        Sem isto o fake era mais permissivo que o banco: devolvia None/[]/{} ou
        gravava versao pendurada num repo inexistente, onde o adapter real
        levanta. Fake mais leniente que o real e o modo de falha que este
        projeto pagou tres vezes — a suite fica verde num caminho que quebra em
        producao.
        """
        if repo not in self.repos:
            raise NaoEncontrado(f"repo '{repo}' nao encontrado no estado")
