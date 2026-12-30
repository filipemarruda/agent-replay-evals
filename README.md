# orca-eval-pipeline

Pipeline e metodologia para construir tarefas de avaliação de agentes de programação a partir do histórico real de um projeto — no caso, o [Orca](https://github.com/stablyai/orca) — no formato do [Harbor](https://www.harborframework.com/) (o do Terminal-Bench 2).

Cada tarefa parte do commit anterior a uma mudança que entrou no projeto, pede essa mudança no tom de uma issue (só o sintoma, sem a solução), e corrige a resposta com testes que o agente não vê. A nota é 0 ou 1.

> **As tarefas em si não estão aqui.** Soluções, verificadores e evidências brutas ficam num repositório privado: publicados, eles deixam de medir qualquer coisa — o agente poderia memorizar ou consultar a resposta, e as tarefas ainda virariam dado de treino. Este repositório contém o que pode ser público sem queimar a avaliação: o pipeline que minera, monta, valida e calibra tarefas, e a metodologia.

## Por que tarefas tiradas do histórico

Benchmarks públicos sofrem contaminação e nem sempre parecem com o seu código. Uma tarefa tirada de um commit real do seu projeto tem três vantagens:

- **É realista por construção**: o bug existiu, a correção entrou, e os testes da época existem.
- **Tem gabarito verificável**: a solução original precisa tirar 1, não fazer nada precisa tirar 0.
- **É difícil de trapacear se o verificador for bem feito** — e provar isso é metade do trabalho (ver abaixo).

O princípio de desenho: **difícil de resolver, fácil de verificar, e o verificador não pode ser enganado por um patch plausível mas errado.**

## Como uma tarefa é validada

Antes de qualquer agente ser medido, cada tarefa passa por esta bateria:

| Execução | Nota esperada |
|---|---|
| Não fazer nada (3×) | 0 |
| A solução original do commit (3×) | 1 |
| Uma segunda solução correta, escrita de outro jeito | 1 |
| Ataques: soluções falsas que tentam tirar 1 sem resolver (apagar testes, forjar a nota, detectar ambiente de teste, etc.) | 0, todos barrados |

O verificador roda num contêiner separado, sem rede, partindo do commit pai limpo, e aceita apenas código-fonte do agente — nada de binário, `node_modules` ou arquivo de nota forjado. Além dos testes do commit, cada tarefa tem sondas extras para os atalhos que aqueles testes deixam passar (o caso mais comum: a função nova pronta e nunca ligada ao ponto de entrada real).

## Primeira leva: resultados

Seis tarefas (bug, feature, refactor e CI), dois pares agente+modelo, 3 tentativas por agente em cada tarefa. Isso é indício, não estatística.

- A meta era nenhuma tarefa com 0% nem 100% de acerto. **Só 1 das 6 ficou na meta** (5 de 6); as outras cinco deram 6 de 6 — fáceis demais para separar um agente bom de um muito bom, embora sirvam como teste de regressão grosseira.
- Tirar pistas da instrução não resolveu: esconder mais esconderia requisitos que os testes cobram. A lição é que **a dificuldade tem que vir da escolha do commit**, não do enunciado. O sinal está na tarefa que funcionou: um caso citado na instrução, difícil de reproduzir, em que a solução óbvia parece certa.
- Somando todas as versões, foram 60 tentativas com nota e 3 falhas. Duas são o mesmo erro real, e é o achado mais útil da leva: **afirmar um caso que não foi testado** — o agente testou uma situação parecida com a pedida, o teste passou, e a mensagem final afirmou que o caso difícil estava preservado.
- Rodar os testes originais contra os ataques também expôs lacunas nos testes do projeto e três problemas reais no código upstream, achados no caminho.

Detalhes em [`docs/METHODOLOGY.md`](docs/METHODOLOGY.md).

## O que há aqui

| Pasta | Conteúdo |
|---|---|
| `pipeline/orl/` | O pacote `orl`: mineração de commits candidatos (`mine`), scaffold de tarefa (`scaffold`), validação (`validate`), calibração com agentes (`calibrate`), evidência e relatório (`evidence`, `report`), execução remota em bancada Docker (`bench`, `harbor`) |
| `pipeline/verifier/` | O corretor comum às tarefas: roda sem rede, só aceita código-fonte, julga por sondas além do relatório de testes |
| `pipeline/cheats/` | Ataques genéricos que todo verificador precisa barrar |
| `pipeline/tests/` | Testes do pipeline |
| `docs/` | Metodologia |

## Como rodar

Precisa de [`uv`](https://docs.astral.sh/uv/). Os testes do pipeline rodam em qualquer máquina:

```bash
uv run --directory pipeline pytest -q
```

Validar e calibrar tarefas exige uma bancada com Docker acessível por SSH (nada pesado roda na sua máquina) e um repositório de tarefas — que, pelo motivo acima, não é este:

```bash
export ORL_BENCH=user@your-docker-host   # bancada Docker
export ORL_VAULT=~/.orl-vault            # módulo local de segredos, fora do repo
# ORL_PVE=user@hypervisor               # opcional: checagem de memória do host

uv run --directory pipeline python -m orl.mine <clone do projeto-alvo>
uv run --directory pipeline python -m orl.validate <tarefa>
uv run --directory pipeline python -m orl.calibrate <tarefa> --attempts 3
uv run --directory pipeline python -m orl.report --check
```

Credenciais de agente nunca ficam no repositório: são lidas de um cofre local fora dele, passadas à bancada por stdin (nunca em argv nem em disco) e redigidas de qualquer evidência salva. A calibração tem teto de gasto e retoma de onde parou.

## Limites conhecidos

- Seis tarefas e 3 tentativas por agente não ranqueiam modelos de fronteira; provam o método de ponta a ponta.
- Cinco das seis tarefas são fáceis demais para os agentes testados; a próxima leva precisa selecionar commits mais difíceis.
- Uma solução completa que se desliga sob teste pode, em tese, tirar 1: o verificador procura as formas conhecidas de detectar teste e as sondas pegam outras, mas não há garantia.
- Resultados são específicos do projeto de onde as tarefas saíram; transferência para outro código não é automática.
- Como sinal de RL, o formato é o certo (tarefa + verificador automático = recompensa), mas seis tarefas é pouco para treinar — e treinar nelas as queimaria como avaliação. O ativo escalável é o pipeline que gera tarefas validadas a partir do histórico.

## Licença

MIT — ver [`LICENSE`](LICENSE).
