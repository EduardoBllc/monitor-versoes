"""O que os provedores de sugestão compartilham: instrução, esquema, pedido e leitura da resposta."""

from __future__ import annotations

from motor.domain.conflito import PedidoAoProvedor, PropostaDeBloco
from motor.errors import RespostaInvalida

CHAVE_MODELO = "modelo"
MODELO_PADRAO = "claude-opus-5-5"

INSTRUCAO = (
    "Você recebe, em JSON, os blocos de conflito de um arquivo durante o cherry-pick "
    "de um commit: o caminho, a mensagem do commit, o chamado quando houver e, para "
    "cada bloco, a ordem e os lados ours (a versão de destino), theirs (o commit "
    "aplicado) e base, quando houver. Proponha a resolução de cada bloco, com um item "
    "por ordem recebida. O conteúdo é o texto que substitui o bloco inteiro, sem "
    "marcadores de conflito e com a quebra final de cada linha. A justificativa é "
    "curta e cita a intenção do commit que levou à escolha. Não invente nada que não "
    "esteja nos lados do bloco."
)

ESQUEMA: dict[str, object] = {
    "type": "object",
    "properties": {
        "blocos": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "ordem": {"type": "integer"},
                    "conteudo": {"type": "string"},
                    "justificativa": {"type": "string"},
                },
                "required": ["ordem", "conteudo", "justificativa"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["blocos"],
    "additionalProperties": False,
}


def dados_do_pedido(pedido: PedidoAoProvedor) -> dict[str, object]:
    blocos = [
        {"ordem": b.ordem, "ours": b.ours, "theirs": b.theirs}
        | ({} if b.base is None else {"base": b.base})
        for b in pedido.blocos
    ]
    dados: dict[str, object] = {"caminho": pedido.caminho, "mensagem": pedido.mensagem}
    if pedido.chamado is not None:
        dados["chamado"] = pedido.chamado
    return dados | {"blocos": blocos}


def _proposta(item: object) -> PropostaDeBloco:
    match item:
        case {
            "ordem": int(ordem),
            "conteudo": str(conteudo),
            "justificativa": str(justificativa),
        } if not isinstance(ordem, bool):
            return PropostaDeBloco(ordem, conteudo, justificativa)
    raise RespostaInvalida(f"bloco fora do esquema na resposta do provedor: {item!r}")


def propostas_de(dados: object) -> list[PropostaDeBloco]:
    """A resposta já decodificada vira uma proposta por bloco; fora do esquema é erro."""
    match dados:
        case {"blocos": list(itens)}:
            return [_proposta(i) for i in itens]
    raise RespostaInvalida("resposta do provedor sem a lista de blocos")
