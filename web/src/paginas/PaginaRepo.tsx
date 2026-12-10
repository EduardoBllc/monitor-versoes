import { Accordion, Alert, Button, Group, Loader, Stack, Text, Title, Tooltip } from "@mantine/core";
import { useQuery } from "@tanstack/react-query";
import { useState, type JSX } from "react";
import { consultaRepos } from "../api/cliente";
import { TRAVA_MOTOR, useTravaMotor } from "../atualizacaoMotor";
import {
  ListaVersoes,
  TEXTO_INDISPONIVEL,
  TEXTO_NENHUMA_GRAVADA,
} from "../componentes/LinhaVersao";
import { ListaInscricoes } from "../componentes/ListaInscricoes";
import { ListaPrevistas } from "../componentes/ListaPrevistas";
import { ModalCriar } from "../componentes/ModalCriar";
import { estaRodando } from "../execucoes";
import { useOperacoes } from "../operacoes/OperacoesProvider";
import { plural } from "../plural";
import { emAberto, useVersoes } from "../versoes";

const LARGURA_MAXIMA = 900;
const ITEM_LIBERADAS = "liberadas";

export function PaginaRepo({ repo }: { repo: string }): JSX.Element {
  const operacoes = useOperacoes();
  const [criando, setCriando] = useState(false);
  const [numeroInicial, setNumeroInicial] = useState("");
  const abrirCriacao = (numero: string) => {
    setNumeroInicial(numero);
    setCriando(true);
  };
  const repos = useQuery(consultaRepos);
  const caminho = repos.data?.find((r) => r.nome === repo)?.caminho;
  // Repo fora da configuração (caminho undefined) consulta mesmo assim: a API responde o erro.
  const { versoes, buscando, erro } = useVersoes(
    repo,
    repos.data !== undefined && caminho !== null,
  );
  const travaMotor = useTravaMotor();
  const ocupado = estaRodando(operacoes.execucoes, repo) || travaMotor;
  const bloqueadas = operacoes.bloqueadas(repo);
  const abertas = versoes === undefined ? [] : emAberto(versoes);
  const liberadas = versoes?.filter((v) => v.liberada) ?? [];

  return (
    <Stack gap="md" maw={LARGURA_MAXIMA}>
      <Group justify="space-between">
        <Group gap="sm">
          <Title order={2}>{repo}</Title>
          {buscando && <Loader size="xs" />}
        </Group>
        {/* Botão desabilitado não recebe o hover: o tooltip fica no invólucro. */}
        <Tooltip label={TRAVA_MOTOR} disabled={!travaMotor}>
          <span>
            <Button
              disabled={ocupado || caminho == null}
              onClick={() => abrirCriacao("")}
            >
              Nova versão
            </Button>
          </span>
        </Tooltip>
      </Group>
      {caminho === null && (
        <Text c="dimmed">{TEXTO_INDISPONIVEL}</Text>
      )}
      {erro && <Alert color="red">{erro.message}</Alert>}
      {versoes?.length === 0 && caminho !== null && (
        <Text c="dimmed">{TEXTO_NENHUMA_GRAVADA}</Text>
      )}
      {caminho != null && (
        <ListaPrevistas
          repo={repo}
          versoes={versoes}
          desabilitado={ocupado}
          aoCriar={abrirCriacao}
        />
      )}
      <ListaVersoes repo={repo} versoes={abertas} bloqueadas={bloqueadas} />
      {liberadas.length > 0 && (
        <Accordion variant="contained">
          <Accordion.Item value={ITEM_LIBERADAS}>
            <Accordion.Control>{plural(liberadas.length, "versão liberada", "versões liberadas")}</Accordion.Control>
            <Accordion.Panel>
              <ListaVersoes repo={repo} versoes={liberadas} bloqueadas={bloqueadas} />
            </Accordion.Panel>
          </Accordion.Item>
        </Accordion>
      )}
      <ListaInscricoes repo={repo} />
      <ModalCriar
        repo={repo}
        existentes={versoes?.map((v) => v.numero) ?? []}
        aberto={criando}
        numeroInicial={numeroInicial}
        aoFechar={() => setCriando(false)}
        aoCriar={(numero) => operacoes.criar(repo, numero)}
      />
    </Stack>
  );
}
