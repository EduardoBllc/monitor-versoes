# Versões previstas por aviso externo

- **Status:** aceita
- **Data:** 2026-12-10
- **Depende de:** [004](004-estado-descartavel.md), [022](022-fetch-origin-em-todo-entry-point.md), [028](028-inscricoes-fora-do-estado.md)

Uma versão nova costuma aparecer primeiro no rastreador de tarefas, e só depois alguém cria a
branch dela. Até a branch existir, o monitor não sabe da versão. O operador quer saber **no
momento em que ela aparece**, para criá-la. O monitor só avisa e lista. Criar continua sendo
ação do operador ([#291](https://github.com/EduardoBllc/monitor-versoes/issues/291)).

**A origem avisa o daemon.** Um sistema externo chama `POST` e `DELETE` em
`/api/repos/{repo}/versoes/previstas/{numero}`, e a versão prevista vira uma notificação de
desktop e uma linha com **Criar** na web. A alternativa era um método opcional na porta de fonte
de tarefas, consultado a cada ciclo do daemon. Ela serviria a qualquer fonte, inclusive às que
não alcançam o daemon local, mas o aviso chegaria com o atraso do ciclo e cada fonte teria de
saber listar versões futuras. Com o aviso pela origem, só servem as origens que alcançam o
`127.0.0.1` do daemon, mas o aviso chega na hora e a rota não depende da fonte de tarefas
configurada. As rotas aceitam repetição sem efeito extra, porque a origem manda as mesmas
versões a cada sincronização.

**Fora do estado, como as inscrições ([028](028-inscricoes-fora-do-estado.md)).** As previstas
ficam em `previstas.json`, no diretório de dados. O estado é projeção recuperável do git mais
julgamento humano ([004](004-estado-descartavel.md)), e uma prevista não é nenhum dos dois: o git
não sabe dela, e quem a decide é a origem. Só o daemon escreve no arquivo, então um lock de thread
basta.

**Exceção à [022](022-fetch-origin-em-todo-entry-point.md).** O `POST` confere se a versão já
existe pelas refs locais, sem `git fetch`. Um fetch por versão em cada sincronização deixaria a
origem lenta. O custo é um aviso indevido quando outra pessoa criou a branch e o clone ainda não
a buscou. Nesse caso, a próxima listagem de versões com fetch, que a web faz ao abrir a home ou o
repositório, retira a prevista que já virou versão, e a web nunca mostra uma prevista cujo número
já está na lista de versões.
