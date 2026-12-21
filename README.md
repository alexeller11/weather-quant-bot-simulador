# Weather Quant Bot · Simulador

**Uma previsão melhor ajuda a pagar um preço melhor?** Este projeto em Python compara previsões de temperatura com preços dos mercados da Polymarket e acompanha as decisões em uma carteira fictícia.

> **Somente simulação.** O programa consulta dados públicos e simula compras. Não usa dinheiro, carteira de criptomoedas ou chaves de negociação. O resultado de uma simulação não garante ganhos futuros.

**[Abrir o painel de demonstração](https://alexeller11.github.io/weather-quant-bot-simulador/)** · [Ver o fluxo de uma operação](docs/como-funciona.md) · [Entender o teste das 110](docs/avaliacao.md)

## Para quem quer conhecer

A demonstração usa **24 operações encerradas e duas abertas, todas inventadas**. Abra a prévia do Telegram no início da página e experimente os filtros por cidade e resultado. O painel de exemplo não consulta nenhuma carteira. A página utiliza bibliotecas gráficas de terceiros pela internet.

| Quero… | Onde começar |
| --- | --- |
| Ver o painel sem instalar nada | [Painel com dados fictícios](docs/index.html) disponível para baixar e abrir no navegador. |
| Entender uma compra e seus custos | [Exemplo com cinco cotas](docs/como-funciona.md) |
| Saber por que é possível acertar muito e perder | [Exemplo com dez operações](docs/avaliacao.md#dez-operações-fictícias) |
| Executar minha própria simulação | [Instalação e configurações](docs/configuracao.md) |
| Receber abertura, fechamento e o resumo das 110 no meu Telegram | [Bot próprio e comandos](docs/configuracao.md#telegram) |
| Estudar ou modificar o código | [Mapa dos módulos e dos testes](docs/arquitetura.md) |

## O que conferir no simulador

- **Carteira do teste.** O painel separa o capital disponível, o valor reservado em posições abertas e o resultado dos contratos que já fecharam. O lucro de versões anteriores fica fora do orçamento do teste.
- **Telegram.** A prévia mostra abertura e dois finais alternativos, com lucro ou prejuízo. Com um bot próprio, use `/exemplos` para repetir a prévia, `/abertas` para consultar posições e `/progresso` para acompanhar a amostra.
- **Qualidade dos dados.** O simulador valida o dia local, a unidade e a estação do contrato. O resultado oficial decide o fechamento. Os limites de risco são conferidos novamente antes de registrar cada posição.

## Início rápido

Use Python 3.12. Baixe o [ZIP do projeto](https://github.com/alexeller11/weather-quant-bot-simulador/archive/refs/heads/main.zip), extraia e abra o terminal na pasta que contém `iniciar.py`. No Windows com PowerShell, execute

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
.\.venv\Scripts\python.exe iniciar.py
```

Na primeira execução, crie o arquivo `.env` apenas se ainda não existir. Acesse [o painel local](http://127.0.0.1:10000) e encerre com **Ctrl + C**. A primeira consulta a dados externos pode levar alguns minutos.

A configuração começa em observação. Para registrar posições simuladas, altere `TRADING_ENABLED=1` no seu `.env`, mantenha `PAPER_EXECUTION_REQUIRED=1` e reinicie. Não há execução de ordens reais. Cada instalação começa com uma carteira própria.

## Como o teste funciona

A estratégia verifica a estação indicada pelo contrato, data local, faixa de temperatura, preço das ofertas e taxas. A probabilidade ajustada combina 25% da estimativa meteorológica com 75% do preço indicativo. Trata-se de uma hipótese de pesquisa. O filtro procura retorno esperado mínimo de 5% após custos. O resultado efetivo pode ser negativo.

O contador usa os **primeiros 110 contratos distintos** da mesma versão, com compra simulada e fechamento oficial confirmado. As posições abertas e anuladas ficam de fora. Ao atingir a meta, o Telegram configurado recebe um resumo. O contador fica limitado a 110 e o acumulado da estratégia continua avançando.

## Privacidade

Esta edição independente contém código, documentação, configurações em branco e testes. Não há vínculo de execução com outra instalação. Não publique `.env`, bancos, relatórios, logs, histórico ou tokens. Não compartilhe o endereço de um painel pessoal sem controle de acesso. Para apresentar o projeto, use a demonstração fictícia.
