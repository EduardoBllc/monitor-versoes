# Apagar uma versão por completo

- **Status:** aceita
- **Data:** 2026-12-24
- **Depende de:** [010](010-travas-publicada-e-liberada.md),
  [011](011-congelamento-no-banco.md), [013](013-conflito-e-checkpoint.md),
  [032](032-lock-por-repo-entre-processos.md)

Uma versão criada por engano, ou da base errada, precisa sair inteira para o mesmo número poder
ser criado de novo. À mão são cinco lugares: a branch no `origin`, a worktree, a branch local, o
registro no estado e a inscrição. Esquecer um deles deixa a versão voltando à lista ou o `criar`
recusando o número ([#301](https://github.com/EduardoBllc/monitor-versoes/issues/301)).

**Apaga também no `origin`.** É a primeira operação do motor que destrói algo no remoto. Apagar
só o local foi descartado: a versão reaparece no próximo `fetch`, porque a branch do `origin`
basta para ela existir ([010](010-travas-publicada-e-liberada.md)). "Recriar" num clique também
foi descartado, porque esconderia a perda atrás de uma ação que parece inofensiva.

**A confirmação mostra o que se perde.** Isto é, se a branch está publicada, se há cherry-pick
aberto ou alteração não commitada na worktree, e os commits que só existem nesta versão. Um commit
fica fora dessa lista se outra branch ou tag o alcança, ou se a principal já o tem: pelo hash,
por patch igual ou pela origem do trailer `-x`. O commit do `VERSAO` que o `criar` faz também fica
de fora, porque recriar a versão o refaz. Quando há algo que não volta (branch publicada ou commit
próprio), a confirmação é digitar o número. Nos outros casos basta um sim.

**O que foi confirmado é o que se apaga.** A lista de commits parte do commit em que a branch está
no `origin` naquele momento, não da ref de rastreamento, que pode estar atrás. Se ele não está no
clone, a prévia falha em vez de sair incompleta. Ela devolve onde a branch está no `origin` e no
clone, e o apagar recebe os dois de volta: se um deles andou nesse meio-tempo, a operação recusa.
O push de remoção leva `--force-with-lease` para fechar a janela entre conferir e apagar.

**A prévia não segura o lock do repo.** Diferente da prévia do atualizar, ela só faz `fetch` e
leituras: não toca a worktree nem o checkpoint, que é o que o lock protege
([032](032-lock-por-repo-entre-processos.md)). Um commit que entre depois dela faz o apagar
recusar, pela conferência acima.

**`origin`, depois o clone, depois o estado.** O `origin` é o único passo que outro pode recusar
(proteção de branch, rede, credencial). Na frente, a recusa não deixa nada pela metade. Os passos
seguintes ignoram o que já não existe, então repetir depois de uma falha conclui. É também o que
permite apagar uma versão pela metade, que só tem a branch ou só o registro.

**Recusas.** Versão liberada nunca se apaga: o snapshot dela é imutável
([011](011-congelamento-no-banco.md)). Branch em checkout fora das worktrees do motor também
recusa, porque o git não apagaria a branch local, e a recusa viria depois de o `origin` já ter
sido apagado.

**O que fica.** O "sem entrega" é do repositório, não da versão. As resoluções do `rerere`
([013](013-conflito-e-checkpoint.md)) também ficam: recriar a versão com os mesmos commits as
reaproveita.
