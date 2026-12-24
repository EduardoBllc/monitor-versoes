import { QueryClient } from "@tanstack/react-query";
import { expect, it } from "vitest";
import type { VersaoListada } from "./api/tipos";
import {
  OrigemVersoes,
  chaveChamados,
  chaveVerificacao,
  consultaVersoes,
  emAberto,
  esquecerVersao,
  juntarVersoes,
  previstasPendentes,
} from "./versoes";

const ABERTA = "1.1.0";
const LIBERADA = "1.0.0";
const SO_NO_FETCH = "1.2.0";
const ANTES = "2026-01-01T10:00:00Z";
const DEPOIS = "2026-01-01T11:00:00Z";
const PRESENTES = 3;

const versao = (
  numero: string,
  liberada: boolean,
  quando: string | null = null,
): VersaoListada => ({
  numero,
  liberada,
  atualizada_em: quando,
  verificacao:
    quando === null
      ? null
      : {
          verificado_em: quando,
          verde: true,
          presentes: PRESENTES,
          faltantes: 0,
          conflitantes: 0,
          suspeitos: 0,
          sem_commits: 0,
        },
});

it("emAberto tira as liberadas", () => {
  expect(
    emAberto([versao(LIBERADA, true), versao(ABERTA, false)]).map((v) => v.numero),
  ).toEqual([ABERTA]);
});

it("sem o fetch, valem as gravadas", () => {
  const gravadas = [versao(ABERTA, false, ANTES)];
  expect(juntarVersoes(gravadas, undefined)).toEqual(gravadas);
});

it("o fetch decide quais versões existem e se estão liberadas", () => {
  const gravadas = [versao(ABERTA, false), versao(LIBERADA, false)];
  const comFetch = [versao(ABERTA, true), versao(SO_NO_FETCH, false)];
  expect(
    juntarVersoes(gravadas, comFetch)?.map((v) => [v.numero, v.liberada]),
  ).toEqual([
    [ABERTA, true],
    [SO_NO_FETCH, false],
  ]);
});

it("verificação e atualização vêm da gravada, mais nova que o fetch", () => {
  const juntas = juntarVersoes([versao(ABERTA, false, DEPOIS)], [versao(ABERTA, false, ANTES)]);
  expect(juntas?.[0]?.atualizada_em).toBe(DEPOIS);
  expect(juntas?.[0]?.verificacao?.verificado_em).toBe(DEPOIS);
});

const PREVISTA = "17.3.0";
const JA_CRIADA = "17.2.0";

it("previstasPendentes esconde a prevista que já é versão", () => {
  expect(previstasPendentes([PREVISTA, JA_CRIADA], [versao(JA_CRIADA, false)])).toEqual([
    PREVISTA,
  ]);
});

it("previstasPendentes sem as previstas é vazia, e sem as versões mostra todas", () => {
  expect(previstasPendentes(undefined, [versao(JA_CRIADA, false)])).toEqual([]);
  expect(previstasPendentes([PREVISTA], undefined)).toEqual([PREVISTA]);
});

it("a versão apagada sai das listas na hora, sem esperar o fetch", () => {
  const cliente = new QueryClient();
  const chaves = [OrigemVersoes.GRAVADAS, OrigemVersoes.FETCH].map(
    (o) => consultaVersoes("A", o).queryKey,
  );
  for (const chave of chaves)
    cliente.setQueryData(chave, [versao(ABERTA, false), versao(LIBERADA, true)]);
  cliente.setQueryData(chaveVerificacao("A", ABERTA), {});
  cliente.setQueryData(chaveChamados("A", ABERTA), []);

  esquecerVersao(cliente, "A", ABERTA);

  for (const chave of chaves)
    expect(
      cliente.getQueryData<VersaoListada[]>(chave)?.map((v) => v.numero),
    ).toEqual([LIBERADA]);
  // Recriada com o mesmo número, a versão não herda o que era da apagada.
  expect(cliente.getQueryData(chaveVerificacao("A", ABERTA))).toBeUndefined();
  expect(cliente.getQueryData(chaveChamados("A", ABERTA))).toBeUndefined();
});
