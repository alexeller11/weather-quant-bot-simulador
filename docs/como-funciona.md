[Início](../README.md) · [Avaliação das 110 operações](avaliacao.md)

# Da previsão ao resultado oficial

O bot estuda contratos que fazem uma pergunta sobre a temperatura máxima de um dia. Cada contrato tem dois lados. **YES** representa a ocorrência do evento e **NO** representa o resultado contrário.

## 1. Identificar a medição correta

O nome de uma cidade não basta. Um aeroporto e o centro urbano podem registrar máximas diferentes no mesmo dia. O projeto confere qual estação o contrato especifica, qual é a unidade de temperatura e quando começa e termina o dia local.

Uma faixa também depende da regra de arredondamento. Se um contrato considera graus inteiros arredondados e aceita 48 ou 49 °F, a previsão precisa cobrir os dois valores. As regras de cada mercado determinam os limites.

## 2. Estimar a probabilidade

O bot considera a previsão e sua incerteza. Se a máxima prevista for 30 °C, ainda existe a possibilidade de o termômetro ficar abaixo desse valor. A estratégia compara sua estimativa com a cotação e reduz o peso de divergências que podem refletir excesso de confiança do modelo.

## 3. Consultar as ofertas disponíveis

Suponha que apareça uma cotação de US$ 0,60. As únicas ofertas para uma compra imediata são duas cotas a US$ 0,61 e três a US$ 0,64. Uma simulação que compra as cinco cotas reproduz os dois preços.

| Quantidade | Por cota | Custo |
| --- | ---: | ---: |
| 2 | US$ 0,61 | US$ 1,22 |
| 3 | US$ 0,64 | US$ 1,92 |
| **5** | **US$ 0,628 em média** | **US$ 3,14** |

A cotação indicativa sugeria US$ 3,00. A compra simulada já custaria US$ 0,14 a mais antes das taxas. A Polymarket explica a diferença no [guia do livro de ofertas](https://docs.polymarket.com/concepts/prices-orderbook) e descreve as [taxas aplicáveis](https://docs.polymarket.com/trading/fees).

O sistema também verifica os limites de exposição, a disponibilidade de cotas e a validade dos dados. Uma oportunidade pode ser descartada em qualquer dessas etapas.

## 4. Aguardar a resolução

Uma observação meteorológica ajuda a interpretar o dia, mas o resultado que vale para a análise é a resolução publicada pela Polymarket para aquele contrato.

| Situação | Entra no grupo de 110? |
| --- | --- |
| Analisada e recusada | Não houve compra simulada. |
| Aberta | Aguarda o encerramento. |
| Encerrada sem confirmação ou anulada | Fica fora do grupo. |
| Encerrada, confirmada e elegível | Conta uma vez, independentemente de vitória ou derrota. |

O preço disponível pode mudar durante uma execução real. A simulação não mede todos os efeitos de latência, concorrência entre ordens e liquidez futura.

**Próxima leitura** · [Como interpretar o resultado do teste](avaliacao.md)
