import { expect, segurarTrava, test } from "./fixtures";
import { PapelVersao } from "./papeis";
import {
  Acao,
  abrir,
  acao,
  avisoAtualizandoMotor,
  avisoRepoOcupado,
  motivoTravaMotor,
  vereditoVerde,
} from "./tela";

test("operação concorrente é recusada e a tela segue usável", async ({
  page,
  manifesto,
  raiz,
}) => {
  await abrir(page, manifesto.repo, manifesto.versoes[PapelVersao.VERDE]);
  const trava = await segurarTrava(manifesto, raiz);
  try {
    await acao(page, Acao.VERIFICAR).click();
    await expect(avisoRepoOcupado(page)).toBeVisible();
    await expect(vereditoVerde(page)).toBeHidden();
  } finally {
    await trava.soltar();
  }
  await acao(page, Acao.VERIFICAR).click();
  await expect(vereditoVerde(page)).toBeVisible();
});

test("atualização do monitor-versoes em curso barra as ações até acabar", async ({
  page,
  manifesto,
  raiz,
}) => {
  // Trava antes de abrir: sem atualização, a web só volta a consultar em 30 s.
  const trava = await segurarTrava(manifesto, raiz, { reinstalacao: true });
  try {
    await abrir(page, manifesto.repo, manifesto.versoes[PapelVersao.VERDE]);
    await expect(avisoAtualizandoMotor(page)).toBeVisible();
    for (const a of [Acao.VERIFICAR, Acao.ATUALIZAR]) {
      await expect(acao(page, a)).toBeDisabled();
      await expect(await motivoTravaMotor(page, a)).toBeVisible();
    }
    // Leitura segue liberada: Órfãos não toma o lock do repo.
    await expect(acao(page, Acao.ORFAOS)).toBeEnabled();
  } finally {
    await trava.soltar();
  }
  await expect(acao(page, Acao.VERIFICAR)).toBeEnabled();
  await expect(acao(page, Acao.ATUALIZAR)).toBeEnabled();
  await expect(avisoAtualizandoMotor(page)).toBeHidden();
});
