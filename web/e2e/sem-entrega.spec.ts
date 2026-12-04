import { RecursoApi, expect, rotaApi, test } from "./fixtures";
import { PapelVersao } from "./papeis";
import {
  Acao,
  abrir,
  acao,
  desmarcarSemEntrega,
  expandirChamado,
  fecharDialogo,
  marcarSemEntrega,
  motivoSemEntrega,
  vereditoVerde,
} from "./tela";

const MOTIVO = "resolvido em outro chamado";

interface Chamado {
  chamado: string;
  sem_entrega: string | null;
}

test("marcar sem entrega deixa a versão verde e desfazer tira a marca", async ({
  page,
  manifesto,
  request,
}) => {
  const { repo } = manifesto;
  const versao = manifesto.versoes[PapelVersao.SEM_ENTREGA];
  const chamado = manifesto.chamados[PapelVersao.SEM_ENTREGA];
  const marca = async (): Promise<string | null | undefined> => {
    const resposta = await request.get(rotaApi(repo, RecursoApi.CHAMADOS, versao));
    const chamados = (await resposta.json()) as Chamado[];
    return chamados.find((c) => c.chamado === chamado)?.sem_entrega;
  };
  await abrir(page, repo, versao);
  await expandirChamado(page, chamado);

  await marcarSemEntrega(page, chamado, MOTIVO);

  await expect(motivoSemEntrega(page, MOTIVO)).toBeVisible();
  expect(await marca()).toBe(MOTIVO);
  await acao(page, Acao.VERIFICAR).click();
  await expect(vereditoVerde(page)).toBeVisible();
  await fecharDialogo(page);

  await expandirChamado(page, chamado);
  await desmarcarSemEntrega(page);

  await expect(motivoSemEntrega(page, MOTIVO)).toBeHidden();
  expect(await marca()).toBeNull();
});
