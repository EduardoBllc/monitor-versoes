import { MantineProvider } from "@mantine/core";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { CommitRef, VersionStatus } from "../../api/tipos";
import { Veredito } from "./Veredito";

const commit = (hash_origem: string): CommitRef => ({
  hash_origem,
  parent: "p",
  chamado: "100",
  commit_date: "2026-01-01T00:00:00Z",
  msg: "x",
});

// Texto visível, sem tags: o que o operador lê.
const veredito = (s: Partial<VersionStatus>): string =>
  renderToStaticMarkup(
    <MantineProvider>
      <Veredito
        gravada={{
          verificado_em: new Date().toISOString(),
          status: { verde: false, estado_integro: true, ...s },
        }}
        erro={null}
      />
    </MantineProvider>,
  )
    .replace(/<[^>]+>/g, " ")
    .replace(/\s+/g, " ");

describe("Veredito", () => {
  it("mostra o alerta dos chamados ambíguos quando só eles derrubam o verde", () => {
    const texto = veredito({ tasks_ambiguas: ["101", "102"] });
    expect(texto).toContain("Pendências encontradas");
    expect(texto).toContain("2 ambíguos");
    expect(texto).toContain("Chamados em mais de uma versão: 101, 102");
  });

  it("mostra os hashes curtos dos commits sumidos quando o estado diverge", () => {
    const texto = veredito({
      estado_integro: false,
      commits_sumidos: ["abcdef1234567890"],
    });
    expect(texto).toContain("Pendências encontradas");
    expect(texto).toContain("estado divergente");
    expect(texto).toContain("Estado divergente do git: abcdef12 ");
    expect(texto).not.toContain("abcdef1234567890");
  });

  it.each<[string, Partial<VersionStatus>, string]>([
    ["escopo novo", { tasks_novas: ["1"] }, "escopo +1 −0"],
    ["escopo removido", { tasks_removidas: ["1"] }, "escopo +0 −1"],
    ["faltante", { faltantes: [commit("a1")] }, "1 faltante"],
    ["sem commits", { tasks_sem_commits: ["1"] }, "1 sem commits"],
    ["ambíguo", { tasks_ambiguas: ["1"] }, "1 ambíguo"],
    ["estado divergente", { estado_integro: false, commits_sumidos: ["a1"] }, "estado divergente"],
  ])("indica o que derruba o verde: %s", (_, s, indicacao) => {
    expect(veredito(s)).toContain(indicacao);
  });

  it("separa conflitos e suspeitos como informativo dos faltantes", () => {
    const faltantes = [commit("a1"), commit("b2"), commit("c3")];
    const texto = veredito({
      faltantes,
      conflitantes: faltantes.slice(0, 2),
      suspeitos_conteudo: faltantes.slice(2),
    });
    expect(texto).toContain("informativo — dos faltantes: 2 conflitos · 1 suspeito");
    expect(texto.match(/conflito/g)).toHaveLength(1);
    expect(veredito({ faltantes })).not.toContain("informativo");
  });
});
