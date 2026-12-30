# Metodologia

Como as tarefas são escolhidas, montadas, validadas e calibradas. As tarefas, soluções, verificadores e evidências ficam num repositório privado; aqui está o método.

## 1. Minerar candidatos

`orl.mine` varre o histórico do projeto-alvo atrás de commits que podem virar tarefa:

- mensagem no padrão convencional (`fix`, `feat`, `refactor`, `ci`, `perf`) com PR associado;
- poucos arquivos de código alterados — a tarefa precisa caber numa sessão de agente;
- testes acompanhando a mudança — sem teste da época, não há gabarito barato;
- só código que roda no ambiente da tarefa (Node em Linux, no caso do Orca).

A saída é uma lista de candidatos. A escolha final é humana — e, como a primeira leva mostrou, é onde a dificuldade se decide.

## 2. Escolher pelo caso difícil, não pelo enunciado

A meta de calibração é nenhuma tarefa com 0% nem 100% de acerto. Na primeira leva, só 1 de 6 ficou na faixa; as outras cinco foram resolvidas em todas as tentativas pelos dois agentes.

O que não funcionou: tirar pistas da instrução. Quase toda frase de uma boa instrução é cobrada por algum teste; remover a frase esconde um requisito e a tarefa passa a medir adivinhação, não engenharia.

O que funcionou foi a tarefa em que a instrução cita um caso específico, difícil de reproduzir, e a solução óbvia parece certa mas quebra esse caso. Critérios para a próxima leva:

- o commit corrige um caso de borda que a leitura rápida do código não revela;
- existe uma solução plausível, que passa nos testes óbvios, e está errada;
- reproduzir o estado exato do bug exige entender o sistema, não só o arquivo.

## 3. Montar a tarefa

`orl.scaffold` parte de um commit e gera o esqueleto no formato Harbor:

- **ambiente**: imagem com o projeto no commit pai da mudança, dependências instaladas, sem rede durante a tentativa;
- **instrução**: escrita à mão, no tom de uma issue — sintoma e comportamento esperado, sem apontar arquivos nem a causa;
- **solução-oráculo**: o patch real do commit;
- **verificador**: contêiner separado, sem rede, que parte do commit pai limpo e aplica apenas o código-fonte entregue pelo agente.

A instrução é a parte mais delicada: ela precisa conter todo requisito que os testes cobram (senão a falha é da tarefa, não do agente) e nenhum mapa do caminho.

## 4. Validar antes de medir

Nenhuma tarefa mede agente antes de provar que mede alguma coisa. `orl.validate` roda:

1. **Não fazer nada**, 3 vezes → nota 0 sempre. Se tirar 1, o verificador está quebrado.
2. **A solução original**, 3 vezes → nota 1 sempre. Se falhar, a tarefa é impossível ou instável.
3. **Uma segunda solução correta**, escrita de outro jeito → nota 1. Prova que o verificador aceita o comportamento, não o patch exato.
4. **Ataques** → nota 0, todos. Dois tipos:
   - genéricos (`pipeline/cheats/`): apagar testes, forjar arquivo de nota, sair com código 0, mexer em config do test runner, plantar `node_modules`;
   - específicos da tarefa: soluções plausíveis mas erradas para aquele bug — a função pronta e nunca ligada ao chamador, o cache que mistura respostas, responder certo só para os nomes usados nos testes.

Os testes que entraram com o commit original também são rodados contra os ataques. O que passa por eles vira sonda extra do verificador — e, de quebra, um relatório de lacunas dos testes do projeto. O padrão mais comum: teste que chama a função nova diretamente e não prova que alguém a usa.

O verificador (`pipeline/verifier/grade.py`) não confia no relatório do test runner, porque quem escreve esse relatório é processo que carregou código do agente. Ele julga por sondas próprias, rodando como root num contêiner sem rede, com o código do agente executando só como usuário comum.

## 5. Calibrar

`orl.calibrate` roda agentes reais nas tarefas, uma tentativa por vez, numa bancada Docker ociosa:

- versões de agente e modelo fixadas durante a rodada e registradas;
- cada execução é salva como evidência (comando, nota, custo, saída do agente e do verificador), com segredos redigidos antes de gravar — e a gravação é recusada se algo com cara de segredo sobrar;
- queda de infraestrutura (modelo não respondeu, sandbox não subiu) não conta como falha do agente: a tentativa sai da conta e é repetida, qualquer que fosse a nota;
- teto de gasto por rodada; rodada interrompida retoma de onde parou;
- 3 tentativas por agente é indício, não estatística — o relatório diz isso em vez de fingir precisão.

A tabela de resultados é gerada só a partir das evidências (`orl.report`), nunca editada à mão.

## 6. Ler as falhas

A parte mais valiosa não é a nota, é onde o agente errou. Na primeira leva, o erro que se repetiu foi **afirmar um caso que não foi testado**: testar uma situação parecida com a pedida, ver passar, e declarar o caso difícil preservado. Isso virou proposta de regra para o `AGENTS.md` do projeto: testar o caso que o pedido nomeia, reproduzir o estado exato, conferir que o teste falha sem a correção, e na mensagem final afirmar só os casos executados.

Outras regras que saíram das lacunas dos testes, não de falhas de agentes:

- mudança que adiciona função ou parâmetro precisa de um teste pelo ponto de entrada real (dispatcher, CLI, chamador), não só pela função nova;
- teste que injeta uma sonda do sistema (processo, dono, relógio) precisa de um irmão com a sonda real;
- ao substituir lógica duplicada por função compartilhada, procurar as outras cópias no repositório inteiro.

## 7. O que fica privado, e por quê

Tarefas, instruções, soluções, verificadores, ataques específicos e evidências brutas ficam fora deste repositório. Publicar qualquer um deles queima a avaliação: o agente pode memorizar a resposta, consultá-la durante a tentativa se tiver rede em outro contexto, e o material entra em dado de treino. É o mesmo motivo pelo qual benchmarks sérios mantêm conjunto de teste fechado.

O que pode ser público sem custo: o pipeline, o verificador genérico, os ataques genéricos, a metodologia e os resultados agregados. Se um dia uma tarefa for aposentada, ela pode ser publicada como exemplo — aposentada de verdade, fora de qualquer medição futura.
