from __future__ import annotations

import contextlib
import logging
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import ClassVar

from rich import box
from rich.console import Group, RenderableType
from rich.panel import Panel
from rich.progress_bar import ProgressBar as BarraRich
from rich.table import Table
from rich.text import Text
from textual import work
from textual.app import App, ComposeResult
from textual.binding import BindingType
from textual.containers import Container, Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.visual import VisualType
from textual.widget import Widget
from textual.widgets import (
    Button,
    Checkbox,
    Footer,
    Header,
    Input,
    OptionList,
    Select,
    Static,
)
from textual.widgets.option_list import Option

from motor.config import SECAO_REPOS
from motor.config_edicao import ler_para_edicao
from motor.domain.commits import agrupar_por_chamado
from motor.domain.types import CommitRef, TipsDaBranch, VersionStatus
from motor.engine.apagar import PreviaApagar
from motor.engine.atualizar import (
    AtualizarResult,
    AtualizarStatus,
)
from motor.engine.consultar import ChamadoConsultado
from motor.engine.orfaos import OrfaoDaVersao, linha_do_orfao
from motor.engine.sem_entrega import ChamadoSemCommits, linha_sem_commits
from motor.errors import ErroDeEntrada, MotorError, formatar_com_notas
from motor.inscricoes import (
    INTERVALO_PADRAO,
    Inscricao,
    caminho_arquivo,
    carregar,
    formatar_intervalo,
    inscrever,
    parse_intervalo,
    remover,
)
from motor.novidades import linha_aviso, novidades_para_exibir
from motor.operacoes import (
    AbortRunner,
    ApagarRunner,
    CriarRunner,
    DesmarcarSemEntregaRunner,
    JulgarRunner,
    MarcarSemEntregaRunner,
    OrfaosRunner,
    PreviaApagarRunner,
    RepoOption,
    Runners,
    SemEntregaRunner,
    UpdateRunner,
    VersionOption,
    avaliar_numero,
    resumo_da_previa,
    runners_com_progresso,
    travar_repo,
    versionamento_do_repo,
)
from motor.progresso import Progresso, SlotProgresso
from motor.services.versionamento import Versionamento
from motor.trava import exigir_sem_atualizacao
from motor.tui_config import ConfigModal


class ResultadoModal(ModalScreen[None]):
    """Resultado de verificar/atualizar por cima da lista de chamados.

    A lista continua montada embaixo: fechar o modal volta para ela em vez de
    exigir uma troca de versao para reconstrui-la.
    """

    BINDINGS: ClassVar[list[BindingType]] = [("escape,enter,q", "dismiss", "Fechar")]
    DEFAULT_CSS = """
    ResultadoModal { align: center middle; }
    ResultadoModal > VerticalScroll {
        width: 90%;
        height: 80%;
        padding: 1 2;
        border: round $primary;
        background: $surface;
    }
    """

    def __init__(self, conteudo: VisualType) -> None:
        super().__init__()
        self._conteudo = conteudo

    def compose(self) -> ComposeResult:
        with VerticalScroll() as caixa:
            caixa.border_subtitle = "esc para fechar"
            yield Static(self._conteudo, id="modal-conteudo")


class InscricoesModal(ModalScreen[None]):
    """Inscrições do arquivo local, com a última execução de cada uma."""

    BINDINGS: ClassVar[list[BindingType]] = [
        ("escape,q", "dismiss", "Fechar"),
        ("a", "inscrever", "Inscrever selecionada"),
        ("d", "remover", "Remover"),
    ]
    DEFAULT_CSS = """
    InscricoesModal { align: center middle; }
    InscricoesModal > Vertical {
        width: 90%;
        height: 80%;
        padding: 1 2;
        border: round $primary;
        background: $surface;
    }
    """

    def __init__(
        self,
        arquivo: Path,
        repo: RepoOption | None,
        versao: VersionOption | None,
    ) -> None:
        super().__init__()
        self._arquivo = arquivo
        self._repo = repo
        self._versao = versao
        self._inscricoes: list[Inscricao] = []

    def compose(self) -> ComposeResult:
        with Vertical() as caixa:
            caixa.border_title = "Inscrições"
            caixa.border_subtitle = "a inscreve · d remove · esc fecha"
            yield OptionList(id="inscricoes-lista")

    def on_mount(self) -> None:
        self._recarregar()

    def _recarregar(self) -> None:
        lista = self.query_one("#inscricoes-lista", OptionList)
        lista.clear_options()
        try:
            self._inscricoes = carregar(self._arquivo)
        except MotorError as erro:
            self._inscricoes = []
            self.notify(formatar_com_notas(erro), severity="error")
        lista.add_options(Option(_linha_inscricao(i)) for i in self._inscricoes)

    def action_inscrever(self) -> None:
        if self._repo is None or not self._repo.disponivel or self._versao is None:
            self.notify(
                "Selecione um repo disponível e uma versão.", severity="warning"
            )
            return
        nova = Inscricao(
            self._repo.nome,
            self._versao.numero,
            parse_intervalo(INTERVALO_PADRAO),
        )
        self._gravar(lambda: inscrever(self._arquivo, nova))

    def action_remover(self) -> None:
        alvo = self.query_one("#inscricoes-lista", OptionList).highlighted
        if alvo is None:
            return
        i = self._inscricoes[alvo]
        self._gravar(lambda: remover(self._arquivo, i.repo, i.versao))

    def _gravar(self, escrita: Callable[[], None]) -> None:
        try:
            escrita()
        except MotorError as erro:
            self.notify(formatar_com_notas(erro), severity="error")
        self._recarregar()


def _linha_inscricao(i: Inscricao) -> str:
    if i.ultima is None:
        ultima = "nunca executou"
    else:
        ultima = f"{i.ultima.hora.astimezone():%d/%m %H:%M} {i.ultima.desfecho.value}"
        if i.ultima.mensagem:
            ultima += f": {i.ultima.mensagem}"
    return (
        f"{i.versao}  {i.repo}  a cada {formatar_intervalo(i.intervalo)}  ·  {ultima}"
    )


class OrfaosModal(ModalScreen[None]):
    """Órfãos da versão, com o julgamento de cada um, e o formulário que julga
    o órfão destacado.

    Listar e julgar fazem `git fetch`, por isso rodam num worker de thread; a
    lista volta a ser carregada depois de cada gravação.
    """

    BINDINGS: ClassVar[list[BindingType]] = [("escape", "dismiss", "Fechar")]
    DEFAULT_CSS = """
    OrfaosModal { align: center middle; }
    OrfaosModal > Vertical {
        width: 90%;
        height: 80%;
        padding: 1 2;
        border: round $primary;
        background: $surface;
    }
    #orfaos-lista { height: 1fr; }
    #orfaos-form { height: auto; padding-top: 1; }
    #orfao-chamado { width: 24; }
    #orfao-nenhum { width: auto; margin: 0 1; }
    #orfao-motivo { width: 1fr; }
    #orfao-gravar { margin-left: 1; }
    """

    def __init__(
        self,
        listar: OrfaosRunner,
        julgar: JulgarRunner,
        repo: RepoOption,
        versao: VersionOption,
    ) -> None:
        super().__init__()
        self._listar = listar
        self._julgar = julgar
        self._repo = repo
        self._versao = versao
        self._orfaos: list[OrfaoDaVersao] = []

    def compose(self) -> ComposeResult:
        with Vertical() as caixa:
            caixa.border_title = f"Órfãos de {self._repo.nome} {self._versao.numero}"
            caixa.border_subtitle = "esc fecha"
            yield OptionList(id="orfaos-lista")
            with Horizontal(id="orfaos-form"):
                yield Input(placeholder="chamado", id="orfao-chamado")
                yield Checkbox("não pertence a chamado nenhum", id="orfao-nenhum")
                yield Input(placeholder="motivo", id="orfao-motivo")
                yield Button("Gravar", id="orfao-gravar", variant="primary")

    def on_mount(self) -> None:
        self.orfaos_worker(None)

    def on_checkbox_changed(self, evento: Checkbox.Changed) -> None:
        if evento.checkbox.id == "orfao-nenhum":
            self.query_one("#orfao-chamado", Input).disabled = evento.value

    def on_button_pressed(self, evento: Button.Pressed) -> None:
        if evento.button.id == "orfao-gravar":
            self._gravar()

    def _gravar(self) -> None:
        alvo = self.query_one("#orfaos-lista", OptionList).highlighted
        if alvo is None or alvo >= len(self._orfaos):
            self.notify("Escolha um órfão na lista.", severity="warning")
            return
        nenhum = self.query_one("#orfao-nenhum", Checkbox).value
        chamado = self.query_one("#orfao-chamado", Input).value.strip()
        motivo = self.query_one("#orfao-motivo", Input).value
        if not nenhum and not chamado:
            self.notify(
                "Informe o chamado ou marque que não pertence a nenhum.",
                severity="warning",
            )
            return
        # A validação do motivo e do chamado é do motor: a TUI só repassa.
        julgamento = (
            self._orfaos[alvo].hash_origem,
            None if nenhum else chamado,
            motivo,
        )
        self.query_one("#orfao-gravar", Button).disabled = True
        self.orfaos_worker(julgamento)

    @work(thread=True, exclusive=True, group="orfaos")
    def orfaos_worker(self, julgamento: tuple[str, str | None, str] | None) -> None:
        numero = self._versao.numero
        try:
            if julgamento is not None:
                hash_, chamado, motivo = julgamento
                self._julgar(self._repo, numero, hash_, chamado, motivo)
            orfaos = self._listar(self._repo, numero)
        except Exception as erro:
            self.app.call_from_thread(self._falha, erro)
        else:
            self.app.call_from_thread(self._mostrar, orfaos, julgamento is not None)
        finally:
            self.app.call_from_thread(self._liberar)

    def _mostrar(self, orfaos: list[OrfaoDaVersao], gravou: bool) -> None:
        lista = self.query_one("#orfaos-lista", OptionList)
        destacado = lista.highlighted
        self._orfaos = orfaos
        lista.clear_options()
        if orfaos:
            # Text e não str: o "[pendente]" da linha seria lido como markup.
            lista.add_options(Option(Text(linha_do_orfao(o))) for o in orfaos)
            if destacado is not None:
                lista.highlighted = min(destacado, len(orfaos) - 1)
        else:
            lista.add_option(Option("sem órfãos", disabled=True))
        if gravou:
            self.query_one("#orfao-motivo", Input).value = ""
            self.query_one("#orfao-chamado", Input).value = ""
            self.query_one("#orfao-nenhum", Checkbox).value = False

    def _falha(self, erro: Exception) -> None:
        if isinstance(erro, MotorError):
            self.notify(formatar_com_notas(erro), severity="error")
            return
        logging.error(
            "Erro interno nos órfãos da TUI",
            exc_info=(type(erro), erro, erro.__traceback__),
        )
        self.notify("Erro interno fatal", severity="error")

    def _liberar(self) -> None:
        self.query_one("#orfao-gravar", Button).disabled = False


class SemEntregaModal(ModalScreen[None]):
    """Chamados sem commits da versão, com a marca de sem entrega de cada um.

    Marcar faz `git fetch` e consulta a fonte de commits, por isso roda num
    worker de thread, como o julgamento de órfão.
    """

    BINDINGS: ClassVar[list[BindingType]] = [("escape", "dismiss", "Fechar")]
    DEFAULT_CSS = """
    SemEntregaModal { align: center middle; }
    SemEntregaModal > Vertical {
        width: 90%;
        height: 80%;
        padding: 1 2;
        border: round $primary;
        background: $surface;
    }
    #sem-entrega-lista { height: 1fr; }
    #sem-entrega-form { height: auto; padding-top: 1; }
    #sem-entrega-motivo { width: 1fr; }
    #sem-entrega-form Button { margin-left: 1; }
    """

    def __init__(
        self,
        listar: SemEntregaRunner,
        marcar: MarcarSemEntregaRunner,
        desmarcar: DesmarcarSemEntregaRunner,
        repo: RepoOption,
        versao: VersionOption,
    ) -> None:
        super().__init__()
        self._listar = listar
        self._marcar = marcar
        self._desmarcar = desmarcar
        self._repo = repo
        self._versao = versao
        self._chamados: list[ChamadoSemCommits] = []

    def compose(self) -> ComposeResult:
        with Vertical() as caixa:
            caixa.border_title = (
                f"Chamados sem commits de {self._repo.nome} {self._versao.numero}"
            )
            caixa.border_subtitle = "esc fecha"
            yield OptionList(id="sem-entrega-lista")
            with Horizontal(id="sem-entrega-form"):
                yield Input(placeholder="motivo", id="sem-entrega-motivo")
                yield Button("Marcar sem entrega", id="sem-entrega-marcar")
                yield Button("Desmarcar", id="sem-entrega-desmarcar")

    def on_mount(self) -> None:
        self.sem_entrega_worker(None)

    def on_button_pressed(self, evento: Button.Pressed) -> None:
        alvo = self.query_one("#sem-entrega-lista", OptionList).highlighted
        if alvo is None or alvo >= len(self._chamados):
            self.notify("Escolha um chamado na lista.", severity="warning")
            return
        chamado = self._chamados[alvo].chamado
        # A validação do motivo é do motor: a TUI só repassa.
        motivo = (
            self.query_one("#sem-entrega-motivo", Input).value
            if evento.button.id == "sem-entrega-marcar"
            else None
        )
        self._botoes(desabilitados=True)
        self.sem_entrega_worker((chamado, motivo))

    @work(thread=True, exclusive=True, group="sem-entrega")
    def sem_entrega_worker(self, pedido: tuple[str, str | None] | None) -> None:
        numero = self._versao.numero
        try:
            if pedido is not None:
                chamado, motivo = pedido
                if motivo is None:
                    self._desmarcar(self._repo, numero, chamado)
                else:
                    self._marcar(self._repo, numero, chamado, motivo)
            chamados = self._listar(self._repo, numero)
        except Exception as erro:
            self.app.call_from_thread(self._falha, erro)
        else:
            self.app.call_from_thread(self._mostrar, chamados, pedido is not None)
        finally:
            self.app.call_from_thread(self._botoes, desabilitados=False)

    def _mostrar(self, chamados: list[ChamadoSemCommits], gravou: bool) -> None:
        lista = self.query_one("#sem-entrega-lista", OptionList)
        destacado = lista.highlighted
        self._chamados = chamados
        lista.clear_options()
        if chamados:
            # Text e não str: o "[sem commits]" seria lido como markup.
            lista.add_options(Option(Text(linha_sem_commits(c))) for c in chamados)
            if destacado is not None:
                lista.highlighted = min(destacado, len(chamados) - 1)
        else:
            lista.add_option(Option("sem chamados sem commits", disabled=True))
        if gravou:
            self.query_one("#sem-entrega-motivo", Input).value = ""

    def _falha(self, erro: Exception) -> None:
        if isinstance(erro, MotorError):
            self.notify(formatar_com_notas(erro), severity="error")
            return
        logging.error(
            "Erro interno no sem entrega da TUI",
            exc_info=(type(erro), erro, erro.__traceback__),
        )
        self.notify("Erro interno fatal", severity="error")

    def _botoes(self, *, desabilitados: bool) -> None:
        for botao in self.query("#sem-entrega-form Button").results(Button):
            botao.disabled = desabilitados


class AbortarModal(ModalScreen[bool]):
    """Confirmacao do abort do cherry-pick.

    Unico ponto da TUI que pergunta antes de agir: `git cherry-pick --abort`
    joga fora a resolucao de conflito que esta na worktree, e ela nao esta
    commitada em lugar nenhum — um `a` sem querer apagaria o trabalho manual do
    operador. O resto do app so escreve o que da para refazer sozinho.
    """

    BINDINGS: ClassVar[list[BindingType]] = [("escape", "recusar", "Cancelar")]
    DEFAULT_CSS = """
    AbortarModal { align: center middle; }
    AbortarModal > Vertical {
        width: 60;
        height: auto;
        padding: 1 2;
        border: round $error;
        background: $surface;
    }
    #abortar-botoes { height: auto; align-horizontal: right; padding-top: 1; }
    #abortar-botoes Button { margin-left: 1; }
    """

    def compose(self) -> ComposeResult:
        with Vertical() as caixa:
            caixa.border_title = "Abortar cherry-pick"
            caixa.border_subtitle = "esc para cancelar"
            yield Static(
                "A resolução de conflito que está na worktree será descartada."
            )
            with Horizontal(id="abortar-botoes"):
                yield Button("Cancelar", id="abortar-nao")
                yield Button("Abortar", id="abortar-sim", variant="error")

    def action_recusar(self) -> None:
        self.dismiss(False)

    def on_button_pressed(self, evento: Button.Pressed) -> None:
        self.dismiss(evento.button.id == "abortar-sim")


class ApagarModal(ModalScreen[bool]):
    """Confirmação de apagar a versão, com o que se perde.

    Quando há algo que não volta (branch publicada ou commit que só existe nela),
    a confirmação é digitar o número.
    """

    BINDINGS: ClassVar[list[BindingType]] = [("escape", "recusar", "Cancelar")]
    DEFAULT_CSS = """
    ApagarModal { align: center middle; }
    ApagarModal > Vertical {
        width: 80;
        height: auto;
        max-height: 80%;
        padding: 1 2;
        border: round $error;
        background: $surface;
    }
    ApagarModal VerticalScroll { height: auto; max-height: 14; }
    #apagar-numero { margin-top: 1; }
    #apagar-botoes { height: auto; align-horizontal: right; padding-top: 1; }
    #apagar-botoes Button { margin-left: 1; }
    """

    def __init__(self, previa: PreviaApagar, repo: str, versao: str) -> None:
        super().__init__()
        self._previa = previa
        self._repo = repo
        self._versao = versao

    def compose(self) -> ComposeResult:
        with Vertical() as caixa:
            caixa.border_title = f"Apagar {self._versao} de {self._repo}"
            caixa.border_subtitle = "esc para cancelar"
            with VerticalScroll():
                # Text, não str: assunto de commit com colchetes viraria markup.
                yield Static(
                    Text("\n".join(resumo_da_previa(self._previa))), id="apagar-resumo"
                )
            if self._previa.exige_numero:
                yield Input(
                    placeholder=f"digite {self._versao} para confirmar",
                    id="apagar-numero",
                )
            with Horizontal(id="apagar-botoes"):
                yield Button("Cancelar", id="apagar-nao")
                yield Button(
                    "Apagar versão",
                    id="apagar-sim",
                    variant="error",
                    disabled=self._previa.exige_numero,
                )

    def on_input_changed(self, evento: Input.Changed) -> None:
        self.query_one("#apagar-sim", Button).disabled = (
            evento.value.strip() != self._versao
        )

    def action_recusar(self) -> None:
        self.dismiss(False)

    def on_button_pressed(self, evento: Button.Pressed) -> None:
        self.dismiss(evento.button.id == "apagar-sim")


class ConfirmarModal(ModalScreen[bool]):
    """O lote na tela antes do primeiro cherry-pick.

    E o que substitui a exigencia de rodar um Verificar antes do Atualizar. A
    exigencia nao protegia nada: o lock da tag roda primeiro e o lote sai do
    carimbo valido ou de uma verificacao nova. Aqui o carimbo da previa e o que
    embarca enquanto valer, e a decisao acontece antes de qualquer escrita.

    Mesma tabela do Verificar, de proposito: as secoes vermelhas (ambiguas, sem
    commits, commits sumidos, suspeitos) tem de estar na frente do operador no
    momento em que ele decide, nao num modal que ele fechou dois cliques atras.
    """

    BINDINGS: ClassVar[list[BindingType]] = [("escape", "recusar", "Cancelar")]
    DEFAULT_CSS = """
    ConfirmarModal { align: center middle; }
    ConfirmarModal > Vertical {
        width: 90%;
        height: 80%;
        padding: 1 2;
        border: round $warning;
        background: $surface;
    }
    #confirmar-aviso { height: auto; padding-top: 1; color: $text-muted; }
    #confirmar-botoes { height: auto; align-horizontal: right; padding-top: 1; }
    #confirmar-botoes Button { margin-left: 1; }
    """

    def __init__(self, status: VersionStatus, versao: str) -> None:
        super().__init__()
        self._status = status
        self._versao = versao

    def compose(self) -> ComposeResult:
        with Vertical() as caixa:
            caixa.border_title = f"Atualizar {self._versao}"
            caixa.border_subtitle = "esc para cancelar"
            with VerticalScroll():
                yield Static(renderizar_status(self._status), id="modal-conteudo")
            yield Static(
                f"{len(self._status.faltantes)} commits entram na branch "
                f"{self._versao} e são publicados na origin.",
                id="confirmar-aviso",
            )
            with Horizontal(id="confirmar-botoes"):
                yield Button("Cancelar", id="confirmar-nao")
                yield Button(
                    "Aplicar e publicar", id="confirmar-sim", variant="warning"
                )

    def action_recusar(self) -> None:
        self.dismiss(False)

    def on_button_pressed(self, evento: Button.Pressed) -> None:
        self.dismiss(evento.button.id == "confirmar-sim")


class CriarModal(ModalScreen["str | None"]):
    """Numero da versao nova, com o tipo e a base que ele resolveria.

    A prévia e o ponto: numero certo com base errada e o erro caro deste
    comando, porque a base entra em `versao.base_commit` e fica definitiva. E
    ela nao custa git nenhum — tipo e base vem do esquema, funcoes puras,
    e a lista de versoes existentes o app ja carregou para o Select.

    Este modal e a confirmacao do `criar`: nao ha previa do lote de commits para
    mostrar depois, porque o `verificar` de dentro do `atualizar` precisa da
    branch, e a branch e justamente o que ainda nao existe.
    """

    BINDINGS: ClassVar[list[BindingType]] = [("escape", "cancelar", "Cancelar")]
    DEFAULT_CSS = """
    CriarModal { align: center middle; }
    CriarModal > Vertical {
        width: 68;
        height: auto;
        padding: 1 2;
        border: round $warning;
        background: $surface;
    }
    CriarModal .rotulo { height: auto; color: $text-muted; }
    #criar-sugestoes { height: auto; padding-top: 1; }
    #criar-sugestoes Button { width: 20; margin-right: 1; }
    #criar-previa { height: auto; padding-top: 1; }
    #criar-erro { height: auto; color: $error; }
    #criar-aviso { height: auto; padding-top: 1; color: $text-muted; }
    #criar-botoes { height: auto; align-horizontal: right; padding-top: 1; }
    #criar-botoes Button { margin-left: 1; }
    """

    def __init__(self, existentes: list[str], versionamento: Versionamento) -> None:
        super().__init__()
        self._existentes = existentes
        self._versionamento = versionamento
        self._sugestoes = versionamento.esquema.sugerir(existentes)

    def compose(self) -> ComposeResult:
        with Vertical() as caixa:
            caixa.border_title = "Nova versão"
            caixa.border_subtitle = "esc para cancelar"
            yield Static("número", classes="rotulo")
            yield Input(placeholder="X.Y.Z", id="criar-numero")
            with Horizontal(id="criar-sugestoes"):
                for indice, numero in enumerate(self._sugestoes):
                    tipo = self._versionamento.esquema.tipo(numero)
                    rotulo = numero if tipo is None else f"{numero} · {tipo}"
                    yield Button(rotulo, id=f"criar-sugestao-{indice}")
            yield Static(id="criar-previa")
            yield Static(id="criar-erro")
            yield Static(
                "A branch sai da base, o VERSAO é commitado e o lote vai para a "
                "origin.",
                id="criar-aviso",
            )
            with Horizontal(id="criar-botoes"):
                yield Button("Cancelar", id="criar-cancelar")
                yield Button("Criar e publicar", id="criar-ok", variant="warning")

    def action_cancelar(self) -> None:
        self.dismiss(None)

    def on_button_pressed(self, evento: Button.Pressed) -> None:
        id_botao = evento.button.id or ""
        if id_botao.startswith("criar-sugestao-"):
            # Escreve no campo em vez de submeter direto: a sugestao e um atalho
            # de digitacao, e o operador ainda ve tipo e base antes do sim.
            self.query_one("#criar-numero", Input).value = self._sugestoes[
                int(id_botao.rsplit("-", 1)[1])
            ]
            return
        if id_botao == "criar-ok":
            self._confirmar()
            return
        self.dismiss(None)

    def on_input_changed(self, evento: Input.Changed) -> None:
        previa, erro = self._avaliar(evento.value)
        self.query_one("#criar-previa", Static).update(previa)
        self.query_one("#criar-erro", Static).update(erro)

    def on_input_submitted(self, evento: Input.Submitted) -> None:
        self._confirmar()

    def _avaliar(self, numero: str) -> tuple[str, str]:
        return avaliar_numero(self._versionamento, self._existentes, numero)

    def _confirmar(self) -> None:
        numero = self.query_one("#criar-numero", Input).value.strip()
        previa, erro = self._avaliar(numero)
        if erro or not previa:
            self.query_one("#criar-erro", Static).update(
                erro or "informe o número da versão"
            )
            return
        self.dismiss(numero)


def renderizar_progresso(progresso: Progresso, quadro: int = 0) -> Group:
    """Fase em cima, barra e contagem lado a lado embaixo.

    Fase sem total vira pulso em vez de barra: barra parada em 0% durante um
    `fetch` de 20s sugere travamento.
    """
    linha = Table.grid(padding=(0, 2))
    if progresso.total:
        linha.add_row(
            BarraRich(total=progresso.total, completed=progresso.feito, width=40),
            Text(f"{progresso.feito}/{progresso.total}", style="dim"),
        )
    else:
        # animation_time anda com o quadro do pintor: o rich desenha o pulso a
        # partir dele, e fixo o pulso sai congelado — igualzinho a uma barra
        # travada, que e exatamente o que o pulso existe para desmentir.
        linha.add_row(BarraRich(pulse=True, width=40, animation_time=quadro / 10))
    return Group(Text(progresso.fase), Text(""), linha)


class PainelProgresso(Static):
    """Cobre o painel enquanto o comando roda, no lugar do spinner generico.

    Devolvido por `MotorTUI.get_loading_widget`, entao vale para os dois paineis
    (resultado e lista de chamados) de uma vez — `loading = True` em qualquer
    widget passa a mostrar isto.

    Desenha tudo num renderable so, sem widgets filhos, e isso e proposital: o
    Textual pendura o widget de cobertura fora da arvore de nos e o compoe num
    tick posterior, entao qualquer `query_one` daqui e uma corrida contra o
    primeiro tick do pintor — que este projeto ja perdeu de forma intermitente.
    """

    DEFAULT_CSS = """
    PainelProgresso {
        width: 100%;
        height: 100%;
        content-align: center middle;
        color: $text-muted;
    }
    """

    #: ultimo evento desenhado; e o que os testes leem para nao depender do
    #: texto renderizado.
    progresso: Progresso | None = None
    _quadro: int = 0

    def mostrar(self, progresso: Progresso | None) -> None:
        if progresso is None:
            return
        self.progresso = progresso
        self._quadro += 1
        self.update(renderizar_progresso(progresso, self._quadro))


class MotorTUI(App[None]):
    BINDINGS: ClassVar[list[BindingType]] = [
        ("q", "quit", "Sair"),
        ("v", "verificar", "Verificar"),
        ("u", "atualizar", "Atualizar"),
        ("a", "abortar", "Abortar"),
        ("c", "criar", "Nova versão"),
        ("x", "apagar", "Apagar versão"),
        ("i", "inscricoes", "Inscrições"),
        ("o", "orfaos", "Órfãos"),
        ("s", "sem_entrega", "Sem entrega"),
        ("g", "configurar", "Config"),
    ]
    CSS = """
    #barra { height: auto; padding: 1; align-vertical: middle; }
    .rotulo { width: auto; height: auto; padding: 1 1 0 0; color: $text-muted; }
    #separador { width: 3; height: auto; padding-top: 1; color: $text-muted; text-align: center; }
    #repo { width: 2fr; max-width: 30; }
    #versao { width: 1fr; max-width: 30; }
    #verificar, #atualizar { width: 18; margin-left: 1; }
    #abortar { display: none; width: 13; margin-left: 1; }
    #auditar { display: none; height: auto; margin: 0 1; }
    #conteudo { height: 1fr; }
    #resultado-scroll { height: 1fr; padding: 1 2; }
    #resultado { width: 1fr; }
    #resultado.aviso { height: 100%; content-align: center middle; }
    #consulta-painel { display: none; height: 1fr; padding: 1 2; }
    #consulta-resumo { height: auto; padding-bottom: 1; color: $text-muted; }
    #consulta-corpo { height: 1fr; }
    #consulta-chamados { width: 34; height: 1fr; border-right: tall $primary; }
    #consulta-detalhe-scroll { width: 1fr; height: 1fr; padding-left: 2; }
    #consulta-detalhe { width: 1fr; }
    """

    def __init__(
        self,
        runners: Runners,
        slot: SlotProgresso | None = None,
        inscricoes_em: Path | None = None,
    ) -> None:
        super().__init__()
        self._inscricoes_em = inscricoes_em or caminho_arquivo()
        # Compartilhado com os runners (ver run_tui): eles relatam de dentro da
        # thread do worker, esta classe so amostra na thread principal.
        self._slot = slot or SlotProgresso()
        self._painel_progresso: PainelProgresso | None = None
        self._carregar_repos = runners.carregar_repos
        self._carregar_versoes = runners.carregar_versoes
        self._executar = runners.executar
        self._atualizar = runners.atualizar_repo
        self._previa = runners.previa_atualizacao
        self._continuar = runners.continuar_repo
        self._abortar = runners.abortar_repo
        self._consultar = runners.consultar_versao
        self._criar = runners.criar_repo
        self._previa_apagar = runners.previa_apagar
        self._apagar = runners.apagar_repo
        self._listar_orfaos = runners.listar_orfaos
        self._julgar_orfao = runners.julgar_orfao
        self._listar_sem_entrega = runners.listar_sem_entrega
        self._marcar_sem_entrega = runners.marcar_sem_entrega
        self._desmarcar_sem_entrega = runners.desmarcar_sem_entrega
        self._versionamento_repo = runners.versionamento_repo or versionamento_do_repo
        # O do repo em que o ultimo `criar` foi aberto: ordena a lista depois.
        self._versionamento: Versionamento | None = None
        self._repo: RepoOption | None = None
        self._versao: VersionOption | None = None
        self._ocupado = False
        self._tem_repos = False
        self._tem_versoes = False
        self._geracao_versoes = 0
        self._bloqueado = False
        # Pick pendente que nao deixou alteracao: espera confirmacao explicita
        # do operador, nao o mesmo clique de "Continuar".
        self._vazio_pendente = False
        self._chamados_consultados: list[ChamadoConsultado] = []
        # Numeros ja existentes, para as sugestoes e a recusa do CriarModal. Sai
        # daqui e nao do Select porque o `criar` os precisa com o modal aberto,
        # quando ler o widget seria ler a tela em vez do estado.
        self._versoes: list[VersionOption] = []

    def compose(self) -> ComposeResult:
        yield Header()
        with Horizontal(id="barra"):
            yield Static("repo", classes="rotulo")
            yield Select([], prompt="Repo", id="repo", disabled=True)
            yield Static("/", id="separador")
            yield Static("versão", classes="rotulo")
            yield Select([], prompt="Versão", id="versao", disabled=True)
            yield Checkbox("Auditar tag agora", id="auditar")
            yield Button("Verificar", id="verificar", variant="primary", disabled=True)
            yield Button("Atualizar", id="atualizar", disabled=True)
            yield Button("Abortar", id="abortar", variant="error")
        with Container(id="conteudo"):
            with VerticalScroll(id="resultado-scroll"):
                yield Static(
                    "Selecione um repositório.", id="resultado", classes="aviso"
                )
            with Vertical(id="consulta-painel"):
                yield Static(id="consulta-resumo")
                with Horizontal(id="consulta-corpo"):
                    yield OptionList(id="consulta-chamados", compact=True)
                    with VerticalScroll(id="consulta-detalhe-scroll"):
                        yield Static(id="consulta-detalhe")
        yield Footer()

    def on_mount(self) -> None:
        self._ocupar_resultado()
        self._bloquear(True)
        self.carregar_repos_worker()
        for n in novidades_para_exibir():
            self.notify(linha_aviso(n), severity="warning")
        # Amostragem a 10 Hz em vez de call_from_thread por evento: o motor
        # relata uma vez por commit, e cada call_from_thread bloquearia a thread
        # dele ate o loop desenhar (ver SlotProgresso).
        self.set_interval(0.1, self._pintar_progresso)

    def get_loading_widget(self) -> Widget:
        self._painel_progresso = PainelProgresso()
        return self._painel_progresso

    def _pintar_progresso(self) -> None:
        painel = self._painel_progresso
        if painel is None or not painel.is_mounted:
            return
        painel.mostrar(self._slot.ultimo)

    def _exibir_resultado(self, conteudo: VisualType) -> Static:
        self.query_one("#consulta-painel").display = False
        self.query_one("#resultado-scroll").display = True
        resultado = self.query_one("#resultado", Static)
        # Aviso de uma linha fica centrado no painel vazio; conteudo de verdade
        # (tabela, Panel de erro) continua no canto de cima, alinhado a esquerda.
        resultado.set_class(isinstance(conteudo, (str, Text)), "aviso")
        resultado.update(conteudo)
        return resultado

    def _apresentar(self, conteudo: VisualType, *, reconsultar: bool = False) -> None:
        """Resultado que o verificar/atualizar acabou de gravar no banco e
        transitorio: vai para um modal e ao fechar recarrega a lista de chamados.
        Vale tambem na primeira verificacao da versao, quando a consulta veio
        vazia e a lista ainda nao esta na tela — o snapshot que ela vai mostrar
        e justamente o que este resultado escreveu. Sem recarga pendente (erro,
        auditoria, TUI sem consulta) e sem lista, ocupa o painel.
        """
        recarrega = reconsultar and self._consultar is not None
        if not recarrega and not self.query_one("#consulta-painel").display:
            self._exibir_resultado(conteudo)
            return
        self.push_screen(
            ResultadoModal(conteudo),
            (lambda _: self._reconsultar()) if reconsultar else None,
        )

    def _ocupar_resultado(self) -> None:
        """Loading vai no scroll, nao no Static de dentro.

        O `#resultado` tem altura auto — com uma linha de texto, o cover widget
        do Textual cobre uma linha, e do PainelProgresso sobrava so a fase: o
        pulso ficava recortado fora da tela. O scroll tem `height: 1fr`, entao
        o painel aparece inteiro e centrado, igual ao da lista de chamados.
        """
        self.query_one("#resultado-scroll").loading = True

    def _ocupar_lista(self) -> bool:
        """Marca a lista de chamados como carregando, se e ela que esta na tela."""
        painel = self.query_one("#consulta-painel")
        painel.loading = painel.display
        return painel.display

    def _reconsultar(self) -> None:
        if self._repo is None or self._versao is None or self._consultar is None:
            return
        if not self._ocupar_lista():
            self._ocupar_resultado()
        self._bloquear(True)
        self.consultar_worker(self._repo, self._versao)

    def _erro(self, mensagem: str, transitorio: bool = False) -> None:
        painel = Panel(mensagem, title="Erro", style="bold red")
        if transitorio:
            self._apresentar(painel)
        else:
            self._exibir_resultado(painel)

    def _pode_atualizar(self) -> bool:
        """Atualizar depende da selecao, nao de ter rodado um Verificar antes.

        Derivado em vez de gravado num flag porque a pre-condicao que o flag
        guardava (ter um status fresco na tela) nao era pre-condicao de nada: o lock
        da tag roda primeiro e o lote sai do carimbo valido ou de uma verificacao
        nova, nao do status da tela. O que existe no lugar e o `ConfirmarModal`,
        que mostra o lote de verdade antes do primeiro pick.

        Lote bloqueado sem runner de continuacao e o unico caso que trava o
        botao: ha cherry-pick pendente na worktree e um lote novo por cima dele
        nao passa do `use_worktree`.
        """
        if self._bloqueado and self._continuar is None:
            return False
        return bool(
            self._atualizar is not None
            and self._repo is not None
            and self._versao is not None
            and not self._versao.liberada
        )

    def _rotular_atualizacao(self, faltantes: int) -> None:
        """Contagem no rotulo e destaque, a partir do ultimo verificar.

        So cosmetica — o botao ja esta habilitado sem isto. Versao liberada (ou
        TUI sem runner de atualizacao) nao ganha contagem: o botao esta
        desabilitado, e "Atualizar · 3" em botao morto so confunde.
        """
        if not self._pode_atualizar():
            faltantes = 0
        atualizar_botao = self.query_one("#atualizar", Button)
        atualizar_botao.label = f"Atualizar · {faltantes}" if faltantes else "Atualizar"
        atualizar_botao.variant = "warning" if faltantes else "default"
        self.query_one("#verificar", Button).variant = (
            "default" if faltantes else "primary"
        )

    def _mostrar_resultado(self, status: VersionStatus, auditado: bool) -> None:
        # Auditoria nao persiste (verificar --auditar nao toca no snapshot):
        # recarregar a lista traria o mesmo conteudo por um round de git a mais.
        self._apresentar(
            renderizar_status(status, auditado=auditado),
            reconsultar=not auditado,
        )
        self._rotular_atualizacao(len(status.faltantes))

    def _mostrar_atualizacao(self, resultado: AtualizarResult) -> None:
        """Lote BLOCKED deixa o cherry-pick aberto na worktree: o mesmo botao
        vira "Continuar" e passa a chamar o `atualizar_continue`, em vez de
        mandar o operador para a CLI.

        VAZIO usa o mesmo mecanismo com outro rotulo: o pick tambem segue aberto,
        mas o que falta nao e resolver arquivo — e o operador dizer que a
        resolucao sem alteracao pode entrar como commit vazio. O rotulo distinto
        e a confirmacao, e por isso nao ha modal aqui: um clique em "Continuar"
        marcaria o commit como aplicado para sempre no oraculo de presenca sem o
        operador saber que assinou isso.

        Nao reabilita nada aqui — o `_bloquear(False)` do `finally` do worker
        vem depois e le o `_pode_atualizar` que este metodo acabou de firmar.
        """
        self._apresentar(renderizar_atualizacao(resultado), reconsultar=True)
        self._resetar_atualizacao()
        if resultado.status not in (AtualizarStatus.BLOCKED, AtualizarStatus.VAZIO):
            return
        self._bloqueado = True
        self._vazio_pendente = resultado.status == AtualizarStatus.VAZIO
        if self._continuar is not None:
            botao = self.query_one("#atualizar", Button)
            botao.label = "Registrar vazio" if self._vazio_pendente else "Continuar"
            botao.variant = "warning" if self._vazio_pendente else "error"
        self.query_one("#abortar", Button).display = self._abortar is not None

    def _mostrar_consulta(self, chamados: list[ChamadoConsultado]) -> None:
        self._chamados_consultados = chamados
        lista = self.query_one("#consulta-chamados", OptionList)
        lista.clear_options()
        if not chamados:
            self._exibir_resultado(
                Text("Nenhum chamado registrado para esta versão.", style="dim")
            )
            return

        total_commits = sum(len(chamado.commits) for chamado in chamados)
        numero = self._versao.numero if self._versao else ""
        self.query_one("#consulta-resumo", Static).update(
            Text.assemble(
                (numero, "bold"),
                (f"  ·  {len(chamados)} chamados", "dim"),
                (f"  ·  {total_commits} commits", "dim"),
                ("  ·  snapshot salvo", "green"),
            )
        )
        largura_commits = max(len(str(len(chamado.commits))) for chamado in chamados)
        opcoes: list[Option] = []
        for indice, chamado in enumerate(chamados):
            rotulo, cor = rotulo_estado(chamado)
            opcoes.append(
                Option(
                    Text.assemble(
                        (f"#{chamado.chamado}", "bold"),
                        (f"  {len(chamado.commits):>{largura_commits}}", "dim"),
                        (f"  ● {rotulo}", cor),
                    ),
                    id=str(indice),
                )
            )
        lista.add_options(opcoes)
        self.query_one("#resultado-scroll").display = False
        self.query_one("#consulta-painel").display = True
        lista.highlighted = 0
        self._mostrar_detalhe_consulta(0)
        lista.focus()

    def _mostrar_detalhe_consulta(self, indice: int) -> None:
        self.query_one("#consulta-detalhe", Static).update(
            renderizar_chamado(self._chamados_consultados[indice])
        )

    def on_option_list_option_highlighted(
        self, evento: OptionList.OptionHighlighted
    ) -> None:
        if evento.option_list.id == "consulta-chamados":
            self._mostrar_detalhe_consulta(evento.option_index)

    def _resetar_atualizacao(self) -> None:
        # O pick pendente e da worktree daquela versao: sem limpar isto, o
        # clique seguinte retomaria o lote na versao errada.
        self._bloqueado = False
        self._vazio_pendente = False
        botao = self.query_one("#atualizar", Button)
        botao.label = "Atualizar"
        botao.variant = "default"
        self.query_one("#abortar", Button).display = False
        self.query_one("#verificar", Button).variant = "primary"

    def _falha(self, erro: Exception, transitorio: bool = False) -> None:
        if isinstance(erro, MotorError):
            self._erro(formatar_com_notas(erro), transitorio)
            return
        logging.error(
            "Erro interno fatal na TUI",
            exc_info=(type(erro), erro, erro.__traceback__),
        )
        self._erro("Erro interno fatal", transitorio)

    def _bloquear(self, ocupado: bool) -> None:
        self._ocupado = ocupado
        if ocupado:
            # Aqui e nao em cada _iniciar_*: todo caminho que dispara worker
            # passa por este ponto, e sem limpar a fase final do comando
            # anterior pisca antes da primeira do novo.
            self._slot.limpar()
        if not ocupado:
            self.query_one("#resultado-scroll").loading = False
            self.query_one("#consulta-painel").loading = False
        self.query_one("#repo", Select).disabled = ocupado or not self._tem_repos
        self.query_one("#versao", Select).disabled = ocupado or not self._tem_versoes
        self.query_one("#auditar", Checkbox).disabled = ocupado
        self.query_one("#verificar", Button).disabled = (
            ocupado or self._repo is None or self._versao is None
        )
        self.query_one("#atualizar", Button).disabled = (
            ocupado or not self._pode_atualizar()
        )
        # So a ocupacao: quem esconde o abort fora do bloqueio e o `display`.
        self.query_one("#abortar", Button).disabled = ocupado

    @work(thread=True, exclusive=True, group="repos")
    def carregar_repos_worker(self) -> None:
        try:
            opcoes = self._carregar_repos()
        except Exception as erro:
            self.call_from_thread(self._falha, erro)
            self.call_from_thread(self._bloquear, False)
            return
        self.call_from_thread(self._mostrar_repos, opcoes)

    def _mostrar_repos(self, opcoes: list[RepoOption]) -> None:
        select = self.query_one("#repo", Select)
        select.set_options(
            [
                (
                    Text(
                        opcao.nome
                        if opcao.disponivel
                        else f"{opcao.nome} — checkout local não encontrado",
                        style="" if opcao.disponivel else "dim",
                    ),
                    opcao,
                )
                for opcao in opcoes
            ]
        )
        select.query_one(OptionList).disable_option_at_index(0)
        self._tem_repos = bool(opcoes)
        self._bloquear(False)
        if opcoes and not any(opcao.disponivel for opcao in opcoes):
            self._erro(
                "nenhum checkout local encontrado; "
                f"confira o caminho das seções [{SECAO_REPOS}] do config.toml"
            )

    def on_select_changed(self, evento: Select.Changed) -> None:
        if evento.select.id == "repo":
            self._selecionar_repo(evento.value)
        elif evento.select.id == "versao":
            self._selecionar_versao(evento.value)

    def _selecionar_repo(self, valor: object) -> None:
        self._repo = valor if isinstance(valor, RepoOption) else None
        self._versao = None
        self._tem_versoes = False
        self._geracao_versoes += 1
        self._resetar_atualizacao()
        self._versoes = []
        versoes = self.query_one("#versao", Select)
        versoes.set_options([])
        versoes.value = Select.NULL
        versoes.disabled = True
        self.query_one("#auditar", Checkbox).display = False
        if self._repo is None:
            self._bloquear(False)
            return
        if not self._repo.disponivel:
            self._erro("checkout local não encontrado")
            self._bloquear(False)
            return
        self._exibir_resultado(f"Carregando versões de {self._repo.nome}…")
        self._ocupar_resultado()
        self._bloquear(True)
        self.carregar_versoes_worker(self._repo, self._geracao_versoes)

    @work(thread=True, exclusive=True, group="versoes")
    def carregar_versoes_worker(self, repo: RepoOption, geracao: int) -> None:
        try:
            opcoes = self._carregar_versoes(repo)
        except Exception as erro:
            self.call_from_thread(self._falha_versoes, repo, geracao, erro)
            return
        self.call_from_thread(self._mostrar_versoes, repo, geracao, opcoes)

    def _falha_versoes(self, repo: RepoOption, geracao: int, erro: Exception) -> None:
        if self._repo != repo or self._geracao_versoes != geracao:
            return
        self._falha(erro)
        self._bloquear(False)

    def _mostrar_versoes(
        self, repo: RepoOption, geracao: int, opcoes: list[VersionOption]
    ) -> None:
        if self._repo != repo or self._geracao_versoes != geracao:
            return
        select = self.query_one("#versao", Select)
        select.set_options([(opcao.numero, opcao) for opcao in opcoes])
        select.query_one(OptionList).disable_option_at_index(0)
        self._versoes = opcoes
        self._tem_versoes = bool(opcoes)
        self._bloquear(False)
        self._exibir_resultado("Selecione uma versão.")
        if not opcoes:
            self._erro("nenhuma branch ou tag X.Y.Z encontrada")

    def _selecionar_versao(self, valor: object) -> None:
        self._versao = valor if isinstance(valor, VersionOption) else None
        self._resetar_atualizacao()
        auditoria = self.query_one("#auditar", Checkbox)
        auditoria.value = False
        auditoria.display = bool(self._versao and self._versao.liberada)
        if self._versao is not None and self._repo is not None and self._consultar:
            self._exibir_resultado(
                f"Consultando {self._repo.nome} {self._versao.numero}…"
            )
            self._ocupar_resultado()
            self._bloquear(True)
            self.consultar_worker(self._repo, self._versao)
        elif self._versao is not None and self._repo is not None:
            self._exibir_resultado(
                f"Pronto para verificar {self._repo.nome} {self._versao.numero}."
            )
        if not self._ocupado:
            self._bloquear(False)

    def on_button_pressed(self, evento: Button.Pressed) -> None:
        if evento.button.id == "verificar":
            self._iniciar_verificacao()
        elif evento.button.id == "atualizar":
            self._iniciar_atualizacao()
        elif evento.button.id == "abortar":
            self._iniciar_abort()

    def action_inscricoes(self) -> None:
        self.push_screen(InscricoesModal(self._inscricoes_em, self._repo, self._versao))

    def action_orfaos(self) -> None:
        if self._repo is None or not self._repo.disponivel or self._versao is None:
            self.notify(
                "Selecione um repo disponível e uma versão.", severity="warning"
            )
            return
        # Sem `_ocupado`: listar e julgar só fazem fetch e gravam no estado, num
        # worker próprio do modal, e rodam ao lado de outra operação
        # (docs/decisoes/034-julgamento-de-orfao.md).
        if self._listar_orfaos is None or self._julgar_orfao is None:
            return
        self.push_screen(
            OrfaosModal(
                self._listar_orfaos, self._julgar_orfao, self._repo, self._versao
            )
        )

    def action_sem_entrega(self) -> None:
        if self._repo is None or not self._repo.disponivel or self._versao is None:
            self.notify(
                "Selecione um repo disponível e uma versão.", severity="warning"
            )
            return
        if (
            self._listar_sem_entrega is None
            or self._marcar_sem_entrega is None
            or self._desmarcar_sem_entrega is None
        ):
            return
        # Sem `_ocupado` para abrir, como os órfãos; ao fechar, a lista de
        # chamados só recarrega se nada estiver rodando.
        self.push_screen(
            SemEntregaModal(
                self._listar_sem_entrega,
                self._marcar_sem_entrega,
                self._desmarcar_sem_entrega,
                self._repo,
                self._versao,
            ),
            lambda _: None if self._ocupado else self._reconsultar(),
        )

    def action_configurar(self) -> None:
        if self._ocupado:
            self.notify("há uma execução em andamento", severity="warning")
            return
        try:
            config = ler_para_edicao()
        except ErroDeEntrada as erro:
            self.notify(formatar_com_notas(erro), severity="error")
            return
        self.push_screen(ConfigModal(config), self._config_salva)

    def _config_salva(self, gravou: bool | None) -> None:
        if gravou:
            self.carregar_repos_worker()

    def action_criar(self) -> None:
        if self._ocupado or self._criar is None or self._repo is None:
            return
        if not self._repo.disponivel:
            return
        try:
            versionamento = self._versionamento_repo(self._repo)
        except ErroDeEntrada as erro:
            self._falha(erro, True)
            return
        self._versionamento = versionamento
        self.push_screen(
            CriarModal([opcao.numero for opcao in self._versoes], versionamento),
            self._criar_versao,
        )

    def _criar_versao(self, numero: str | None) -> None:
        if numero is None or self._criar is None or self._repo is None:
            return
        self._exibir_resultado(f"Criando {self._repo.nome} {numero}…")
        self._ocupar_resultado()
        self._bloquear(True)
        self.criar_worker(self._criar, self._repo, numero)

    @work(thread=True, exclusive=True, group="executar")
    def criar_worker(
        self, executar: CriarRunner, repo: RepoOption, numero: str
    ) -> None:
        try:
            with _travado(repo):
                resultado = executar(repo, numero)
        except Exception as erro:
            self.call_from_thread(self._falha, erro, True)
        else:
            self.call_from_thread(self._mostrar_criacao, numero, resultado)
        finally:
            self.call_from_thread(self._bloquear, False)

    def _mostrar_criacao(self, numero: str, resultado: AtualizarResult) -> None:
        """A versao criada passa a ser a selecionada, sem disparar o
        `_selecionar_versao`.

        Nao e conveniencia: o `criar` termina chamando o `atualizar`, entao o
        lote pode voltar BLOCKED ou VAZIO, e retomar o pick depende de
        `self._versao` apontar para a versao nova. Deixar o Select disparar a
        selecao chamaria `_resetar_atualizacao`, que apaga exatamente o bloqueio
        que o `_mostrar_atualizacao` esta a um passo de estabelecer.
        """
        nova = VersionOption(numero=numero, liberada=False)
        opcoes = {opcao.numero: opcao for opcao in [nova, *self._versoes]}
        ordenar = (
            self._versionamento.esquema.ordenar
            if self._versionamento is not None
            else sorted
        )
        self._versoes = [opcoes[n] for n in reversed(ordenar(list(opcoes)))]
        select = self.query_one("#versao", Select)
        with self.prevent(Select.Changed):
            select.set_options([(opcao.numero, opcao) for opcao in self._versoes])
            select.query_one(OptionList).disable_option_at_index(0)
            select.value = nova
        self._versao = nova
        self._tem_versoes = True
        auditoria = self.query_one("#auditar", Checkbox)
        auditoria.value = False
        auditoria.display = False
        self._mostrar_atualizacao(resultado)

    def action_apagar(self) -> None:
        if self._ocupado or self._previa_apagar is None:
            return
        if self._repo is None or not self._repo.disponivel or self._versao is None:
            self.notify(
                "Selecione um repo disponível e uma versão.", severity="warning"
            )
            return
        if self._versao.liberada:
            self.notify("Versão liberada não pode ser apagada.", severity="warning")
            return
        if not self._ocupar_lista():
            self._ocupar_resultado()
        self._bloquear(True)
        self.previa_apagar_worker(self._previa_apagar, self._repo, self._versao.numero)

    @work(thread=True, exclusive=True, group="executar")
    def previa_apagar_worker(
        self, executar: PreviaApagarRunner, repo: RepoOption, numero: str
    ) -> None:
        try:
            previa = executar(repo, numero)
        except Exception as erro:
            self.call_from_thread(self._falha, erro, True)
        else:
            self.call_from_thread(self._confirmar_apagar, repo, numero, previa)
        finally:
            self.call_from_thread(self._bloquear, False)

    def _confirmar_apagar(
        self, repo: RepoOption, numero: str, previa: PreviaApagar
    ) -> None:
        self.push_screen(
            ApagarModal(previa, repo.nome, numero),
            partial(self._apagar_confirmado, repo, numero, previa.tips),
        )

    def _apagar_confirmado(
        self, repo: RepoOption, numero: str, tips: TipsDaBranch, confirmado: bool | None
    ) -> None:
        if not confirmado or self._apagar is None:
            return
        if not self._ocupar_lista():
            self._ocupar_resultado()
        self._bloquear(True)
        self.apagar_worker(self._apagar, repo, numero, tips)

    @work(thread=True, exclusive=True, group="executar")
    def apagar_worker(
        self, executar: ApagarRunner, repo: RepoOption, numero: str, tips: TipsDaBranch
    ) -> None:
        try:
            with _travado(repo):
                executar(repo, numero, tips)
        except Exception as erro:
            self.call_from_thread(self._falha, erro, True)
            self.call_from_thread(self._bloquear, False)
            return
        # Sem `finally`: a recarga da lista ocupa a tela e se libera sozinha.
        self.call_from_thread(self._mostrar_apagada, repo, numero)

    def _mostrar_apagada(self, repo: RepoOption, numero: str) -> None:
        self.notify(f"Versão {numero} apagada de {repo.nome}.")
        self._selecionar_repo(repo)

    def action_verificar(self) -> None:
        self._iniciar_verificacao()

    def action_atualizar(self) -> None:
        self._iniciar_atualizacao()

    def action_abortar(self) -> None:
        self._iniciar_abort()

    def _iniciar_verificacao(self) -> None:
        if self._ocupado:
            return
        if self._repo is None or self._versao is None:
            return
        self._resetar_atualizacao()
        if not self._ocupar_lista():
            self._exibir_resultado(
                f"Verificando {self._repo.nome} {self._versao.numero}…"
            )
            self._ocupar_resultado()
        self._bloquear(True)
        self.executar_worker(
            self._repo,
            self._versao,
            self.query_one("#auditar", Checkbox).value,
        )

    def _iniciar_atualizacao(self) -> None:
        """Verifica primeiro, mostra o lote, aplica so depois do sim.

        A previa usa o carimbo vigente, entao o lote confirmado e o aplicado, a
        menos que o carimbo morra no meio.
        """
        if self._ocupado or not self._pode_atualizar():
            return
        if self._repo is None or self._versao is None:
            return
        if self._bloqueado:
            # Continuar: o lote ja esta aberto na worktree e o operador acabou de
            # resolver o conflito na mao. Previa aqui nao muda decisao nenhuma e
            # custaria uma varredura de git inteira antes de retomar o pick.
            self._rodar_atualizacao()
            return
        if not self._ocupar_lista():
            self._exibir_resultado(
                f"Verificando {self._repo.nome} {self._versao.numero}…"
            )
            self._ocupar_resultado()
        self._bloquear(True)
        self.executar_worker(self._repo, self._versao, False, confirmar=True)

    def _confirmar_atualizacao(self, status: VersionStatus) -> None:
        """Previa do lote entre o verificar e o primeiro cherry-pick.

        Lote vazio nao pergunta nada: cai no caminho de resultado normal, que e
        exatamente o que o Verificar mostraria. `suspeitos_conteudo` tambem nao
        pergunta — o motor recusa esse lote na entrada (`RecusaDeInvariante`), e
        um sim aqui so gastaria a varredura para levar uma recusa.
        """
        self._rotular_atualizacao(len(status.faltantes))
        if not status.faltantes or status.suspeitos_conteudo:
            self._mostrar_resultado(status, False)
            return
        self.push_screen(
            ConfirmarModal(status, self._versao.numero if self._versao else ""),
            partial(self._atualizacao_confirmada, status),
        )

    def _atualizacao_confirmada(
        self, status: VersionStatus, confirmado: bool | None
    ) -> None:
        if confirmado:
            self._rodar_atualizacao()
            return
        # Cancelar nao desfaz o verificar: ele ja regravou o snapshot, e a lista
        # atras do modal esta velha. Sem modal de resultado por cima — o
        # operador acabou de fechar essa mesma tabela.
        if self._consultar is not None:
            self._reconsultar()
        else:
            self._exibir_resultado(renderizar_status(status))

    def _rodar_atualizacao(self) -> None:
        executar: UpdateRunner | None
        if self._vazio_pendente and self._continuar is not None:
            # O clique em "Registrar vazio" E a confirmacao que o
            # `atualizar_continue` exige; sem ela ele so devolveria VAZIO de novo.
            executar = partial(self._continuar, allow_empty=True)
        elif self._bloqueado:
            executar = self._continuar
        else:
            executar = self._atualizar
        if executar is None or self._repo is None or self._versao is None:
            return
        self._ocupar_lista()
        self._bloquear(True)
        self.atualizar_worker(executar, self._repo, self._versao)

    def _iniciar_abort(self) -> None:
        if self._ocupado or not self._bloqueado or self._abortar is None:
            return
        self.push_screen(AbortarModal(), self._abortar_confirmado)

    def _abortar_confirmado(self, confirmado: bool | None) -> None:
        if not confirmado or self._abortar is None:
            return
        if self._repo is None or self._versao is None:
            return
        self._ocupar_lista()
        self._bloquear(True)
        self.abortar_worker(self._abortar, self._repo, self._versao)

    @work(thread=True, exclusive=True, group="executar")
    def executar_worker(
        self,
        repo: RepoOption,
        versao: VersionOption,
        auditar: bool,
        confirmar: bool = False,
    ) -> None:
        """Uma verificacao, dois destinos: tela de resultado ou previa do lote.

        Mesmo worker (mesmo grupo exclusivo, mesmo caminho de erro) porque a
        varredura e a mesma. Verificacao que falha no caminho `confirmar` cai no
        `_falha` e nao pergunta nada — sem lote na tela nao ha o que confirmar.
        """
        try:
            # A auditoria não toca worktree, checkpoint nem GC: roda com o repo
            # ocupado (decisão 032), mas não com a atualização pendente (047).
            if confirmar or not auditar:
                trava = _travado(repo)
            else:
                exigir_sem_atualizacao()
                trava = _sem_trava()
            with trava:
                if confirmar and self._previa is not None:
                    status = self._previa(repo, versao.numero)
                else:
                    status = self._executar(repo, versao.numero, auditar)
        except Exception as erro:
            self.call_from_thread(self._falha, erro, True)
        else:
            if confirmar:
                self.call_from_thread(self._confirmar_atualizacao, status)
            else:
                self.call_from_thread(self._mostrar_resultado, status, auditar)
        finally:
            self.call_from_thread(self._bloquear, False)

    @work(thread=True, exclusive=True, group="consulta")
    def consultar_worker(self, repo: RepoOption, versao: VersionOption) -> None:
        try:
            chamados = self._consultar(repo, versao.numero) if self._consultar else []
        except Exception as erro:
            self.call_from_thread(self._falha, erro)
        else:
            self.call_from_thread(self._mostrar_consulta, chamados)
        finally:
            self.call_from_thread(self._bloquear, False)

    def _mostrar_abort(self) -> None:
        self._apresentar(
            Text("● Atualização abortada", style="bold yellow"), reconsultar=True
        )
        self._resetar_atualizacao()

    @work(thread=True, exclusive=True, group="executar")
    def abortar_worker(
        self, executar: AbortRunner, repo: RepoOption, versao: VersionOption
    ) -> None:
        try:
            with _travado(repo):
                executar(repo, versao.numero)
        except Exception as erro:
            self.call_from_thread(self._falha, erro, True)
        else:
            self.call_from_thread(self._mostrar_abort)
        finally:
            self.call_from_thread(self._bloquear, False)

    @work(thread=True, exclusive=True, group="executar")
    def atualizar_worker(
        self, executar: UpdateRunner, repo: RepoOption, versao: VersionOption
    ) -> None:
        try:
            with _travado(repo):
                resultado = executar(repo, versao.numero)
        except Exception as erro:
            self.call_from_thread(self._falha, erro, True)
        else:
            self.call_from_thread(self._mostrar_atualizacao, resultado)
        finally:
            self.call_from_thread(self._bloquear, False)


def _sem_trava() -> contextlib.AbstractContextManager[object]:
    return contextlib.nullcontext()


def _travado(repo: RepoOption) -> contextlib.AbstractContextManager[object]:
    """Lock do clone durante a operação; a recusa cai no `_falha` do worker."""
    trava = travar_repo(repo)
    return _sem_trava() if trava is None else trava


def run_tui() -> None:
    slot = SlotProgresso()
    MotorTUI(runners_com_progresso(slot.relatar), slot=slot).run()


def _resumo(status: VersionStatus) -> Text:
    return Text.assemble(
        ("Escopo ", "dim"),
        (f"+{len(status.tasks_novas)} −{len(status.tasks_removidas)}", "bold"),  # noqa: RUF001 - sinal de menos tipografico, par do "+"
        ("  ·  Git ", "dim"),
        (f"{len(status.faltantes)} faltantes", "bold"),
        (" · ", "dim"),
        (f"{len(status.conflitantes)} conflitos", "bold"),
        ("  ·  Sem commits ", "dim"),
        (f"{len(status.tasks_sem_commits)} chamados", "bold"),
    )


def _alertas(status: VersionStatus) -> Text | None:
    linhas: list[str] = []
    if status.tasks_ambiguas:
        linhas.append(
            f"Chamados em mais de uma versão: {', '.join(status.tasks_ambiguas)}"
        )
    if status.tasks_sem_commits:
        linhas.append(f"Chamados sem commits: {', '.join(status.tasks_sem_commits)}")
    if not status.estado_integro:
        hashes = ", ".join(hash_[:8] for hash_ in status.commits_sumidos)
        linhas.append(f"Estado divergente do git: {hashes}")
    return Text("\n".join(linhas), style="bold yellow") if linhas else None


def _commits_agrupados(
    commits: list[CommitRef], estados: dict[str, str]
) -> Group | None:
    if not commits:
        return None
    tabelas: list[Table] = []
    for chamado, itens in agrupar_por_chamado(commits).items():
        quantidade = len(itens)
        tabela = Table(
            title=f"#{chamado} · {quantidade} commit{'s' if quantidade != 1 else ''}",
            title_justify="left",
            expand=True,
            box=box.SIMPLE_HEAD,
            show_edge=False,
            pad_edge=False,
        )
        tabela.add_column("Commit", width=8, no_wrap=True)
        tabela.add_column("Mensagem", ratio=1, no_wrap=True, overflow="ellipsis")
        tabela.add_column("Estado", width=24, no_wrap=True)
        for commit in itens:
            tabela.add_row(
                commit.hash_origem[:8],
                commit.msg.splitlines()[0] if commit.msg else "",
                estados.get(commit.hash_origem, ""),
            )
        tabelas.append(tabela)
    return Group(*tabelas)


def rotulo_estado(chamado: ChamadoConsultado) -> tuple[str, str]:
    """Rotulo e cor do estado de um chamado do snapshot.

    O estado gravado so tem dois valores: chamado sem nenhum commit achado cai
    em "pendente" igual a quem tem commit esperando cherry-pick. O verificar
    distingue os dois (`VersionStatus.sem_commits`); aqui a lista tem a mesma
    evidencia na mao — lista de commits vazia — e nao deve mostrar menos.
    """
    if chamado.estado == "aplicado":
        return "aplicado", "green"
    if chamado.sem_entrega is not None:
        return "sem entrega", "cyan"
    if not chamado.commits:
        return "sem commits", "red"
    return "pendente", "yellow"


def renderizar_chamado(chamado: ChamadoConsultado) -> Group:
    quantidade = len(chamado.commits)
    rotulo, cor = rotulo_estado(chamado)
    cabecalho = Text.assemble(
        (f"#{chamado.chamado}", "bold"),
        (f"  ·  {quantidade} commit{'s' if quantidade != 1 else ''}", "dim"),
        (f"  ·  {rotulo.upper()}", f"bold {cor}"),
    )
    if chamado.sem_entrega is not None:
        return Group(
            cabecalho, Text(f"Sem entrega: {chamado.sem_entrega}", style="dim")
        )
    if not chamado.commits:
        return Group(cabecalho, Text("Nenhum commit registrado.", style="dim"))

    tabela = Table(
        expand=True,
        box=box.SIMPLE_HEAD,
        show_edge=False,
        pad_edge=False,
    )
    tabela.add_column("Commit", width=8, no_wrap=True)
    tabela.add_column("Título", ratio=1, no_wrap=True, overflow="ellipsis")
    # Mais novo no topo: o consultar entrega na ordem do grafo, ancestral
    # primeiro.
    for commit in reversed(chamado.commits):
        tabela.add_row(
            commit.hash_origem[:8],
            commit.msg.splitlines()[0] if commit.msg else "mensagem indisponível",
        )
    return Group(cabecalho, tabela)


def _faltantes(status: VersionStatus) -> Group | None:
    if not status.faltantes:
        return None
    conflitos = {commit.hash_origem for commit in status.conflitantes}
    suspeitos = {commit.hash_origem for commit in status.suspeitos_conteudo}
    estados: dict[str, str] = {}
    for commit in status.faltantes:
        badges: list[str] = []
        if commit.hash_origem in conflitos:
            badges.append("CONFLITANTE")
        if commit.hash_origem in suspeitos:
            badges.append("SUSPEITO")
        estados[commit.hash_origem] = " · ".join(badges) or "FALTANTE"
    return _commits_agrupados(status.faltantes, estados)


def _chamados(culpados: list[str]) -> str:
    return ", ".join(f"#{chamado}" for chamado in culpados)


def _culpados_dos_conflitos(status: VersionStatus) -> Group | None:
    """Fora da tabela de faltantes: a coluna Estado e estreita e `no_wrap`."""
    linhas = [
        Text(f"Conflito em {c.hash_origem[:8]} depende de: {_chamados(culpados)}")
        for c in status.faltantes
        if (culpados := status.conflito_causado_por.get(c.hash_origem))
    ]
    return Group(*linhas) if linhas else None


def _cabecalho_atualizacao(status: AtualizarStatus) -> Text:
    if status == AtualizarStatus.BLOCKED:
        return Text("● Atualização bloqueada", style="bold red")
    if status == AtualizarStatus.VAZIO:
        return Text("● Resolução sem alteração", style="bold yellow")
    return Text("● Atualização concluída", style="bold green")


def _pick_pendente(resultado: AtualizarResult) -> list[RenderableType]:
    """O que o operador precisa para decidir o pick que ficou aberto."""
    if resultado.status == AtualizarStatus.BLOCKED:
        return [
            Text(f"Commit: {resultado.blocked_commit[:8]}"),
            Text("Arquivos em conflito:"),
            *(Text(f"  {caminho}") for caminho in resultado.arquivos_conflito),
            *(
                [Text(f"Depende de: {_chamados(resultado.culpados)}")]
                if resultado.culpados
                else []
            ),
            Text(
                "Resolva os arquivos e retome em Continuar (u), "
                "ou descarte em Abortar (a).",
                style="bold yellow",
            ),
        ]
    if resultado.status == AtualizarStatus.VAZIO:
        return [
            Text(f"Commit: {resultado.blocked_commit[:8]}"),
            Text(
                "A resolução não deixou alteração nenhuma no alvo. "
                "Registrar vazio (u) entra com um commit vazio, com o trailer -x; "
                "Abortar (a) descarta o commit.",
                style="bold yellow",
            ),
        ]
    return []


def renderizar_atualizacao(resultado: AtualizarResult) -> Group:
    pick_pendente = _pick_pendente(resultado)
    partes: list[RenderableType] = [_cabecalho_atualizacao(resultado.status)]
    aplicados = _commits_agrupados(
        resultado.aplicados,
        {commit.hash_origem: "APLICADO" for commit in resultado.aplicados},
    )
    if aplicados is not None:
        partes.append(aplicados)
    elif not pick_pendente:
        partes.append(Text("Branch já estava atualizada.", style="dim"))
    if resultado.vazios:
        hashes = ", ".join(commit.hash_origem[:8] for commit in resultado.vazios)
        partes.append(
            Text(
                f"{len(resultado.vazios)} commits sem alteração no alvo, "
                f"registrados como commit vazio: {hashes}",
                style="yellow",
            )
        )
    if resultado.ja_presentes:
        partes.append(
            Text(
                f"{resultado.ja_presentes} commits já presentes no histórico.",
                style="dim",
            )
        )
    partes.extend(pick_pendente)
    if resultado.status_versao is not None:
        alertas = _alertas(resultado.status_versao)
        if alertas is not None:
            partes.append(alertas)
    return Group(*partes)


def renderizar_status(status: VersionStatus, auditado: bool = False) -> Group:
    partes: list[RenderableType] = []
    if status.liberada_em is not None and not auditado:
        partes.extend(
            [
                Text("SNAPSHOT CONGELADO — não recalculado", style="bold cyan"),
                Text(f"Liberada em {status.liberada_em:%Y-%m-%d %H:%M}"),
            ]
        )
        if status.chamados:
            partes.append(Text(f"Chamados: {', '.join(status.chamados)}"))
    elif auditado:
        partes.append(
            Text("AUDITORIA DA TAG — snapshot não alterado", style="bold cyan")
        )
    titulo = "VERDE" if status.verde else "● Pendências encontradas"
    estilo = "bold green" if status.verde else "bold yellow"
    partes.extend([Text(titulo, style=estilo), _resumo(status)])
    alertas = _alertas(status)
    faltantes = _faltantes(status)
    if alertas is not None:
        partes.append(alertas)
    if faltantes is not None:
        partes.append(faltantes)
    culpados = _culpados_dos_conflitos(status)
    if culpados is not None:
        partes.append(culpados)
    return Group(*partes)
