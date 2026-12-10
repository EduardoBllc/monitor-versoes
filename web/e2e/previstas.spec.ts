import { expect, segurarTrava, test } from "./fixtures";
import {
  abrir,
  criarDaPrevista,
  criarEPublicar,
  motivoTravaNaPrevista,
  numeroDaNovaVersao,
  preverVersao,
  previstaNaLista,
  tituloDaVersao,
  versaoNoRepo,
} from "./tela";

test("a prevista aparece na home e no repo, e o Criar da home abre o modal com o número", async ({
  page,
  manifesto,
}) => {
  await preverVersao(page, manifesto.repo, manifesto.versao_nova);
  await page.goto("/");
  await expect(previstaNaLista(page, manifesto.versao_nova)).toBeVisible();
  await criarDaPrevista(page, manifesto.versao_nova).click();
  await expect(numeroDaNovaVersao(page)).toHaveValue(manifesto.versao_nova);
  await abrir(page, manifesto.repo);
  await expect(previstaNaLista(page, manifesto.versao_nova)).toBeVisible();
});

test("criar a prevista abre o modal com o número e tira ela da lista", async ({
  page,
  manifesto,
}) => {
  await preverVersao(page, manifesto.repo, manifesto.versao_nova);
  await abrir(page, manifesto.repo);
  await criarDaPrevista(page, manifesto.versao_nova).click();
  await expect(numeroDaNovaVersao(page)).toHaveValue(manifesto.versao_nova);
  await criarEPublicar(page).click();
  await tituloDaVersao(page).filter({ hasText: manifesto.versao_nova }).waitFor();
  await expect(await versaoNoRepo(page, manifesto.repo, manifesto.versao_nova)).toBeVisible();
  await expect(previstaNaLista(page, manifesto.versao_nova)).toBeHidden();
});

test("Criar da prevista fica barrado na atualização do monitor-versoes", async ({
  page,
  manifesto,
  raiz,
}) => {
  await preverVersao(page, manifesto.repo, manifesto.versao_nova);
  const trava = await segurarTrava(manifesto, raiz, { reinstalacao: true });
  try {
    await abrir(page, manifesto.repo);
    await expect(criarDaPrevista(page, manifesto.versao_nova)).toBeDisabled();
    await expect(await motivoTravaNaPrevista(page, manifesto.versao_nova)).toBeVisible();
  } finally {
    await trava.soltar();
  }
});
