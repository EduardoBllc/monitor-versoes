import { useQuery, type QueryClient } from "@tanstack/react-query";
import { Metodo, api } from "./api/cliente";
import type { VersaoListada } from "./api/tipos";

export enum OrigemVersoes {
  GRAVADAS = "gravadas",
  FETCH = "fetch",
}

// Sem git, é barata: acompanha as verificações das rodadas agendadas.
const INTERVALO_GRAVADAS_MS = 15_000;

// O fetch roda git: reaproveita o resultado por alguns minutos; criar versão força a releitura.
const VALIDADE_FETCH_MS = 3 * 60_000;

const chaveVersoes = (repo: string, origem: OrigemVersoes) =>
  ["versoes", repo, origem] as const;

export const chaveVerificacao = (repo: string, versao: string) =>
  ["verificacao", repo, versao] as const;

export const chaveChamados = (repo: string, versao: string) =>
  ["chamados", repo, versao] as const;

/** Releitura do que uma execução gravou na versão; a lista com fetch fica de fora (git fetch). */
export function invalidarGravadas(cliente: QueryClient, repo: string, versao: string): void {
  void cliente.invalidateQueries({
    queryKey: chaveVersoes(repo, OrigemVersoes.GRAVADAS),
    exact: true,
  });
  void cliente.invalidateQueries({ queryKey: chaveVerificacao(repo, versao), exact: true });
}

export function invalidarFetch(cliente: QueryClient, repo: string): void {
  void cliente.invalidateQueries({
    queryKey: chaveVersoes(repo, OrigemVersoes.FETCH),
    exact: true,
  });
}

/** Tira a versão apagada do cache; as listas se releem, mas sem mostrá-la enquanto isso. */
export function esquecerVersao(cliente: QueryClient, repo: string, versao: string): void {
  for (const origem of Object.values(OrigemVersoes)) {
    const queryKey = chaveVersoes(repo, origem);
    cliente.setQueryData<VersaoListada[]>(queryKey, (lista) =>
      lista?.filter((v) => v.numero !== versao),
    );
    void cliente.invalidateQueries({ queryKey, exact: true });
  }
  cliente.removeQueries({ queryKey: chaveVerificacao(repo, versao), exact: true });
  cliente.removeQueries({ queryKey: chaveChamados(repo, versao), exact: true });
}

const SO_GRAVADAS = "?gravadas=true";

export const consultaVersoes = (repo: string, origem: OrigemVersoes) => ({
  queryKey: chaveVersoes(repo, origem),
  queryFn: () =>
    api<VersaoListada[]>(
      Metodo.GET,
      `/api/repos/${encodeURIComponent(repo)}/versoes${
        origem === OrigemVersoes.GRAVADAS ? SO_GRAVADAS : ""
      }`,
    ),
});

// Quais versões existem e se estão liberadas é do fetch; verificação e atualização, da
// gravada, que o polling mantém mais nova.
export function juntarVersoes(
  gravadas: VersaoListada[] | undefined,
  comFetch: VersaoListada[] | undefined,
): VersaoListada[] | undefined {
  if (comFetch === undefined) return gravadas;
  const porNumero = new Map(gravadas?.map((v) => [v.numero, v]));
  return comFetch.map((v) => {
    const g = porNumero.get(v.numero);
    return g ? { ...v, atualizada_em: g.atualizada_em, verificacao: g.verificacao } : v;
  });
}

// A lista com fetch faz git fetch no repo: a gravada aparece antes e é substituída quando ela chega.
export function useVersoes(
  repo: string,
  habilitado: boolean,
): { versoes: VersaoListada[] | undefined; buscando: boolean; erro: Error | null } {
  const gravadas = useQuery({
    ...consultaVersoes(repo, OrigemVersoes.GRAVADAS),
    enabled: habilitado,
    refetchInterval: INTERVALO_GRAVADAS_MS,
  });
  const comFetch = useQuery({
    ...consultaVersoes(repo, OrigemVersoes.FETCH),
    enabled: habilitado,
    staleTime: VALIDADE_FETCH_MS,
  });
  return {
    versoes: juntarVersoes(gravadas.data, comFetch.data),
    buscando: comFetch.isFetching,
    erro: comFetch.error ?? gravadas.error,
  };
}

export const emAberto = (v: VersaoListada[]) => v.filter((x) => !x.liberada);

const chavePrevistas = (repo: string) => ["previstas", repo] as const;

export const consultaPrevistas = (repo: string) => ({
  queryKey: chavePrevistas(repo),
  queryFn: () =>
    api<string[]>(Metodo.GET, `/api/repos/${encodeURIComponent(repo)}/versoes/previstas`),
});

// Avisadas por um sistema externo; acompanha como a gravada, sem git.
export function usePrevistas(repo: string, habilitado: boolean): string[] | undefined {
  return useQuery({
    ...consultaPrevistas(repo),
    enabled: habilitado,
    refetchInterval: INTERVALO_GRAVADAS_MS,
  }).data;
}

/** A prevista que já é versão some antes de a lista com fetch limpá-la no daemon. */
export function previstasPendentes(
  previstas: string[] | undefined,
  versoes: VersaoListada[] | undefined,
): string[] {
  const existentes = new Set(versoes?.map((v) => v.numero));
  return (previstas ?? []).filter((n) => !existentes.has(n));
}
