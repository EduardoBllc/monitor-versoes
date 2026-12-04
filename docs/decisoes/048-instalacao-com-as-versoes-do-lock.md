# Instalação com as versões do lock

- **Status:** aceita
- **Data:** 2026-12-04
- **Depende de:** [040](040-instalacao-pelo-registro-do-uv.md), [042](042-instalador-e-daemon-no-login.md)

O `uv tool install` ignora o `uv.lock` e resolve as versões mais novas que o `pyproject.toml`
aceita. Uma dependência transitiva publicada depois do lock chegava a quem instalava sem ter
passado por teste nenhum. Foi o que aconteceu com o `opentelemetry-api` 1.46.0, que quebrou a
telemetria do `fastapi`: o daemon respondia HTTP 500 em toda requisição
([#281](https://github.com/EduardoBllc/monitor-versoes/issues/281)).

**As versões do lock viajam como restrições.** O `restricoes.txt`, exportado do lock por
`make restricoes` e conferido pelo `make lint`, vai em `--constraints` em todo `uv tool install`:
nos instaladores e no `comando_reinstalar` da 040. O `uv` grava as restrições no registro, mas
elas são as da ref que está instalada. Por isso cada reinstalação pede o arquivo da ref de
destino do motor, inclusive quando o `atualizar-motor` troca de tag. Restrição não instala nada,
só limita o que já seria instalado. Fixar as dependências no `pyproject.toml` também resolveria,
mas tiraria do lock o papel de fonte das versões.

**As restrições valem para o ambiente inteiro.** Um plugin de outro repo que precise de uma
versão fora do lock do motor não resolve. A saída é o motor subir a dependência no lock. Aceito
porque motor e plugins dividem um ambiente só, e uma versão que o motor não testou é justamente
o que esta decisão evita.

**Sem o arquivo, a reinstalação falha.** No GitHub, o arquivo vem da URL raw da ref; em pasta
local ou `git+file://`, da árvore de trabalho. Outro host fica sem restrições, como antes. Uma ref
do GitHub sem o arquivo, como as tags anteriores a esta decisão, faz o `uv` falhar antes de
trocar o ambiente, e a instalação anterior continua de pé (040). Os instaladores sempre pedem a
última tag, então isso só acontece entre o merge desta decisão e a release seguinte.
