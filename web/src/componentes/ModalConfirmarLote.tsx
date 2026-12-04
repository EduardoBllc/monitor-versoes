import { Button, Group, Modal, Stack, Text, Tooltip } from "@mantine/core";
import type { VersionStatus } from "../api/tipos";
import { TRAVA_MOTOR } from "../atualizacaoMotor";
import { Status } from "./Status";

export function ModalConfirmarLote({
  status,
  versao,
  travaMotor,
  aoConfirmar,
  aoCancelar,
}: {
  status: VersionStatus | null;
  versao: string;
  travaMotor: boolean;
  aoConfirmar: () => void;
  aoCancelar: () => void;
}) {
  return (
    <Modal
      opened={status !== null}
      onClose={aoCancelar}
      title={`Atualizar ${versao}`}
      size="xl"
    >
      {status && (
        <Stack>
          <Status status={status} auditado={false} />
          <Text size="sm" c="dimmed">
            {status.faltantes?.length} commits entram na branch {versao} e são
            publicados na origin.
          </Text>
          <Group justify="flex-end">
            <Button variant="default" onClick={aoCancelar}>
              Cancelar
            </Button>
            {/* Botão desabilitado não recebe o hover: o tooltip fica no invólucro. */}
            <Tooltip label={TRAVA_MOTOR} disabled={!travaMotor}>
              <span>
                <Button
                  color="orange"
                  data-autofocus
                  disabled={travaMotor}
                  onClick={aoConfirmar}
                >
                  Aplicar e publicar
                </Button>
              </span>
            </Tooltip>
          </Group>
        </Stack>
      )}
    </Modal>
  );
}
