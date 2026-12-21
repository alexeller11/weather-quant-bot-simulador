[Voltar ao início](../README.md) · [Arquitetura](arquitetura.md)

# Executar sua própria cópia

## Prévia sem configuração

Abra [a demonstração estática](https://alexeller11.github.io/weather-quant-bot-simulador/) ou baixe o projeto e abra `docs/index.html` no navegador. Nenhuma chave é necessária. O saldo, os contratos, as datas e as confirmações foram criados para ilustrar a interface. O gráfico e o globo usam bibliotecas externas. Com o ambiente instalado, `python demo.py` gera a página novamente, sem usar o histórico local.

## Instalação

O projeto foi testado com Python 3.12. Em Windows, siga o [início rápido](../README.md#início-rápido). Em macOS ou Linux, use o terminal na raiz da cópia extraída.

```bash
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
test -e .env || cp .env.example .env
python iniciar.py
```

Abra [o painel local](http://127.0.0.1:10000). A porta é configurável em `.env`. Se a primeira leitura estiver incompleta, aguarde a conclusão do ciclo. Verifique [a saúde do processo](http://127.0.0.1:10000/api/health) e [os indicadores](http://127.0.0.1:10000/api/stats). O modo local escuta somente no próprio computador.

## Configuração

Edite seu arquivo `.env` em um editor de texto e reinicie para aplicar. Variáveis já definidas pelo sistema têm prioridade sobre o arquivo.

| Variável | Efeito |
| --- | --- |
| `TRADING_ENABLED=0` | Apenas observa o mercado. Pode continuar liquidando posições antigas. |
| `TRADING_ENABLED=1` | Registra compras simuladas quando todos os filtros passam. |
| `PAPER_EXECUTION_REQUIRED=1` | Exige simulação. O iniciador mantém essa proteção ativa. |
| `PERSISTENCE_MODE=local` | Guarda a carteira na pasta da cópia. Não a envie ao GitHub. |
| `PORT=10000` | Porta do painel local. |
| `START_BALANCE=100` | Base simulada em dólares para uma carteira nova. |
| `MAX_OPEN_TRADES=5` | Limite inicial de posições abertas simultâneas. |
| `WEATHERAPI_KEY`, `OPENWEATHERMAP_KEY` | Fontes meteorológicas complementares opcionais. |
| `GROQ_API_KEY` | Conversa livre opcional. Quando configurada, perguntas livres e contexto da simulação são enviados ao provedor. Os comandos do bot dispensam essa chave. |

## Telegram

1. Abra o [@BotFather](https://t.me/BotFather), use `/newbot` e siga o [guia oficial do Telegram](https://core.telegram.org/bots/tutorial). Use um bot próprio dedicado a esta instalação.
2. Em uma conversa privada com o novo bot, envie `/start`. Mantenha o simulador parado durante a consulta abaixo.
3. Salve o token somente no `.env`, em `TELEGRAM_TOKEN`. Para descobrir o identificador da sua conversa sem colocar a chave no histórico do terminal, rode `python meu_chat.py` usando o Python do ambiente virtual. O utilitário exibe o número apenas quando encontra uma única conversa privada com o comando de início.
4. Preencha `CHAT_ID` no mesmo arquivo. Inicie o simulador e envie `/progresso` no Telegram. Se o bot não responder, confira o token, o ID, a conexão e se outra instância está usando o mesmo bot.
5. Para acompanhar novas operações, use o modo de registro simulado. O aviso das 110 depende do processo em execução e do armazenamento persistente. Não requer o Codex.

| Comando | Resposta |
| --- | --- |
| `/exemplos` | Três mensagens fictícias de abertura, lucro e prejuízo, sem alterar o saldo ou o contador. |
| `/abertas` | Entradas, ofertas de compra disponíveis e cenários de cada posição simulada. |
| `/progresso` | Contador, resultado e acertos da amostra. |
| `/status` | Carteira simulada, exposição e posições. |
| `/health` | Saúde do processo e última decisão. |
| `/validacao` | Indicadores de validação mais amplos. |
| `/settlement` | Consulta os resultados oficiais e atualiza posições resolvidas. |
| `/help` | Lista completa. A redefinição da carteira apaga o histórico e exige confirmação. |

Com a simulação em execução e o chat privado configurado, o bot envia um aviso quando grava a abertura e outro após a resolução oficial. O fechamento informa o resultado líquido, o retorno da posição e o capital disponível. A consulta `/abertas` usa a melhor oferta de compra do lado adquirido. Se o livro estiver desatualizado, a oferta aparece como indisponível. A cotação não garante que todas as cotas possam ser vendidas por aquele preço.

Os avisos de operação ficam em uma fila persistente. O serviço tenta entregar os pendentes ao iniciar, após operações e a cada cinco minutos. O campo `pending_trade_alerts` em `/api/health` mostra quantos faltam. O aviso das 110 tem controle próprio de entrega. Uma interrupção entre entrega e confirmação pode causar repetição. Não compartilhe tokens, arquivos de configuração preenchidos nem capturas com o identificador do chat.

## Hospedagem opcional

É possível usar o modelo [render.yaml](../render.yaml) em uma conta própria. A configuração de exemplo apenas observa. Confira plano e custos antes de criar recursos. O servidor web fornece dados de simulação para quem tiver acesso ao endereço. Proteja o acesso antes de guardar histórico pessoal no servidor.

O [Render gratuito](https://render.com/docs/free) pode suspender serviços inativos e descartar o sistema de arquivos local. Para um teste longo, use armazenamento persistente próprio, por exemplo `PERSISTENCE_MODE=postgresql` e `DATABASE_URL` configurada no ambiente do serviço. O suporte opcional a GitHub exige um **repositório privado de dados separado**, credenciais de escopo limitado e uma branch exclusiva inicializada com a sua própria carteira. Nunca use este repositório público como destino de dados.

Não execute duas cópias sobre o mesmo histórico e não reutilize o mesmo token de Telegram em vários processos. O simulador continua exclusivamente fictício após a meta.
