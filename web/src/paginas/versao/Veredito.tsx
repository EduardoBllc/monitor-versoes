import { Alert, Group, Skeleton, Stack, Text } from "@mantine/core";
import type { JSX } from "react";
import type { VerificacaoGravada } from "../../api/tipos";
import { alertaAmbiguas, alertaDivergente } from "../../componentes/Status";
import { plural } from "../../plural";
import { INTERVALO_RELOGIO_MS, ha, useAgora } from "../../tempo";

const ALTURA_CARREGANDO = 24;

const n = (lista?: unknown[]): number => lista?.length ?? 0;

export function Veredito({
  gravada,
  erro,
}: {
  gravada: VerificacaoGravada | null | undefined;
  erro: Error | null;
}): JSX.Element {
  const agora = useAgora(INTERVALO_RELOGIO_MS);
  if (erro) return <Alert color="red">{erro.message}</Alert>;
  if (gravada === undefined) return <Skeleton height={ALTURA_CARREGANDO} />;
  if (gravada === null)
    return (
      <Text c="dimmed" size="sm">
        não verificada
      </Text>
    );
  const s = gravada.status;
  const cor = s.verde ? "green" : "yellow";
  const avisos = [alertaAmbiguas(s), alertaDivergente(s)].filter(
    (a): a is string => a !== null,
  );
  // Conflitos e suspeitos detalham os faltantes: não derrubam o verde sozinhos.
  const detalhes = [
    n(s.conflitantes) ? plural(n(s.conflitantes), "conflito", "conflitos") : "",
    n(s.suspeitos_conteudo)
      ? plural(n(s.suspeitos_conteudo), "suspeito", "suspeitos")
      : "",
  ].filter(Boolean);
  return (
    <Stack gap="xs">
      {s.liberada_em != null && (
        <Alert color="cyan" title="Snapshot congelado — não recalculado">
          Liberada em {new Date(s.liberada_em).toLocaleString()}
        </Alert>
      )}
      <Group gap="xs" wrap="wrap">
        <Text c={cor} aria-hidden>
          ●
        </Text>
        <Text fw={700} c={cor}>
          {s.verde ? "VERDE" : "Pendências encontradas"}
        </Text>
        {/* Só o que derruba o verde, na ordem de `reconciliar`. */}
        <Text c="dimmed" size="sm">
          escopo +{n(s.tasks_novas)} −{n(s.tasks_removidas)} ·{" "}
          {plural(n(s.faltantes), "faltante", "faltantes")} ·{" "}
          {n(s.tasks_sem_commits)} sem commits ·{" "}
          {plural(n(s.tasks_ambiguas), "ambíguo", "ambíguos")} ·{" "}
          {s.estado_integro ? "estado íntegro" : "estado divergente"} ·
          verificada {ha(gravada.verificado_em, agora)}
        </Text>
      </Group>
      {detalhes.length > 0 && (
        <Text c="dimmed" size="xs" fs="italic">
          informativo — dos faltantes: {detalhes.join(" · ")}
        </Text>
      )}
      {avisos.length > 0 && (
        <Alert color="yellow">
          {avisos.map((a) => (
            <div key={a}>{a}</div>
          ))}
        </Alert>
      )}
    </Stack>
  );
}
