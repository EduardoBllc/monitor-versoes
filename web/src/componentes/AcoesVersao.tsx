import { Button, Group, Tooltip } from "@mantine/core";
import type { JSX } from "react";
import { FaseAtualizacao } from "../atualizacao";
import { TRAVA_MOTOR } from "../atualizacaoMotor";

const SEM_CHECKOUT = "checkout local não encontrado";

export interface PropsAcoesVersao {
  fase: FaseAtualizacao;
  liberada: boolean;
  disponivel: boolean;
  ocupado: boolean;
  travaMotor: boolean;
  // Só experiência de uso: quem decide o continuar é o motor.
  continuarBarrado: boolean;
  aoVerificar: (auditar: boolean) => void;
  aoAtualizar: () => void;
  aoContinuar: () => void;
  aoAbortar: () => void;
  aoOrfaos: () => void;
  aoApagar: () => void;
}

export function AcoesVersao(p: PropsAcoesVersao): JSX.Element {
  // Órfãos não toma o lock do repo: a atualização do monitor-versoes não o barra.
  const semOrfaos = p.ocupado || !p.disponivel;
  const ocupado = p.ocupado || p.travaMotor;
  const semAcao = semOrfaos || p.travaMotor;
  const motivo = !p.disponivel ? SEM_CHECKOUT : p.travaMotor ? TRAVA_MOTOR : null;
  const vazia = p.fase === FaseAtualizacao.VAZIA;
  const pendente = vazia || p.fase === FaseAtualizacao.BLOQUEADA;
  const aplicando =
    p.fase === FaseAtualizacao.PREVIA || p.fase === FaseAtualizacao.APLICANDO;
  return (
    <Group gap="xs">
      <Tooltip label={motivo} disabled={motivo === null}>
        <Group gap="xs">
          <Button disabled={semAcao} onClick={() => p.aoVerificar(false)}>
            Verificar
          </Button>
          {p.liberada && (
            <Button
              variant="light"
              disabled={semAcao}
              onClick={() => p.aoVerificar(true)}
            >
              Auditar tag agora
            </Button>
          )}
          {pendente ? (
            <>
              <Button
                color={vazia ? "yellow" : "red"}
                disabled={ocupado || p.continuarBarrado}
                onClick={p.aoContinuar}
              >
                {vazia ? "Registrar vazio" : "Continuar"}
              </Button>
              <Button
                variant="light"
                color="red"
                disabled={ocupado}
                onClick={p.aoAbortar}
              >
                Abortar
              </Button>
            </>
          ) : (
            <Button
              color="orange"
              disabled={semAcao || aplicando}
              onClick={p.aoAtualizar}
            >
              Atualizar
            </Button>
          )}
          <Button variant="light" disabled={semOrfaos} onClick={p.aoOrfaos}>
            Órfãos
          </Button>
          {!p.liberada && (
            <Button
              variant="subtle"
              color="red"
              disabled={semAcao}
              onClick={p.aoApagar}
            >
              Apagar versão
            </Button>
          )}
        </Group>
      </Tooltip>
    </Group>
  );
}
