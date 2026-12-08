"""Cruzamento das tres fontes: fonte de tarefas (alvo) x estado x git."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field, replace

from motor.domain.types import (
    Alvo,
    Atribuicao,
    CommitRef,
    Exclusion,
    Presence,
    TargetSet,
    TaskTarget,
    VersionStatus,
)


def filtrar_excluidos(
    alvo: TargetSet, excluidos: list[Exclusion], versao: str
) -> TargetSet:
    """Tira do alvo os commits marcados como excluidos.

    `versao_numero` None vale para todo o repo (ex.: commit revertido); com
    valor, so para aquela versao. Sem isso, todo verificar reportaria o mesmo
    falso-positivo para sempre.
    """
    fora = {
        e.hash_origem
        for e in excluidos
        if e.versao_numero is None or e.versao_numero == versao
    }
    return {
        chamado: replace(
            tt, commits=[c for c in tt.commits if c.hash_origem not in fora]
        )
        for chamado, tt in alvo.items()
    }


def incluir_julgados(
    alvo: TargetSet, julgados: dict[str, list[CommitRef]]
) -> TargetSet:
    """Soma aos commits de cada tarefa do alvo os seus orfaos julgados.

    O julgamento acrescenta commit a tarefa que ja esta no alvo, nunca poe
    tarefa nele: chamado fora do alvo e ignorado. Hash que a tarefa ja tinha
    pela fonte de commits nao se repete.
    """
    novo: TargetSet = {}
    for chamado, tt in alvo.items():
        extras = julgados.get(chamado, [])
        ja = {c.hash_origem for c in tt.commits}
        somar = [c for c in extras if c.hash_origem not in ja]
        novo[chamado] = replace(tt, commits=[*tt.commits, *somar]) if somar else tt
    return novo


def diff_tasks(
    alvo: TargetSet, anteriores: list[Atribuicao]
) -> tuple[list[str], list[str]]:
    """Diferenca simetrica entre o alvo de agora e o estado gravado no run
    anterior. E o que detecta tarefa desmarcada no rastreador — comparar depois de
    sobrescrever apagaria a propria evidencia.
    """
    antes = {a.chamado for a in anteriores}
    novas = [ch for ch, tt in alvo.items() if ch not in antes and tt.commits]
    removidas = [ch for ch in antes if ch not in alvo]
    return sorted(novas), sorted(removidas)


def atribuicoes_de(
    alvo: TargetSet,
    presentes: dict[str, Presence],
    anteriores: Sequence[Atribuicao] = (),
) -> list[Atribuicao]:
    """Projeta o alvo resolvido no formato que vai para o estado.

    Tarefa com commit que ja foi aplicado e agora esta ausente continua
    `aplicado`: rebaixar para `pendente` apagaria o sinal de commit sumido no
    proximo `reconciliar`, que e uma correcao automatica do estado
    (docs/decisoes/012-divergencia-entre-fontes.md). O sinal se desfaz sozinho
    quando o commit volta a estar presente no alvo. Nesse caso misto, commit
    novo ainda ausente fica fora da atribuicao: gravado como aplicado, viraria
    falso sumido; o alvo segue cobrando-o como faltante.
    """
    aplicados_antes = {
        h for a in anteriores if a.estado == "aplicado" for h in a.commits
    }

    def ausente(hash_origem: str) -> bool:
        return presentes.get(hash_origem, Presence.AUSENTE) == Presence.AUSENTE

    def projetar(tt: TaskTarget) -> Atribuicao:
        hashes = [c.hash_origem for c in tt.commits]
        if hashes and not any(ausente(h) for h in hashes):
            estado, gravados = "aplicado", hashes
        elif any(ausente(h) and h in aplicados_antes for h in hashes):
            estado = "aplicado"
            gravados = [h for h in hashes if not ausente(h) or h in aplicados_antes]
        else:
            estado, gravados = "pendente", hashes
        return Atribuicao(
            chamado=tt.chamado, marcada=tt.marcada, estado=estado, commits=gravados
        )

    return [projetar(tt) for tt in alvo.values()]


@dataclass(frozen=True)
class FatosDoGit:
    """O que o chamador ja apurou no git sobre os commits do alvo."""

    presentes: dict[str, Presence]
    conflitantes: list[CommitRef]
    suspeitos_conteudo: Sequence[CommitRef] = ()
    conflito_causado_por: dict[str, list[str]] = field(default_factory=dict)


def reconciliar(
    alvo: Alvo,
    anteriores: list[Atribuicao],
    sem_entrega: dict[str, str],
    fatos: FatosDoGit,
) -> VersionStatus:
    """Produz o VersionStatus. Funcao pura: os fatos do git chegam
    pre-computados pelo chamador.
    """
    presentes = fatos.presentes
    novas, removidas = diff_tasks(alvo.tasks, anteriores)

    faltantes: list[CommitRef] = []
    ancestrais: list[CommitRef] = []
    for tt in alvo.tasks.values():
        for c in tt.commits:
            if presentes.get(c.hash_origem, Presence.AUSENTE) == Presence.AUSENTE:
                faltantes.append(c)
            else:
                ancestrais.append(c)

    # So atribuicao aplicada pode ter commit "sumido": pendente e commit que
    # ainda nao foi cherry-pickado, entao estar ausente do alvo e o normal —
    # contar isso diria "estado divergente do git" (estado corrompido) numa
    # versao recem-criada, mandando o operador investigar o que nao existe.
    sumidos = sorted(
        {
            h
            for a in anteriores
            if a.estado == "aplicado"
            for h in a.commits
            if presentes.get(h, Presence.AUSENTE) == Presence.AUSENTE
        }
    )
    estado_integro = not sumidos

    # Tarefa marcada sem nenhum commit achado nao pode passar despercebida
    # (falso-verde). So sai da lista se reconhecida em sem_entrega.
    sem_commits = sorted(
        ch for ch, tt in alvo.tasks.items() if not tt.commits and ch not in sem_entrega
    )

    status = VersionStatus(
        tasks_novas=novas,
        tasks_removidas=removidas,
        tasks_ambiguas=list(alvo.ambiguas),
        estado_integro=estado_integro,
        commits_sumidos=sumidos,
        faltantes=faltantes,
        ancestrais=ancestrais,
        conflitantes=fatos.conflitantes,
        suspeitos_conteudo=list(fatos.suspeitos_conteudo),
        conflito_causado_por=dict(fatos.conflito_causado_por),
        tasks_sem_commits=sem_commits,
    )
    return replace(status, verde=verde(status))


def verde(s: VersionStatus) -> bool:
    return (
        not s.tasks_novas
        and not s.tasks_removidas
        and s.estado_integro
        and not s.faltantes
        and not s.tasks_sem_commits
        and not s.tasks_ambiguas
    )


def com_lote_aplicado(s: VersionStatus) -> VersionStatus:
    """O que o `verificar` diria logo depois de o lote aplicar todos os faltantes.

    Os faltantes passam a presentes. Escopo novo ou removido zera: a verificação
    que produziu `s` já regravou as atribuições com o alvo dela. O resto o lote
    não muda — ele só adiciona história.
    """
    aplicado = replace(
        s,
        tasks_novas=[],
        tasks_removidas=[],
        faltantes=[],
        ancestrais=[*s.ancestrais, *s.faltantes],
        conflitantes=[],
        conflito_causado_por={},
    )
    return replace(aplicado, verde=verde(aplicado))
