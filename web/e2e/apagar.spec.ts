import { RecursoApi, expect, git, rotaApi, test, type Manifesto } from "./fixtures";
import { PapelVersao } from "./papeis";
import {
  Acao,
  abrir,
  abrirApagar,
  acao,
  atualizarLote,
  avisoBloqueio,
  avisoBranchPublicada,
  avisoPickDescartado,
  commitQueSePerde,
  confirmarApagar,
  digitarNumeroParaApagar,
  tituloDaVersao,
  tituloDoRepo,
  versaoNaLista,
} from "./tela";

/** As branches da versão, no clone (heads e rastreamento) e no `origin`. */
const branches = (manifesto: Manifesto, versao: string): string =>
  [
    git(manifesto, manifesto.clone, "for-each-ref", "--format=%(refname)"),
    git(manifesto, manifesto.clone, "ls-remote", "--heads", "origin"),
  ]
    .join("\n")
    .split("\n")
    .filter((linha) => linha.endsWith(`/${versao}`))
    .join("\n");

test("apagar mostra o que se perde, exige o número e some com a versão", async ({
  page,
  manifesto,
}) => {
  const { repo } = manifesto;
  const versao = manifesto.versoes[PapelVersao.ORFAO];
  expect(branches(manifesto, versao)).not.toBe("");
  await abrir(page, repo, versao);
  await abrirApagar(page, repo, versao);
  await expect(avisoBranchPublicada(page, repo, versao)).toBeVisible();
  await expect(
    commitQueSePerde(page, repo, versao, manifesto.assunto_orfao),
  ).toBeVisible();
  await expect(confirmarApagar(page, repo, versao)).toBeDisabled();
  await digitarNumeroParaApagar(page, repo, versao, versao);
  await confirmarApagar(page, repo, versao).click();

  await expect(tituloDoRepo(page, repo)).toBeVisible();
  await expect(
    versaoNaLista(page, manifesto.versoes[PapelVersao.VERDE]),
  ).toBeVisible();
  await expect(versaoNaLista(page, versao)).toBeHidden();
  expect(branches(manifesto, versao)).toBe("");
});

test("apagar com a atualização bloqueada descarta o cherry-pick", async ({
  page,
  manifesto,
  request,
}) => {
  const { repo } = manifesto;
  const versao = manifesto.versoes[PapelVersao.CONFLITO];
  await abrir(page, repo, versao);
  await atualizarLote(page, versao);
  await expect(avisoBloqueio(page)).toBeVisible();
  await abrirApagar(page, repo, versao);
  await expect(avisoPickDescartado(page, repo, versao)).toBeVisible();
  await digitarNumeroParaApagar(page, repo, versao, versao);
  await confirmarApagar(page, repo, versao).click();

  await expect(tituloDoRepo(page, repo)).toBeVisible();
  expect(branches(manifesto, versao)).toBe("");
  expect(git(manifesto, manifesto.clone, "worktree", "list")).not.toContain(versao);
  const pendencias = await request.get(rotaApi(repo, RecursoApi.PENDENCIAS));
  expect(await pendencias.json()).toEqual([]);
});

test("versão liberada não oferece apagar", async ({ page, manifesto }) => {
  await abrir(page, manifesto.repo, manifesto.versoes[PapelVersao.LIBERADA]);
  await expect(tituloDaVersao(page)).toBeVisible();
  await expect(acao(page, Acao.AUDITAR)).toBeVisible();
  await expect(acao(page, Acao.APAGAR)).toBeHidden();
});
