[Início](../README.md) · [Instalação](configuracao.md)

# Onde estudar o código

Cada ciclo percorre os mercados de temperatura, verifica as regras, calcula uma estimativa e simula o custo das ofertas. O ciclo de liquidação é independente. O painel lê o histórico e separa o indicador de cada versão.

| Etapa | Arquivos principais | Para observar |
| --- | --- | --- |
| Inicialização | [iniciar.py](../iniciar.py), [bot.py](../bot.py), [config.py](../config.py) | Modo de observação, agendamento e limites. |
| Contratos | [gamma_parser.py](../gamma_parser.py), [cities.json](../cities.json) | Estação, fuso local, unidade e regra do mercado. |
| Temperatura | [forecast.py](../forecast.py), [station_data.py](../station_data.py), [consensus.py](../consensus.py) | Previsões, observações e divergência entre fontes. |
| Probabilidade | [model.py](../model.py), [strategy.py](../strategy.py), [sigma_calibrator.py](../sigma_calibrator.py), [ml_adjuster.py](../ml_adjuster.py) | Incerteza, intervalos e estimativa ajustada. |
| Seleção e custo | [risk.py](../risk.py), [paper_execution.py](../paper_execution.py) | Limites, preço médio, liquidez e taxa. |
| Registro | [bankroll.py](../bankroll.py), [decision_log.py](../decision_log.py), [github_sync.py](../github_sync.py) | Atualização protegida, motivos de recusa e persistência opcional. |
| Resolução | [settlement.py](../settlement.py), [market_resolution.py](../market_resolution.py), [validacao.py](../validacao.py) | Confirmação do resultado e cálculo líquido. |
| Relatórios | [dashboard.py](../dashboard.py), [analytics](../analytics), [weekly_report.py](../weekly_report.py) | Métricas, gráficos e relatórios. |
| Telegram | [notificador.py](../notificador.py), [milestone_alert.py](../milestone_alert.py), [trade_alerts.py](../trade_alerts.py), [open_positions.py](../open_positions.py) | Chat autorizado, avisos de abertura e fechamento, posições e meta das 110. |
| Pesquisa | [simulate.py](../simulate.py), [strategy_audit.py](../strategy_audit.py), [reliquidar.py](../reliquidar.py) | Reanálise de uma cópia própria do histórico. Os arquivos privados de qualquer instalação ficam de fora. |

O arquivo [real_execution.py](../real_execution.py) contém um diagnóstico e bloqueia a função de execução real. O painel consome os indicadores de `/api/stats`. O contador da versão em `strategy.milestone` mede contratos distintos ordenados pelo fechamento oficial registrado.

## Verificar antes de alterar

Execute na pasta de uma cópia de testes, com o ambiente virtual ativo e sem credenciais.

```bash
python -m unittest discover
python -m unittest -v test_strategy test_milestone_alert test_trade_alerts test_final_audit test_public_demo
python demo.py
```

A suíte local verifica a simulação sem enviar ordens ou mensagens. Os testes com serviços públicos ficam desativados por padrão. O [fluxo de testes](../.github/workflows/testes.yml) permite uma consulta opcional de livro público em memória.

Para comparar outra hipótese, identifique a nova estratégia com uma versão diferente, preserve os custos e use um grupo independente de observações. O teste retrospectivo só conhece oportunidades registradas no histórico. Não reconstrói todas as ofertas do passado.
