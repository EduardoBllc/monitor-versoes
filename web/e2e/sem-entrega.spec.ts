import { RecursoApi, expect, rotaApi, test } from "./fixtures";
import { PapelVersao } from "./papeis";
import {
  abrir,
  desmarcarSemEntrega,
  expandirChamado,
  fecharDialogo,
  marcarSemEntrega,
  motivoSemEntrega,
  vereditoPendencias,
  vereditoVerde,
} from "./tela";

const MOTIVO = "resolvido em outro chamado";

interface Chamado {
  chamado: string;
  sem_entrega: string | null;
}

test("marcar sem entrega verifica e deixa a versão verde; desfazer tira a marca", async ({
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

  // A marca dispara a verificação: o veredito sai verde sem clicar em Verificar.
  await expect(vereditoVerde(page)).toBeVisible();
  await fecharDialogo(page);
  expect(await marca()).toBe(MOTIVO);
  await expandirChamado(page, chamado);
  await expect(motivoSemEntrega(page, MOTIVO)).toBeVisible();

  await desmarcarSemEntrega(page);

  await expect(vereditoPendencias(page)).toBeVisible();
  await fecharDialogo(page);
  expect(await marca()).toBeNull();
});
