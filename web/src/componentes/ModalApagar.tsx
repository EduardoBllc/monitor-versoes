import {
  Button,
  Code,
  Group,
  Loader,
  Modal,
  ScrollArea,
  Stack,
  Table,
  Text,
  TextInput,
  Tooltip,
} from "@mantine/core";
import { useQuery } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Metodo, api } from "../api/cliente";
import type { PreviaApagar, TipsDaBranch } from "../api/tipos";
import { TRAVA_MOTOR } from "../atualizacaoMotor";
import { plural } from "../plural";

const ALTURA_COMMITS = 220;
const HASH_CURTO = 8;

interface Props {
  repo: string;
  versao: string;
  travaMotor: boolean;
  aoConfirmar: (tips: TipsDaBranch) => void;
  aoFechar: () => void;
}

export function ModalApagar({ aberto, ...p }: Props & { aberto: boolean }) {
  return (
    <Modal
      opened={aberto}
      onClose={p.aoFechar}
      title={`Apagar ${p.versao} de ${p.repo}`}
      size="lg"
    >
      {/* Desmonta ao fechar: cada abertura lê a prévia de novo. */}
      <Conteudo {...p} />
    </Modal>
  );
}

function Conteudo({ repo, versao, travaMotor, aoConfirmar, aoFechar }: Props) {
  const [digitado, setDigitado] = useState("");
  const previa = useQuery({
    queryKey: ["apagar", repo, versao],
    queryFn: () =>
      api<PreviaApagar>(
        Metodo.GET,
        `/api/repos/${encodeURIComponent(repo)}/versoes/${encodeURIComponent(versao)}/apagar`,
      ),
    gcTime: 0,
    // O que se confirma é o que está na tela: nada de reler por baixo.
    staleTime: Infinity,
  });
  if (previa.isLoading) return <Loader mx="auto" display="block" />;
  if (previa.error) return <Text c="red">{previa.error.message}</Text>;
  if (previa.data === undefined) return null;

  const p = previa.data;
  const proprios = p.proprios ?? [];
  const barrado = travaMotor || (p.exige_numero && digitado.trim() !== versao);
  const confirmar = (e: FormEvent) => {
    e.preventDefault();
    if (!barrado) aoConfirmar(p.tips);
  };
  return (
    <form onSubmit={confirmar}>
      <Stack>
        <Text>
          Apaga a branch do origin e do clone, a worktree e o que o monitor-versoes
          guarda desta versão. Não dá para desfazer.
        </Text>
        <Table variant="vertical">
          <Table.Tbody>
            <Table.Tr>
              <Table.Th>Branch no origin</Table.Th>
              <Table.Td>{p.tips.remoto ? "sim, publicada" : "não"}</Table.Td>
            </Table.Tr>
            {p.pick_aberto ? (
              <Table.Tr>
                <Table.Th>Cherry-pick aberto</Table.Th>
                <Table.Td>será descartado</Table.Td>
              </Table.Tr>
            ) : (
              p.alteracoes_pendentes && (
                <Table.Tr>
                  <Table.Th>Alterações não commitadas</Table.Th>
                  <Table.Td>serão descartadas</Table.Td>
                </Table.Tr>
              )
            )}
            <Table.Tr>
              <Table.Th>Só existem nesta versão</Table.Th>
              <Table.Td>
                {proprios.length === 0
                  ? "nenhum commit"
                  : plural(proprios.length, "commit", "commits")}
              </Table.Td>
            </Table.Tr>
          </Table.Tbody>
        </Table>
        {proprios.length > 0 && (
          <ScrollArea.Autosize mah={ALTURA_COMMITS}>
            <Stack gap={4}>
              {proprios.map((c) => (
                <Text key={c.hash_origem} size="sm">
                  <Code>{c.hash_origem?.slice(0, HASH_CURTO)}</Code>{" "}
                  {c.msg?.split("\n")[0]}
                </Text>
              ))}
            </Stack>
          </ScrollArea.Autosize>
        )}
        {p.exige_numero && (
          <TextInput
            label={`Digite ${versao} para confirmar`}
            data-autofocus
            autoComplete="off"
            value={digitado}
            onChange={(e) => setDigitado(e.currentTarget.value)}
          />
        )}
        <Group justify="flex-end">
          <Button variant="default" onClick={aoFechar}>
            Cancelar
          </Button>
          {/* Botão desabilitado não recebe o hover: o tooltip fica no invólucro. */}
          <Tooltip label={TRAVA_MOTOR} disabled={!travaMotor}>
            <span>
              <Button type="submit" color="red" disabled={barrado}>
                Apagar versão
              </Button>
            </span>
          </Tooltip>
        </Group>
      </Stack>
    </form>
  );
}
