"""Estado: traduz modelo ORM <-> dataclass do dominio na fronteira."""

from __future__ import annotations

import dataclasses
import datetime
import json
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, NoReturn, TypeVar

from sqlalchemy import Select, delete, inspect, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from motor.adapters.estado import models
from motor.domain.types import (
    Atribuicao,
    CommitRef,
    Exclusion,
    JulgamentoOrfao,
    PrIndex,
    RepoInfo,
    Verificacao,
    VersaoInfo,
    VersionStatus,
)
from motor.errors import (
    BackendIndisponivel,
    MotorError,
    NaoEncontrado,
    RecusaDeInvariante,
)

# Marcador na mensagem da trigger trava_versao_liberada; ver a migracao que a define.
ERRCODE_VERSAO_CONGELADA = "MV001"

# A linha que o select devolve. Amarra o retorno de _scalar/_scalars ao modelo
# pedido no statement, em vez de espalhar Any por todo metodo que os chama.
_Linha = TypeVar("_Linha")


_CAMPOS_DE_DATA = ("commit_date", "liberada_em")
_LISTAS_DE_COMMIT = ("faltantes", "ancestrais", "conflitantes", "suspeitos_conteudo")


def _status_para_json(s: VersionStatus) -> str:
    return json.dumps(dataclasses.asdict(s), default=datetime.datetime.isoformat)


def _commit_de_json(d: dict[str, Any]) -> CommitRef:
    campos: dict[str, Any] = {
        k: datetime.datetime.fromisoformat(v) if k in _CAMPOS_DE_DATA else v
        for k, v in d.items()
    }
    return CommitRef(**campos)


def _status_de_json(texto: str) -> VersionStatus:
    d = json.loads(texto)
    for k in _LISTAS_DE_COMMIT:
        if k in d:
            d[k] = [_commit_de_json(c) for c in d[k]]
    if d.get("liberada_em") is not None:
        d["liberada_em"] = datetime.datetime.fromisoformat(d["liberada_em"])
    return VersionStatus(**d)


def _versao_info(linha: models.Versao) -> VersaoInfo:
    return VersaoInfo(
        numero=linha.numero,
        tipo=linha.tipo,
        base_ref=linha.base_ref,
        base_commit=linha.base_commit,
        liberada_em=linha.liberada_em,
        atualizada_em=linha.atualizada_em,
    )


def _repo_info(linha: models.Repo) -> RepoInfo:
    return RepoInfo(nome=linha.nome)


@dataclass
class Estado:
    sessao: Session

    def verificar_conexao(self) -> None:
        """`SELECT 1`: o banco responde? Usado pelo `monitor-versoes diagnostico`."""
        try:
            self.sessao.execute(text("SELECT 1"))
        except DBAPIError as e:
            self._traduzir_erro(e)

    def revisao_migracao(self) -> str | None:
        """`version_num` da tabela `alembic_version`; `None` se a tabela não
        existe ou está vazia (banco sem migração)."""
        try:
            if not inspect(self.sessao.connection()).has_table("alembic_version"):
                return None
            revisao = self.sessao.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar()
        except DBAPIError as e:
            self._traduzir_erro(e)
        return None if revisao is None else str(revisao)

    def garantir_repo(self, nome: str, /) -> None:
        if self._scalar(select(models.Repo).where(models.Repo.nome == nome)) is None:
            self.sessao.add(models.Repo(nome=nome))
        self._commit()

    def listar_repos(self) -> list[RepoInfo]:
        return [
            _repo_info(linha)
            for linha in self._scalars(select(models.Repo).order_by(models.Repo.nome))
        ]

    def registrar_versao(self, repo: str, info: VersaoInfo, /) -> None:
        # Idempotente e nao-destrutivo: a base e o ponto onde a branch foi
        # cortada, gravado uma vez. Reescreve-la faria a base de uma X.0.0
        # seguir o tip atual da principal.
        repo_id = self._repo_id(repo)
        if self._versao(repo_id, info.numero) is not None:
            return
        self.sessao.add(
            models.Versao(
                repo_id=repo_id,
                numero=info.numero,
                tipo=info.tipo,
                base_ref=info.base_ref,
                base_commit=info.base_commit,
                liberada_em=info.liberada_em,
            )
        )
        self._commit()

    def regravar_base(
        self, repo: str, versao: str, base_ref: str, base_commit: str, /
    ) -> None:
        linha = self._versao(self._repo_id(repo), versao)
        if linha is None:
            raise NaoEncontrado(f"versão {versao} não registrada em {repo}")
        linha.base_ref = base_ref
        linha.base_commit = base_commit
        self._commit()

    def marcar_liberadas(
        self, repo: str, liberadas: dict[str, datetime.datetime], /
    ) -> None:
        repo_id = self._repo_id(repo)
        for numero, quando in liberadas.items():
            linha = self._versao(repo_id, numero)
            # ignora versao ausente do estado e nao reescreve data ja gravada:
            # a primeira observacao da tag e a boa.
            if linha is None or linha.liberada_em is not None:
                continue
            linha.liberada_em = quando
        self._commit()

    def versao(self, repo: str, numero: str, /) -> VersaoInfo | None:
        linha = self._versao(self._repo_id(repo), numero)
        if linha is None:
            return None
        return _versao_info(linha)

    def versoes(self, repo: str, /) -> list[VersaoInfo]:
        return [
            _versao_info(linha)
            for linha in self._scalars(
                select(models.Versao)
                .where(models.Versao.repo_id == self._repo_id(repo))
                .order_by(models.Versao.numero)
            )
        ]

    def marcar_atualizada(
        self, repo: str, versao: str, quando: datetime.datetime, /
    ) -> None:
        linha = self._versao(self._repo_id(repo), versao)
        if linha is None:
            raise NaoEncontrado(f"versão {versao} não registrada em {repo}")
        linha.atualizada_em = quando
        self._commit()

    def atribuicoes(self, repo: str, versao: str, /) -> list[Atribuicao]:
        versao_id = self._versao_id(repo, versao)
        if versao_id is None:
            return []
        commits: dict[str, list[str]] = {}
        for linha in self._scalars(
            select(models.AtribuicaoCommit)
            .where(models.AtribuicaoCommit.versao_id == versao_id)
            .order_by(
                models.AtribuicaoCommit.chamado, models.AtribuicaoCommit.hash_origem
            )
        ):
            commits.setdefault(linha.chamado, []).append(linha.hash_origem)
        return [
            Atribuicao(
                chamado=a.chamado,
                marcada=a.marcada,
                estado=a.estado,
                commits=sorted(commits.get(a.chamado, [])),
            )
            for a in self._scalars(
                select(models.Atribuicao)
                .where(models.Atribuicao.versao_id == versao_id)
                .order_by(models.Atribuicao.chamado)
            )
        ]

    def substituir_atribuicoes(
        self, repo: str, versao: str, novas: list[Atribuicao], /
    ) -> None:
        linha = self._versao(self._repo_id(repo), versao)
        if linha is None:
            raise NaoEncontrado(f"versao {versao} nao registrada no estado")
        # A recusa nao pode depender so da trigger: se a versao ja estiver
        # liberada mas o snapshot atual estiver vazio e `novas` tambem vier
        # vazia, os deletes afetam 0 linhas e nenhum insert dispara a trigger
        # — o commit passaria em silencio. Checa aqui, a trigger fica so como
        # cinto-e-suspensorio para SQL escrito a mao.
        if linha.liberada_em is not None:
            raise RecusaDeInvariante(f"versao {versao} liberada e imutavel")
        versao_id = linha.id

        # As duas deletes sao statements Core enviados na hora (nao esperam
        # o flush do commit): se a versao estiver congelada, a trigger dispara
        # aqui mesmo. Por isso o bloco inteiro — deletes, inserts e commit —
        # vai dentro do mesmo try, nao so o commit final.
        try:
            self.sessao.execute(
                delete(models.AtribuicaoCommit).where(
                    models.AtribuicaoCommit.versao_id == versao_id
                )
            )
            self.sessao.execute(
                delete(models.Atribuicao).where(
                    models.Atribuicao.versao_id == versao_id
                )
            )
            for a in novas:
                self.sessao.add(
                    models.Atribuicao(
                        versao_id=versao_id,
                        chamado=a.chamado,
                        marcada=a.marcada,
                        estado=a.estado,
                    )
                )
                for hash_origem in a.commits:
                    self.sessao.add(
                        models.AtribuicaoCommit(
                            versao_id=versao_id,
                            chamado=a.chamado,
                            hash_origem=hash_origem,
                        )
                    )
            self.sessao.commit()
        except DBAPIError as e:
            self._traduzir_erro(e)

    def apagar_versao(self, repo: str, versao: str, /) -> None:
        repo_id = self._repo_id(repo)
        linha = self._versao(repo_id, versao)
        # Antes dos deletes, como em `substituir_atribuicoes`: a trigger so
        # dispara se houver atribuicao a apagar.
        if linha is not None and linha.liberada_em is not None:
            raise RecusaDeInvariante(f"versao {versao} liberada e imutavel")
        try:
            self.sessao.execute(
                delete(models.Exclusao).where(
                    models.Exclusao.repo_id == repo_id,
                    models.Exclusao.versao_numero == versao,
                )
            )
            if linha is not None:
                # Filhas antes da versao: so a verificacao tem cascade.
                for filha in (
                    models.VerificacaoVersao,
                    models.JulgamentoOrfao,
                    models.AtribuicaoCommit,
                    models.Atribuicao,
                ):
                    self.sessao.execute(
                        delete(filha).where(filha.versao_id == linha.id)
                    )
                self.sessao.delete(linha)
            self.sessao.commit()
        except DBAPIError as e:
            self._traduzir_erro(e)

    def exclusoes(self, repo: str, /) -> list[Exclusion]:
        repo_id = self._repo_id(repo)
        return [
            Exclusion(
                hash_origem=e.hash_origem,
                versao_numero=e.versao_numero,
                motivo=e.motivo,
            )
            for e in self._scalars(
                select(models.Exclusao)
                .where(models.Exclusao.repo_id == repo_id)
                .order_by(models.Exclusao.id)
            )
        ]

    def sem_entrega(self, repo: str, /) -> dict[str, str]:
        repo_id = self._repo_id(repo)
        return {
            s.chamado: s.motivo
            for s in self._scalars(
                select(models.SemEntrega)
                .where(models.SemEntrega.repo_id == repo_id)
                .order_by(models.SemEntrega.chamado)
            )
        }

    def marcar_sem_entrega(self, repo: str, chamado: str, motivo: str, /) -> None:
        self.sessao.merge(
            models.SemEntrega(
                repo_id=self._repo_id(repo), chamado=chamado, motivo=motivo
            )
        )
        self._commit()

    def desmarcar_sem_entrega(self, repo: str, chamado: str, /) -> None:
        marca = self.sessao.get(models.SemEntrega, (self._repo_id(repo), chamado))
        if marca is None:
            raise NaoEncontrado(f"chamado {chamado} nao esta marcado sem entrega")
        self.sessao.delete(marca)
        self._commit()

    def julgamentos_orfao(self, repo: str, /) -> list[JulgamentoOrfao]:
        repo_id = self._repo_id(repo)
        julgamentos = [
            JulgamentoOrfao(
                hash_origem=j.hash_origem,
                versao_numero=numero,
                chamado=j.chamado,
                motivo=j.motivo,
            )
            for j, numero in self._linhas(
                select(models.JulgamentoOrfao, models.Versao.numero)
                .join(
                    models.Versao, models.Versao.id == models.JulgamentoOrfao.versao_id
                )
                .where(models.Versao.repo_id == repo_id)
            )
        ]
        # Ordena aqui, nao no ORDER BY: a ordem fica a mesma do fake, sem
        # depender da collation do banco.
        return sorted(julgamentos, key=lambda j: (j.versao_numero, j.hash_origem))

    def julgar_orfao(self, repo: str, j: JulgamentoOrfao, /) -> None:
        versao_id = self._versao_id(repo, j.versao_numero)
        if versao_id is None:
            raise NaoEncontrado(f"versao {j.versao_numero} nao registrada no estado")
        # merge: julgar de novo o mesmo orfao substitui, sem duplicar a chave.
        self.sessao.merge(
            models.JulgamentoOrfao(
                versao_id=versao_id,
                hash_origem=j.hash_origem,
                chamado=j.chamado,
                motivo=j.motivo,
            )
        )
        self._commit()

    def commits_de_pr(
        self, repo: str, pr_ids: list[int], /
    ) -> dict[int, list[CommitRef]]:
        repo_id = self._repo_id(repo)
        achados: dict[int, list[CommitRef]] = {}
        for linha in self._scalars(
            select(models.PrCommitCache)
            .where(
                models.PrCommitCache.repo_id == repo_id,
                models.PrCommitCache.pr_id.in_(pr_ids),
            )
            # hash_origem no ORDER BY tambem: dois commits com o mesmo segundo
            # sairiam em ordem arbitraria, e o fake nao teria como concordar.
            .order_by(
                models.PrCommitCache.pr_id,
                models.PrCommitCache.commit_date,
                models.PrCommitCache.hash_origem,
            )
        ):
            achados.setdefault(linha.pr_id, []).append(
                CommitRef(
                    hash_origem=linha.hash_origem,
                    parent=linha.parent,
                    commit_date=linha.commit_date,
                    msg=linha.msg,
                )
            )
        return achados

    def gravar_commits_de_pr(
        self, repo: str, commits: dict[int, list[CommitRef]], /
    ) -> None:
        repo_id = self._repo_id(repo)
        for pr_id, refs in commits.items():
            for c in refs:
                # merge e nao add: a fonte regrava a mesma PR quando o cache
                # dela saiu vazio (PR so de merge commit), e um add duplicaria
                # a chave.
                self.sessao.merge(
                    models.PrCommitCache(
                        repo_id=repo_id,
                        pr_id=pr_id,
                        hash_origem=c.hash_origem,
                        parent=c.parent,
                        commit_date=c.commit_date,
                        msg=c.msg,
                    )
                )
        self._commit()

    def prs_indexadas(self, repo: str, /) -> list[PrIndex]:
        repo_id = self._repo_id(repo)
        return [
            PrIndex(
                pr_id=linha.pr_id,
                titulo=linha.titulo,
                branch=linha.branch,
                updated_on=linha.updated_on,
            )
            for linha in self._scalars(
                select(models.PrMergeada)
                .where(models.PrMergeada.repo_id == repo_id)
                .order_by(models.PrMergeada.pr_id)
            )
        ]

    def marca_varredura(self, repo: str, host: str, /) -> datetime.datetime | None:
        linha = self._scalar(
            select(models.VarreduraPr).where(
                models.VarreduraPr.repo_id == self._repo_id(repo)
            )
        )
        return None if linha is None or linha.host != host else linha.ate

    def gravar_varredura(
        self, repo: str, host: str, prs: list[PrIndex], ate: datetime.datetime, /
    ) -> None:
        """Indice e marca na MESMA transacao.

        E o que impede varredura interrompida de avancar a marca: sem isso, as
        PRs que faltaram ficariam fora da proxima janela e sumiriam para sempre.
        """
        repo_id = self._repo_id(repo)
        gravada = self._scalar(
            select(models.VarreduraPr).where(models.VarreduraPr.repo_id == repo_id)
        )
        if gravada is not None and gravada.host != host:
            # Sem commit intermediario: o apagar e o gravar saem no mesmo
            # `_commit`, e uma falha no meio nao deixa indice zerado com a
            # marca antiga. Os deletes vao na hora, entao o erro deles tambem
            # precisa da traducao.
            try:
                self.sessao.execute(
                    delete(models.PrMergeada).where(
                        models.PrMergeada.repo_id == repo_id
                    )
                )
                self.sessao.execute(
                    delete(models.PrCommitCache).where(
                        models.PrCommitCache.repo_id == repo_id
                    )
                )
            except DBAPIError as e:
                self._traduzir_erro(e)
        for pr in prs:
            # merge: a varredura incremental reentrega PR que so mudou de
            # titulo, e um add duplicaria a chave.
            self.sessao.merge(
                models.PrMergeada(
                    repo_id=repo_id,
                    pr_id=pr.pr_id,
                    titulo=pr.titulo,
                    branch=pr.branch,
                    updated_on=pr.updated_on,
                )
            )
        self.sessao.merge(models.VarreduraPr(repo_id=repo_id, host=host, ate=ate))
        self._commit()

    def gravar_verificacao(self, repo: str, versao: str, v: Verificacao, /) -> None:
        versao_id = self._versao_id(repo, versao)
        if versao_id is None:
            raise NaoEncontrado(f"versao {versao} nao registrada no estado")
        self.sessao.merge(
            models.VerificacaoVersao(
                versao_id=versao_id,
                tip=v.tip,
                impressao=v.impressao,
                verificado_em=v.verificado_em,
                status=_status_para_json(v.status),
            )
        )
        self._commit()

    def verificacao(self, repo: str, versao: str, /) -> Verificacao | None:
        versao_id = self._versao_id(repo, versao)
        if versao_id is None:
            return None
        linha = self._scalar(
            select(models.VerificacaoVersao).where(
                models.VerificacaoVersao.versao_id == versao_id
            )
        )
        if linha is None:
            return None
        try:
            status = _status_de_json(linha.status)
        except ValueError, TypeError, AttributeError:
            # cache ilegivel (formato antigo ou corrompido) vale como ausente
            return None
        return Verificacao(
            tip=linha.tip,
            impressao=linha.impressao,
            verificado_em=linha.verificado_em,
            status=status,
        )

    # -- internos --------------------------------------------------------

    def _repo_id(self, repo: str) -> int:
        linha = self._scalar(select(models.Repo).where(models.Repo.nome == repo))
        if linha is None:
            raise NaoEncontrado(f"repo '{repo}' nao encontrado no estado")
        return linha.id

    def _versao(self, repo_id: int, numero: str) -> models.Versao | None:
        return self._scalar(
            select(models.Versao).where(
                models.Versao.repo_id == repo_id, models.Versao.numero == numero
            )
        )

    def _scalar(self, stmt: Select[tuple[_Linha]]) -> _Linha | None:
        """Le uma linha (ou None). Ler tambem pode achar o banco fora do ar
        — sem isso todo metodo de escrita, que abre com uma leitura, vazaria
        um OperationalError crua antes de chegar perto de um commit."""
        try:
            return self.sessao.scalar(stmt)
        except DBAPIError as e:
            self._traduzir_erro(e)

    def _scalars(self, stmt: Select[tuple[_Linha]]) -> Iterable[_Linha]:
        try:
            return self.sessao.scalars(stmt)
        except DBAPIError as e:
            self._traduzir_erro(e)

    def _linhas(self, stmt: Select[tuple[_Linha, str]]) -> list[tuple[_Linha, str]]:
        try:
            return [(a, b) for a, b in self.sessao.execute(stmt).tuples()]
        except DBAPIError as e:
            self._traduzir_erro(e)

    def _versao_id(self, repo: str, numero: str) -> int | None:
        linha = self._versao(self._repo_id(repo), numero)
        return None if linha is None else linha.id

    def _commit(self) -> None:
        """Traduz erro do banco em MotorError.

        A trigger de congelamento chega aqui como DBAPIError; deixa-la subir
        crua imprimiria traceback do driver em vez de mensagem util.

        DBAPIError e nao DatabaseError: InterfaceError e irmao de
        DatabaseError, nao filho — com o catch mais estreito ele escapava como
        "Erro interno fatal (bug)" com traceback, que e justamente a confusao
        operador-vs-bug que o motor promete nao fazer.
        """
        try:
            self.sessao.commit()
        except DBAPIError as e:
            self._traduzir_erro(e)

    def _traduzir_erro(self, e: DBAPIError) -> NoReturn:
        """Congelamento vira recusa; erro do SQLite, banco inacessivel.

        O congelamento e identificado pelo marcador `MV001` que a trigger poe
        na mensagem (o SQLite nao tem errcode), e nao pelo texto da mensagem:
        reescrever o texto da trigger nao quebra esta traducao.
        """
        self.sessao.rollback()
        if ERRCODE_VERSAO_CONGELADA in str(e.orig):
            raise RecusaDeInvariante(
                "versao liberada e imutavel — remarque a tarefa para a proxima versao"
            ) from e
        if type(e.orig).__module__.startswith("sqlite3"):
            raise BackendIndisponivel(
                f"banco inacessivel: {e.orig}. "
                "Confira DATABASE_SQLITE_PATH e as permissoes do arquivo"
            ) from e
        raise MotorError(f"erro do banco: {e.orig}") from e
