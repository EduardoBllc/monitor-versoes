import { Button, Code, Group, Text } from "@mantine/core";
import type { ReactNode } from "react";
import { EstadoAtualizacaoMotor, FaseAtualizacaoMotor } from "../api/enums";
import type { NovidadeVista, ResultadoAtualizacaoMotor } from "../api/tipos";
import { PRAZO_VOLTA_MS, type AtualizacaoMotor } from "../atualizacaoMotor";

const LARGURA_TEXTO = 360;

function rotulo(r: ResultadoAtualizacaoMotor): { texto: string; cor: string } {
  switch (r.estado) {
    case EstadoAtualizacaoMotor.SUCESSO:
      return { texto: "Atualização concluída", cor: "green" };
    case EstadoAtualizacaoMotor.NADA_A_REINSTALAR:
      return { texto: "Nada a reinstalar", cor: "gray" };
    default:
      return { texto: "A atualização falhou", cor: "red" };
  }
}

// Uma linha só: o cabeçalho tem altura fixa; o detalhe vai no title.
function Linha({
  cor,
  title,
  acao,
  children,
}: {
  cor: string;
  title?: string;
  acao?: { rotulo: string; aoClicar: () => void; nome?: string };
  children: ReactNode;
}) {
  return (
    <Group gap="xs" wrap="nowrap">
      {/* Só o detalhe longo se corta: ele inteiro fica no title. */}
      <Text
        size="xs"
        c={cor}
        title={title}
        truncate={title !== undefined}
        maw={title === undefined ? undefined : LARGURA_TEXTO}
      >
        {children}
      </Text>
      {acao && (
        <Button
          size="compact-xs"
          variant="light"
          color={cor}
          aria-label={acao.nome}
          onClick={acao.aoClicar}
        >
          {acao.rotulo}
        </Button>
      )}
    </Group>
  );
}

export function AvisoVersao({
  novidades,
  motor,
}: {
  novidades: NovidadeVista[];
  motor: AtualizacaoMotor;
}) {
  const { vista, falhaDesde } = motor;
  const [primeira, ...resto] = novidades;
  // O resto fica no title do "+N".
  const comando = primeira && (
    <>
      <Code>{primeira.comando}</Code>
      {resto.length > 0 && (
        <Text span inherit title={resto.map((n) => `${n.texto} ${n.comando}`).join("\n")}>
          {` +${resto.length}`}
        </Text>
      )}
    </>
  );
  if (falhaDesde !== null && Date.now() - falhaDesde >= PRAZO_VOLTA_MS)
    return <Linha cor="red">O daemon não voltou; rode {comando}</Linha>;
  if (vista?.estado === FaseAtualizacaoMotor.EM_CURSO)
    return <Linha cor="orange">Atualizando…</Linha>;
  if (vista?.estado === FaseAtualizacaoMotor.AGENDADA) {
    const aguardando =
      vista.aguardando.length > 0 ? ` — aguardando: ${vista.aguardando.join(", ")}` : "";
    return (
      <Linha
        cor="orange"
        title={aguardando || undefined}
        // Sem id, quem agendou foi outro processo: daqui não se cancela.
        acao={vista.id === null ? undefined : { rotulo: "Cancelar", aoClicar: motor.cancelar }}
      >
        Atualização agendada{aguardando}
      </Linha>
    );
  }
  if (vista?.resultado) {
    const { texto, cor } = rotulo(vista.resultado);
    const motivo = vista.resultado.mensagem.trim().split("\n").at(-1);
    return (
      <Linha
        cor={cor}
        title={vista.resultado.mensagem}
        acao={{ rotulo: "Dispensar", aoClicar: motor.dispensar }}
      >
        {motivo ? `${texto}: ${motivo}` : texto}
      </Linha>
    );
  }
  if (primeira === undefined) return null;
  return (
    <Linha
      cor="orange"
      acao={
        vista?.pode_agendar
          ? // Nome próprio: "Atualizar" é também a ação da versão, na mesma tela.
            { rotulo: "Atualizar", aoClicar: motor.agendar, nome: "Atualizar o monitor-versoes" }
          : undefined
      }
    >
      {primeira.texto} {comando}
    </Linha>
  );
}
