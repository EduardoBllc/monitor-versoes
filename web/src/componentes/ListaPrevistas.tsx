import { Box, Button, Group, Paper, Stack, Text, Tooltip } from "@mantine/core";
import type { JSX } from "react";
import type { VersaoListada } from "../api/tipos";
import { TRAVA_MOTOR, useTravaMotor } from "../atualizacaoMotor";
import { FONTE_MONO } from "../tema";
import { previstasPendentes, usePrevistas } from "../versoes";
import { LARGURA_NUMERO, TAMANHO_PONTO } from "./LinhaVersao";

/** As versões que um sistema externo avisou e ainda não têm branch: só dá para criá-las. */
export function ListaPrevistas({
  repo,
  versoes,
  desabilitado,
  aoCriar,
}: {
  repo: string;
  versoes: VersaoListada[] | undefined;
  desabilitado: boolean;
  aoCriar: (numero: string) => void;
}): JSX.Element | null {
  const pendentes = previstasPendentes(usePrevistas(repo, true), versoes);
  const travaMotor = useTravaMotor();
  if (pendentes.length === 0) return null;
  return (
    <Stack component="ul" gap={0} p={0} m={0} style={{ listStyle: "none" }}>
      {pendentes.map((numero) => (
        <Paper component="li" key={numero} px="md" py="xs" radius={0} aria-label={numero}>
          <Group gap="sm" wrap="nowrap">
            <Box
              w={TAMANHO_PONTO}
              h={TAMANHO_PONTO}
              style={{
                borderRadius: "50%",
                border: "1px dashed var(--mantine-color-gray-6)",
                flexShrink: 0,
              }}
            />
            <Text ff={FONTE_MONO} fw={600} w={LARGURA_NUMERO}>
              {numero}
            </Text>
            <Text size="sm" c="dimmed" flex={1}>
              prevista
            </Text>
            {/* Botão desabilitado não recebe o hover: o tooltip fica no invólucro. */}
            <Tooltip label={TRAVA_MOTOR} disabled={!travaMotor}>
              <span>
                <Button size="xs" disabled={desabilitado} onClick={() => aoCriar(numero)}>
                  Criar
                </Button>
              </span>
            </Tooltip>
          </Group>
        </Paper>
      ))}
    </Stack>
  );
}
