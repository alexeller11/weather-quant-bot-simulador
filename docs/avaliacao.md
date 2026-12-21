[Início](../README.md) · [Como funciona](como-funciona.md)

# Como avaliar as 110 operações

A proposta é avaliar uma versão da estratégia com decisões novas, registradas antes de conhecer os resultados. Os exemplos abaixo mostram como interpretar o teste. Os números são fictícios.

## Quem entra na análise

- O grupo começa em zero na nova versão. Operações de versões anteriores ficam de fora, mesmo quando encerradas mais tarde.
- Cada contrato precisa ter uma entrada simulada, um custo válido e um resultado oficial compatível com o lado escolhido.
- Os primeiros 110 contratos distintos são selecionados pela ordem de fechamento registrada pelo bot. Em caso de empate, valem o horário da entrada e o identificador do contrato.
- A operação 111 e as seguintes continuam no acumulado da versão. Elas ficam fora da primeira avaliação.

A meta de 110 define um momento para revisar os resultados. Ela não prova que o desempenho se repetirá nem ativa operações com dinheiro real.

## Dez operações fictícias

Imagine dez compras simuladas com custo total de US$ 0,80 cada, já incluídas as taxas. Cada acerto paga US$ 1,00 e cada erro paga zero.

| Resultado | Conta | Efeito líquido |
| --- | --- | ---: |
| 7 acertos | 7 × US$ 0,20 | +US$ 1,40 |
| 3 erros | 3 × US$ 0,80 de perda | −US$ 2,40 |
| **10 compras** | **US$ 8,00 de volume** | **−US$ 1,00** |

Mesmo com **70% de acerto**, o retorno foi **−12,5%**. O preço de compra determina quanto se pode ganhar e quanto se perde a cada erro.

## Capital e controle de risco

O orçamento do teste começa pelo menor valor entre o saldo inicial registrado e `START_BALANCE`. O disponível soma o resultado líquido confirmado da estratégia atual e subtrai o custo de todas as posições abertas, até o limite do caixa da carteira. Por exemplo, com US$ 100 de base, US$ 3 de lucro confirmado e US$ 8 em aberto, há US$ 95 disponíveis se o caixa for suficiente. Uma posição aberta reserva dinheiro até a liquidação.

O bot ordena as perdas pela hora de fechamento. O limite diário usa UTC e interrompe entradas ao atingir o valor definido. O sistema confere os limites individuais, por evento, de exposição e de número de posições antes de gravar uma nova compra simulada.

## Como ler o relatório

| Indicador | Interpretação |
| --- | --- |
| Período | Da entrada mais antiga do grupo até seu último fechamento. |
| Taxa de acerto | Vitórias divididas pelo número de operações verificadas. |
| Volume | Soma dos custos de entrada. O mesmo capital pode ser reutilizado. |
| Resultado líquido | Pagamentos recebidos menos os custos simulados, com cada taxa descontada uma vez. |
| Retorno sobre o volume | Resultado líquido dividido pelo volume, em porcentagem. |
| Líquido por cota | Resultado líquido dividido pelo total de cotas fechadas, multiplicado por 100 para exibir centavos de dólar. |
| Erro de Brier | Média dos erros quadráticos entre a chance prevista de YES e o resultado oficial, com 1 para YES e 0 para NO. Quanto menor, melhor. |

Por exemplo, se o resultado for YES, uma previsão de 80% tem erro quadrático de 0,04 e uma de 60% tem erro de 0,16. A comparação usa apenas os contratos com as duas estimativas disponíveis. A [referência do scikit-learn](https://scikit-learn.org/stable/modules/model_evaluation.html#brier-score-loss) detalha a medida.

## Perguntas para a revisão

1. O resultado continuou positivo depois de todos os custos?
2. Qual foi o erro da estratégia em relação ao preço do mercado, considerando os mesmos contratos?
3. Uma única cidade ou semana concentrou a maior parte do resultado?
4. O que acontece ao separar os lados YES e NO e os contratos de faixa e temperatura exata?
5. Quantas semanas e condições meteorológicas diferentes estão representadas?

Vários contratos podem depender do mesmo dia de calor. Por isso, 110 operações podem representar menos de 110 situações meteorológicas independentes. A análise deve registrar essa limitação mesmo que o resultado líquido seja positivo.
