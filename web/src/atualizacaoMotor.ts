import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { Metodo, api } from "./api/cliente";
import { FaseAtualizacaoMotor } from "./api/enums";
import type { VistaAtualizacao } from "./api/tipos";
import { notificarErro } from "./componentes/notificar";
import { CHAVE_INSTALACAO } from "./instalacao";

// Sem daemon reiniciado respondendo nesse prazo, a web desiste e mostra o comando.
export const PRAZO_VOLTA_MS = 5 * 60 * 1000;
const INTERVALO_ATIVA_MS = 2000;
const INTERVALO_OCIOSA_MS = 30_000;
export const TRAVA_MOTOR = "atualização do monitor-versoes agendada ou em curso";

const CHAVE_ATUALIZACAO_MOTOR = ["atualizacao-motor"];
const ROTA = "/api/atualizacao";

// Sem intervalo: quem consulta de tempos em tempos é o cabeçalho (`useAtualizacaoMotor`).
export const consultaAtualizacaoMotor = {
  queryKey: CHAVE_ATUALIZACAO_MOTOR,
  queryFn: () => api<VistaAtualizacao>(Metodo.GET, ROTA),
};

const ativa = (v: VistaAtualizacao | undefined): boolean =>
  v !== undefined && v.estado !== FaseAtualizacaoMotor.NENHUMA;

/** Há atualização do monitor-versoes agendada ou em curso: as operações nos repos ficam barradas. */
export const useTravaMotor = (): boolean => ativa(useQuery(consultaAtualizacaoMotor).data);

export enum Reacao {
  NENHUMA,
  RECARREGAR,
  RELER_INSTALACAO,
}

/** O que fazer quando chega uma vista nova, comparada à anterior. */
export function reacao(
  antes: VistaAtualizacao | undefined,
  depois: VistaAtualizacao,
): Reacao {
  if (antes === undefined) return Reacao.NENHUMA;
  // Outro processo responde: o daemon reiniciou, talvez com a interface nova.
  if (depois.instancia !== antes.instancia) return Reacao.RECARREGAR;
  if (depois.resultado !== null && depois.resultado.id !== antes.resultado?.id)
    return Reacao.RELER_INSTALACAO;
  return Reacao.NENHUMA;
}

/**
 * Desde quando o daemon não responde com a atualização ativa; `null` respondendo.
 *
 * Conta também a agendada: o daemon pode reiniciar antes de a web ver o `em_curso`.
 */
export function falhaDesde(
  antes: number | null,
  erroEm: number | null,
  vista: VistaAtualizacao | undefined,
): number | null {
  if (erroEm === null) return null;
  return ativa(vista) ? (antes ?? erroEm) : antes;
}

export interface AtualizacaoMotor {
  vista: VistaAtualizacao | undefined;
  // Instante da primeira falha de rede com a atualização ativa; `null` respondendo.
  falhaDesde: number | null;
  agendar: () => void;
  cancelar: () => void;
  dispensar: () => void;
}

export function useAtualizacaoMotor(): AtualizacaoMotor {
  const cliente = useQueryClient();
  const consulta = useQuery({
    ...consultaAtualizacaoMotor,
    refetchInterval: (q) =>
      ativa(q.state.data) ? INTERVALO_ATIVA_MS : INTERVALO_OCIOSA_MS,
  });
  const vista = consulta.data;

  // Ref, não state: o efeito duplo do StrictMode compara a vista com ela mesma.
  const anterior = useRef<VistaAtualizacao | undefined>(undefined);
  useEffect(() => {
    if (vista === undefined) return;
    const r = reacao(anterior.current, vista);
    anterior.current = vista;
    if (r === Reacao.RECARREGAR) window.location.reload();
    if (r === Reacao.RELER_INSTALACAO)
      void cliente.invalidateQueries({ queryKey: CHAVE_INSTALACAO });
  }, [vista, cliente]);

  // Com retry desligado, cada consulta que falha muda o `errorUpdatedAt` e redesenha o aviso.
  const [desde, setDesde] = useState<number | null>(null);
  const erroEm = consulta.isError ? consulta.errorUpdatedAt : null;
  useEffect(() => setDesde((f) => falhaDesde(f, erroEm, vista)), [erroEm, vista]);

  const reler = () => cliente.invalidateQueries({ queryKey: CHAVE_ATUALIZACAO_MOTOR });
  return {
    vista,
    falhaDesde: desde,
    agendar: () => api(Metodo.POST, ROTA).catch(notificarErro).finally(reler),
    cancelar: () => api(Metodo.DELETE, ROTA).catch(notificarErro).finally(reler),
    dispensar: () =>
      api(Metodo.DELETE, `${ROTA}/resultado`).catch(notificarErro).finally(reler),
  };
}
