import { describe, expect, it } from "vitest";
import {
  EstadoBloco,
  Lado,
  type LadoDoBloco,
  aceitouLado,
  blocos,
  estadoDoBloco,
  localizar,
  proximoPendente,
  recolher,
  secoesDoBloco,
  temMarcadores,
  trecho,
} from "./conflito";

const BLOCO_2_VIAS = "antes\n<<<<<<< ours\nA\n=======\nB\n>>>>>>> theirs\n";
const BLOCO_3_VIAS =
  "<<<<<<< ours\nA\n||||||| base\nB\n=======\nC\n>>>>>>> theirs\n";
const DOIS_BLOCOS =
  "x\r\n<<<<<<< ours\r\nA1\r\n=======\r\nB1\r\n>>>>>>> theirs\r\nmeio\r\n" +
  "<<<<<<< ours\r\nA2\r\n||||||| base\r\nO2\r\n=======\r\nB2\r\n>>>>>>> theirs\r\nfim";

describe("blocos", () => {
  it("de 2 vias não tem base", () => {
    expect(blocos(BLOCO_2_VIAS)).toEqual([
      { inicio: 2, fim: 6, ours: "A\n", base: null, theirs: "B\n" },
    ]);
  });

  it("de 3 vias traz a base", () => {
    expect(blocos(BLOCO_3_VIAS)).toEqual([
      { inicio: 1, fim: 7, ours: "A\n", base: "B\n", theirs: "C\n" },
    ]);
  });

  it("acha cada bloco com as próprias linhas", () => {
    expect(blocos(DOIS_BLOCOS)).toEqual([
      { inicio: 2, fim: 6, ours: "A1\r\n", base: null, theirs: "B1\r\n" },
      { inicio: 8, fim: 14, ours: "A2\r\n", base: "O2\r\n", theirs: "B2\r\n" },
    ]);
  });
});

describe("trecho", () => {
  it.each([
    [Lado.OURS, "A2\r\n"],
    [Lado.THEIRS, "B2\r\n"],
    [Lado.AMBOS, "A2\r\nB2\r\n"],
    [Lado.BASE, "O2\r\n"],
  ] as [LadoDoBloco, string][])("%s dá o texto daquele lado do bloco", (lado, esperado) => {
    const [, bloco] = blocos(DOIS_BLOCOS);
    expect(trecho(bloco!, lado)).toBe(esperado);
  });
});

it.each([
  ["a\nb\n", false],
  [BLOCO_2_VIAS, true],
  [BLOCO_3_VIAS, true],
  ["========\n", false],
  ["a <<<<<<< b\n", false],
  ["a\r\n=======\r\nb\r\n", true],
  ["a\u2028=======\n", false],
])("temMarcadores(%j) = %s", (texto, esperado) => {
  expect(temMarcadores(texto)).toBe(esperado);
});

describe("localizar", () => {
  const faixas = (
    arquivo: string,
    resultado: string,
    lado: Lado.OURS | Lado.THEIRS,
  ) => localizar(arquivo, resultado, blocos(resultado), lado);
  const bloco = (ours: string, theirs: string) =>
    `<<<<<<< ours\n${ours}=======\n${theirs}>>>>>>> theirs\n`;

  it("lado vazio fica no lugar do bloco mesmo com o contexto repetido antes", () => {
    const item = (n: number) => `${n}: {\n  'visivel': False,\n  'tipo': 'B',\n},\n`;
    const antes = item(1) + item(2) + item(3);
    const resultado = antes + bloco("", item(4)) + "}\n";
    expect(faixas(antes + "}\n", resultado, Lado.OURS)).toEqual([
      { inicio: 13, fim: 12 },
    ]);
    expect(faixas(antes + item(4) + "}\n", resultado, Lado.THEIRS)).toEqual([
      { inicio: 13, fim: 16 },
    ]);
  });

  it("trecho repetido antes do bloco não é confundido com ele", () => {
    expect(
      faixas("X\na\nX\nb\n", "X\na\n" + bloco("X\n", "Y\n") + "b\n", Lado.OURS),
    ).toEqual([{ inicio: 3, fim: 3 }]);
  });

  it("acompanha o que o outro lado mudou fora dos blocos", () => {
    // Sem conflito, o outro lado incluiu "n1" e "n2" e apagou "velha".
    const resultado =
      "n1\nn2\na\n" + bloco("X\n", "Y\n") + "m\n" + bloco("", "Z\n") + "b\n";
    expect(faixas("a\nX\nm\nb\nvelha\n", resultado, Lado.OURS)).toEqual([
      { inicio: 2, fim: 2 },
      { inicio: 4, fim: 3 },
    ]);
  });

  it("lado com outro fim de linha que o resultado", () => {
    const resultado = "X\na\n" + bloco("X\n", "Y\n") + "b\n";
    expect(faixas("X\r\na\r\nX\r\nb\r\n", resultado, Lado.OURS)).toEqual([
      { inicio: 3, fim: 3 },
    ]);
  });

  it("lados diferentes demais ficam sem destaque, perto da linha do resultado", () => {
    const linhas = (s: string) =>
      Array.from({ length: 20_000 }, (_, i) => `${s}${i}\n`).join("");
    const resultado = linhas("r") + bloco("X\n", "Y\n");
    expect(faixas(linhas("o") + "X\n", resultado, Lado.OURS)).toEqual([
      { inicio: 20_001, fim: 20_000 },
    ]);
  });

  it("bloco no fim do arquivo sem quebra final", () => {
    const resultado = "a\n" + bloco("X\n", "Y\n").trimEnd();
    expect(faixas("a\nX", resultado, Lado.OURS)).toEqual([{ inicio: 2, fim: 2 }]);
  });
});

describe("recolher", () => {
  it("esconde o que fica fora do contexto das faixas visíveis", () => {
    expect(recolher(20, [{ inicio: 10, fim: 11 }], 3)).toEqual([
      { inicio: 1, fim: 6 },
      { inicio: 15, fim: 20 },
    ]);
  });

  it("junta contextos que se encostam e não esconde uma linha só", () => {
    expect(
      recolher(
        20,
        [
          { inicio: 5, fim: 5 },
          { inicio: 9, fim: 9 },
        ],
        3,
      ),
    ).toEqual([{ inicio: 13, fim: 20 }]);
  });

  it("faixa vazia também ganha contexto", () => {
    expect(recolher(20, [{ inicio: 5, fim: 4 }], 3)).toEqual([
      { inicio: 8, fim: 20 },
    ]);
  });

  it("sem faixa visível não esconde nada", () => {
    expect(recolher(20, [], 3)).toEqual([]);
  });
});

describe("estadoDoBloco", () => {
  const ours = { lado: Lado.OURS, texto: "A\n" };

  it.each([
    [BLOCO_2_VIAS, null, EstadoBloco.ABERTO],
    ["A\n", ours, EstadoBloco.DECIDIDO],
    ["A mexido\n", ours, EstadoBloco.EDITADO],
    // O Ctrl+Z depois do Aceitar volta os marcadores.
    [BLOCO_2_VIAS, ours, EstadoBloco.ABERTO],
    ["x\n", null, EstadoBloco.EDITADO],
  ])("%j com %j é %s", (atual, decisao, esperado) => {
    expect(estadoDoBloco(atual, decisao)).toBe(esperado);
  });
});

describe("aceitouLado", () => {
  it("ambos vale para os dois lados", () => {
    const ambos = { lado: Lado.AMBOS, texto: "" };
    expect(aceitouLado(ambos, Lado.OURS)).toBe(true);
    expect(aceitouLado(ambos, Lado.THEIRS)).toBe(true);
  });

  it("um lado não vale para o outro, e sem decisão nada vale", () => {
    expect(aceitouLado({ lado: Lado.OURS, texto: "" }, Lado.THEIRS)).toBe(
      false,
    );
    expect(aceitouLado(null, Lado.OURS)).toBe(false);
  });
});

describe("secoesDoBloco", () => {
  it("dá a faixa de cada marcador e de cada seção, em linhas do texto", () => {
    const [bloco] = blocos("x\n" + BLOCO_3_VIAS);
    expect(secoesDoBloco(bloco!)).toEqual([
      { faixa: { inicio: 2, fim: 2 }, lado: null },
      { faixa: { inicio: 3, fim: 3 }, lado: Lado.OURS },
      { faixa: { inicio: 4, fim: 4 }, lado: null },
      { faixa: { inicio: 5, fim: 5 }, lado: Lado.BASE },
      { faixa: { inicio: 6, fim: 6 }, lado: null },
      { faixa: { inicio: 7, fim: 7 }, lado: Lado.THEIRS },
      { faixa: { inicio: 8, fim: 8 }, lado: null },
    ]);
  });

  it("sem base e com seção vazia", () => {
    const [bloco] = blocos("<<<<<<< ours\n=======\nB\nC\n>>>>>>> theirs\n");
    expect(secoesDoBloco(bloco!)).toEqual([
      { faixa: { inicio: 1, fim: 1 }, lado: null },
      { faixa: { inicio: 2, fim: 1 }, lado: Lado.OURS },
      { faixa: { inicio: 2, fim: 2 }, lado: null },
      { faixa: { inicio: 3, fim: 4 }, lado: Lado.THEIRS },
      { faixa: { inicio: 5, fim: 5 }, lado: null },
    ]);
  });
});

describe("proximoPendente", () => {
  const lista = (...resolvidos: boolean[]) =>
    resolvidos.map((resolvido, i) => ({ caminho: `a${i + 1}`, resolvido }));

  it.each([
    ["o seguinte na lista", lista(true, false, false), "a1", "a2"],
    ["volta ao início depois do último", lista(true, false, true), "a3", "a2"],
    ["pula os já resolvidos", lista(false, true, true), "a2", "a1"],
  ])("abre %s", (_, arquivos, resolvido, esperado) => {
    expect(proximoPendente(arquivos, resolvido)).toBe(esperado);
  });

  it("devolve null quando o resolvido era o último pendente", () => {
    expect(proximoPendente(lista(true, true), "a2")).toBeNull();
  });
});
