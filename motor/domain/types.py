"""Tipos do domínio. Só dados, sem comportamento."""

from __future__ import annotations

import datetime
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import IntEnum


class Presence(IntEnum):
    AUSENTE = 0
    ANCESTRAL = 1
    TRAILER = 2
    PATCH_ID = 3


@dataclass(frozen=True)
class BaseRef:
    ref: str = ""  # "13.6.0"
    commit: str = ""  # hash


# Toda data de commit que vem do git (%cI) ou do host de PR tem fuso. A
# ausencia de data tem de ter fuso tambem, senao a comparacao com uma data de
# verdade estoura com TypeError.
SEM_DATA = datetime.datetime.min.replace(tzinfo=datetime.UTC)


@dataclass(frozen=True)
class CommitRef:
    hash_origem: str = ""
    parent: str = ""  # pai do commit na origem (necessario pro predict_merge)
    chamado: str = ""  # "255514"
    commit_date: datetime.datetime = SEM_DATA
    msg: str = ""


@dataclass(frozen=True)
class PrIndex:
    """PR mergeada como o indice local a conhece.

    Guarda titulo e branch CRUS, nao o numero do chamado extraido: o casamento
    e um predicado (`ch<n>` no comeco do titulo ou dentro da branch), nao uma
    extracao. Uma PR pode citar dois chamados, e extrair um na gravacao seria
    escolher por conta propria qual conta.
    """

    pr_id: int = 0
    titulo: str = ""
    branch: str = ""
    updated_on: datetime.datetime = SEM_DATA


@dataclass(frozen=True)
class TaskTarget:
    chamado: str = ""  # numero do chamado — identidade unica da tarefa
    marcada: str = ""  # versao para a qual o rastreador marcou
    commits: list[CommitRef] = field(default_factory=list)


# TargetSet = chamado -> TaskTarget resolvido.
TargetSet = dict[str, TaskTarget]


@dataclass(frozen=True)
class Alvo:
    """Resultado da resolucao de alvo: as tarefas mais o que deu errado nelas."""

    tasks: TargetSet = field(default_factory=dict)
    # chamado marcado em mais de uma versao — dado inconsistente no rastreador.
    ambiguas: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Exclusion:
    """Julgamento humano: commit que nao entra. Estado irredutivel — nao e
    re-derivavel do rastreador nem do git.

    As exclusoes automaticas ("ja presente na base") sumiram: eram
    recomputaveis por definicao e quem responde isso e o oraculo de presenca.
    """

    hash_origem: str = ""
    versao_numero: str | None = None  # None = vale para toda versao do repo
    motivo: str = ""


@dataclass(frozen=True)
class JulgamentoOrfao:
    """Julgamento humano de um commit órfão (sem referência de tarefa) de uma
    versão. Como a `Exclusion`, o git não o recupera.

    `chamado=None` quer dizer "não pertence a chamado nenhum"; senão é o ID
    puro, a mesma chave das atribuições.
    """

    hash_origem: str = ""
    versao_numero: str = ""
    chamado: str | None = None
    motivo: str = ""


@dataclass(frozen=True)
class TipsDaBranch:
    """Para onde a branch aponta em cada lado; "" = não existe nele.

    `remoto` é o do remoto agora, não o da ref de rastreamento, que sobrevive à
    branch apagada por outra máquina.
    """

    local: str = ""
    remoto: str = ""


@dataclass(frozen=True)
class SituacaoDaBranch:
    """Onde a branch de uma versão existe e o que há aberto nela."""

    tips: TipsDaBranch = TipsDaBranch()
    pick_aberto: bool = False
    alteracoes_pendentes: bool = False
    # checkout da branch fora das worktrees do motor; "" se não há.
    presa_em: str = ""


@dataclass(frozen=True)
class Atribuicao:
    chamado: str = ""
    marcada: str = ""  # versao para a qual o rastreador marcou
    estado: str = "pendente"  # pendente | aplicado
    commits: list[str] = field(default_factory=list)  # hashes de origem


@dataclass(frozen=True)
class VersaoInfo:
    numero: str = ""
    # rotulo livre do esquema (`EsquemaVersao.tipo`); None quando o esquema
    # nao classifica a versao.
    tipo: str | None = None
    base_ref: str = ""
    base_commit: str = ""
    liberada_em: datetime.datetime | None = None
    atualizada_em: datetime.datetime | None = None


@dataclass(frozen=True)
class ContextoAtribuicao:
    """O que a politica de atribuicao recebe do nucleo, ja resolvido pelo
    esquema: ela nao acessa git nem tracker
    (docs/decisoes/026-esquema-e-atribuicao-plugaveis.md).

    `liberadas` traz a data de liberacao de cada versao liberada; `corte` e a
    data do commit-base do alvo.
    """

    ordenar: Callable[[list[str]], list[str]]
    abertas: list[str]
    liberadas: dict[str, datetime.datetime]
    corte: datetime.datetime
    piso: str | None = None


@dataclass(frozen=True)
class RepoInfo:
    nome: str = ""


@dataclass(frozen=True)
class VersionStatus:
    verde: bool = False
    tasks_novas: list[str] = field(
        default_factory=list
    )  # no rastreador, fora do estado
    tasks_removidas: list[str] = field(
        default_factory=list
    )  # no estado, fora do rastreador
    estado_integro: bool = False
    tasks_ambiguas: list[str] = field(
        default_factory=list
    )  # chamado marcado em mais de uma versao aberta
    commits_sumidos: list[str] = field(
        default_factory=list
    )  # no estado, ausentes no git
    faltantes: list[CommitRef] = field(default_factory=list)
    ancestrais: list[CommitRef] = field(
        default_factory=list
    )  # presente no historico, sem cherry-pick a fazer (ancestral, trailer ou patch-id)
    conflitantes: list[CommitRef] = field(
        default_factory=list
    )  # subconjunto de Faltantes que da conflito (merge-tree)
    suspeitos_conteudo: list[CommitRef] = field(
        default_factory=list
    )  # subconjunto de Faltantes com match de mensagem+arquivos no alvo (provavel cherry-pick manual com conteudo divergente) - so alerta, nao conta como presente
    # hash_origem conflitante -> chamados que tocaram as mesmas linhas antes
    # dele e nao estao nesta versao. E a resposta para "de que alteracao esse
    # cherry-pick depende": sem ela o operador sabe que conflita, nao por que.
    conflito_causado_por: dict[str, list[str]] = field(default_factory=dict)
    tasks_sem_commits: list[str] = field(
        default_factory=list
    )  # tarefa no rastreador sem nenhum commit achado e nao reconhecida em sem_entrega
    # Preenchidos so no snapshot de versao liberada
    # (docs/decisoes/010-travas-publicada-e-liberada.md): sem eles a saida
    # e byte-a-byte igual a de uma versao verde em construcao — nada de data,
    # nada de chamados — e um snapshot vazio imprime "verde: True" porque
    # all([]) e True. O operador nao conseguia distinguir "fez o trabalho" de
    # "recusou-se a recalcular".
    liberada_em: datetime.datetime | None = None
    chamados: list[str] = field(default_factory=list)  # chamados do snapshot congelado


@dataclass(frozen=True)
class Verificacao:
    """Resultado de uma verificação, carimbado com o que o torna reaproveitável."""

    tip: str
    impressao: str
    verificado_em: datetime.datetime
    status: VersionStatus
