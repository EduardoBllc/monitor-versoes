import { MantineProvider } from "@mantine/core";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  EstadoAtualizacaoMotor,
  FaseAtualizacaoMotor,
  GrupoPlugin,
  TipoOrigem,
} from "./api/enums";
import type {
  Instalacao,
  NovidadeVista,
  PluginInstalado,
  ResultadoAtualizacaoMotor,
  VistaAtualizacao,
} from "./api/tipos";
import {
  PRAZO_VOLTA_MS,
  Reacao,
  falhaDesde,
  reacao,
  type AtualizacaoMotor,
} from "./atualizacaoMotor";
import { AvisoVersao } from "./componentes/AvisoVersao";
import { Secao } from "./configSecoes";
import { pluginsDaSecao } from "./instalacao";

const novidade = (pacote: string, comando: string, texto: string): NovidadeVista => ({
  pacote,
  atual: "0.2.0",
  nova: "0.3.0",
  comando,
  texto,
});
const NOVIDADE_MOTOR = novidade(
  "monitor-versoes",
  "monitor-versoes atualizar-motor",
  "Versão 0.3.0 disponível (você tem 0.2.0):",
);
const NOVIDADE_A = novidade(
  "plugin-a",
  "monitor-versoes plugin atualizar plugin-a",
  "plugin-a: Versão 0.3.0 disponível (você tem 0.2.0):",
);
const NOVIDADE_B = novidade(
  "plugin-b",
  "monitor-versoes plugin atualizar plugin-b",
  "plugin-b: Versão 0.3.0 disponível (você tem 0.2.0):",
);

const plugin = (grupo: GrupoPlugin, pacote: string): PluginInstalado => ({
  grupo,
  nome: pacote,
  pacote,
  versao: "1.0.0",
  origem: { tipo: TipoOrigem.GIT, url: null, ref: null, commit: null },
});

const vista = (v: Partial<VistaAtualizacao> = {}): VistaAtualizacao => ({
  estado: FaseAtualizacaoMotor.NENHUMA,
  id: null,
  aguardando: [],
  pode_agendar: false,
  resultado: null,
  instancia: "a",
  ...v,
});
const resultado = (
  estado: EstadoAtualizacaoMotor,
  mensagem: string,
): ResultadoAtualizacaoMotor => ({
  id: "r1",
  estado,
  mensagem,
  inicio: "2026-01-01T00:00:00Z",
  fim: "2026-01-01T00:01:00Z",
  notificado: true,
  dispensado: false,
});
const nada = () => undefined;
const motor = (m: Partial<AtualizacaoMotor> = {}): AtualizacaoMotor => ({
  vista: undefined,
  falhaDesde: null,
  agendar: nada,
  cancelar: nada,
  dispensar: nada,
  ...m,
});

const aviso = (novidades: NovidadeVista[], m: AtualizacaoMotor = motor()) =>
  renderToStaticMarkup(
    <MantineProvider>
      <AvisoVersao novidades={novidades} motor={m} />
    </MantineProvider>,
  );
const botoes = (html: string): string[] =>
  [...html.matchAll(/<button[^]*?<\/button>/g)].map((b) => b[0].replace(/<[^>]+>/g, ""));

describe("AvisoVersao", () => {
  it("mostra a versão nova com o comando a rodar", () => {
    const html = aviso([NOVIDADE_MOTOR]);
    expect(html).toContain(NOVIDADE_MOTOR.texto);
    expect(html).toMatch(new RegExp(`<code[^>]*>${NOVIDADE_MOTOR.comando}</code>`));
  });

  it("com várias, mostra a primeira e o resto num +N com title", () => {
    const html = aviso([NOVIDADE_MOTOR, NOVIDADE_A, NOVIDADE_B]);
    expect(html).toContain(NOVIDADE_MOTOR.texto);
    const titulo = html.match(/title="([^"]*)"[^>]*> \+2</)?.[1];
    expect(titulo).toContain(`${NOVIDADE_A.texto} ${NOVIDADE_A.comando}`);
    expect(titulo).toContain(`${NOVIDADE_B.texto} ${NOVIDADE_B.comando}`);
    expect(html.match(/<code/g)).toHaveLength(1);
  });

  it("não mostra aviso sem versão nova", () => {
    expect(aviso([])).not.toContain(NOVIDADE_MOTOR.texto);
  });

  it("com o daemon gerido, a novidade ganha o Atualizar", () => {
    expect(botoes(aviso([NOVIDADE_MOTOR], motor({ vista: vista({ pode_agendar: true }) })))).toEqual(
      ["Atualizar"],
    );
    expect(botoes(aviso([NOVIDADE_MOTOR], motor({ vista: vista() })))).toEqual([]);
  });

  it("agendada mostra o que aguarda e o Cancelar", () => {
    const agendada = vista({
      estado: FaseAtualizacaoMotor.AGENDADA,
      id: "x",
      aguardando: ["repo-a", "inscrições"],
    });
    const html = aviso([NOVIDADE_MOTOR], motor({ vista: agendada }));
    expect(html).toContain("Atualização agendada — aguardando: repo-a, inscrições");
    expect(botoes(html)).toEqual(["Cancelar"]);
  });

  it("agendada por outro processo (sem id) não oferece o Cancelar", () => {
    const html = aviso(
      [NOVIDADE_MOTOR],
      motor({ vista: vista({ estado: FaseAtualizacaoMotor.AGENDADA }) }),
    );
    expect(html).toContain("Atualização agendada");
    expect(botoes(html)).toEqual([]);
  });

  it("em curso mostra Atualizando… sem ação", () => {
    const html = aviso(
      [NOVIDADE_MOTOR],
      motor({ vista: vista({ estado: FaseAtualizacaoMotor.EM_CURSO }) }),
    );
    expect(html).toContain("Atualizando…");
    expect(botoes(html)).toEqual([]);
  });

  describe("sem resposta depois de em curso", () => {
    const AGORA = Date.parse("2026-01-01T12:00:00Z");
    afterEach(() => vi.useRealTimers());
    const emCurso = (falhaDesde: number) =>
      aviso(
        [NOVIDADE_MOTOR],
        motor({ vista: vista({ estado: FaseAtualizacaoMotor.EM_CURSO }), falhaDesde }),
      );

    it("dentro do prazo segue Atualizando…", () => {
      vi.useFakeTimers();
      vi.setSystemTime(AGORA);
      expect(emCurso(AGORA - PRAZO_VOLTA_MS + 1)).toContain("Atualizando…");
    });

    it("no prazo diz que o daemon não voltou e mostra o comando", () => {
      vi.useFakeTimers();
      vi.setSystemTime(AGORA);
      const html = emCurso(AGORA - PRAZO_VOLTA_MS);
      expect(html).toContain("O daemon não voltou");
      expect(html).toMatch(new RegExp(`<code[^>]*>${NOVIDADE_MOTOR.comando}</code>`));
    });
  });

  it("o resultado aparece com Dispensar mesmo sem novidade", () => {
    const r = resultado(EstadoAtualizacaoMotor.FALHA, "uv: erro\nuv não encontrado");
    const html = aviso([], motor({ vista: vista({ resultado: r }) }));
    expect(html).toContain("A atualização falhou: uv não encontrado");
    expect(html).toContain('title="uv: erro\nuv não encontrado"');
    expect(botoes(html)).toEqual(["Dispensar"]);
  });
});

describe("reacao", () => {
  it("instância nova recarrega a página", () => {
    expect(reacao(vista(), vista({ instancia: "b" }))).toBe(Reacao.RECARREGAR);
  });

  it("resultado novo relê a instalação", () => {
    const r = resultado(EstadoAtualizacaoMotor.NADA_A_REINSTALAR, "já em dia");
    expect(reacao(vista(), vista({ resultado: r }))).toBe(Reacao.RELER_INSTALACAO);
    expect(reacao(vista({ resultado: r }), vista({ resultado: r }))).toBe(Reacao.NENHUMA);
  });

  it("a primeira vista não reage", () => {
    expect(reacao(undefined, vista({ instancia: "b" }))).toBe(Reacao.NENHUMA);
  });
});

describe("falhaDesde", () => {
  const ERRO_EM = 1000;

  it.each([FaseAtualizacaoMotor.AGENDADA, FaseAtualizacaoMotor.EM_CURSO])(
    "com a atualização %s, a primeira falha começa a contar e as seguintes não a movem",
    (estado) => {
      const v = vista({ estado });
      expect(falhaDesde(null, ERRO_EM, v)).toBe(ERRO_EM);
      expect(falhaDesde(ERRO_EM, ERRO_EM + 2000, v)).toBe(ERRO_EM);
    },
  );

  it("sem atualização ativa a falha não conta", () => {
    expect(falhaDesde(null, ERRO_EM, vista())).toBeNull();
  });

  it("a resposta zera a contagem", () => {
    expect(falhaDesde(ERRO_EM, null, vista({ estado: FaseAtualizacaoMotor.EM_CURSO }))).toBeNull();
  });
});

describe("pluginsDaSecao", () => {
  const prs = plugin(GrupoPlugin.PRS, "plugin-prs");
  const tarefas = plugin(GrupoPlugin.TAREFAS, "plugin-tarefas");
  const instalacao: Instalacao = {
    plugins: [prs, tarefas],
    novidades: [{ ...NOVIDADE_A, pacote: prs.pacote, nova: "1.1.0" }],
  };

  it("a seção Fonte de PR lista os plugins do grupo prs com a versão nova", () => {
    expect(pluginsDaSecao(instalacao, Secao.PRS)).toEqual([
      { plugin: prs, nova: "1.1.0" },
    ]);
  });

  it("plugin em dia vem sem versão nova", () => {
    expect(pluginsDaSecao(instalacao, Secao.TAREFAS)).toEqual([
      { plugin: tarefas, nova: null },
    ]);
  });

  it("plugin embutido não repete a versão nova do motor", () => {
    const embutido: PluginInstalado = {
      ...plugin(GrupoPlugin.PRS, NOVIDADE_MOTOR.pacote),
      origem: { tipo: TipoOrigem.EMBUTIDO, url: null, ref: null, commit: null },
    };
    const comMotor: Instalacao = { plugins: [embutido], novidades: [NOVIDADE_MOTOR] };
    expect(pluginsDaSecao(comMotor, Secao.PRS)).toEqual([
      { plugin: embutido, nova: null },
    ]);
  });
});
