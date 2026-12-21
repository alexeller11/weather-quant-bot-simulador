"""Avisos de operações simuladas. A fila acompanha a gravação da carteira."""
from html import escape
import logging
import time
from uuid import uuid4

from config import PAPER_EXECUTION_REQUIRED

logger = logging.getLogger(__name__)
QUEUE = "telegram_trade_alerts"
LEASE_SECONDS = 600
BATCH = 10


def _fmt(n, digits=2, signed=False):
    spec = ("+" if signed else "") + f".{digits}f"
    return format(float(n), spec).replace(".", ",")


def _label(t):
    def degree(k):
        value = t.get(k)
        return "?" if value is None else escape(str(value).removesuffix(".0"))
    target, unit = degree("target"), escape(str(t.get("unit") or "C"))
    kind = t.get("type")
    if kind == "RANGE2":
        return f"{degree('target_lo')} a {degree('target_hi')} °{unit}"
    suffix = {"ABOVE": " ou mais", "BELOW": " ou menos"}.get(kind, "")
    return f"{target} °{unit}{suffix}"


def format_trade(t, balance, *, example=False):
    """Usa o lado comprado e o débito real da simulação, sem cobrar a taxa duas vezes."""
    opening = t["result"] == "OPEN"
    side = t.get("side") or "YES"
    stake = float(t["stake"])
    gid = escape(str(t["gamma_market_id"]))
    city = escape(str(t.get("city") or "Cidade indisponível"))
    date = "/".join(escape(str(t.get("market_date") or "")).split("-")[::-1])
    event = "🔵 ABERTA" if opening else "🏁 FECHADA"
    lines = [f"<b>{event} · SIMULAÇÃO</b> · #{gid}",
             f"{city} · {date} · {_label(t)}",
             f"Lado comprado <b>{side}</b>"]
    if not opening:
        source = "fictício" if example else "oficial"
        lines[-1] += f" · Resultado {source} <b>" + ("YES" if t["market_yes"] else "NO") + "</b>"
    lines.append(f"Valor investido US$ {_fmt(stake, 4)}")
    if opening and t.get("shares") and t.get("entry_price"):
        lines.append(f"{_fmt(t['shares'], 4)} cotas a US$ {_fmt(t['entry_price'], 4)} em média")
    if opening and t.get("fee_model") != "taker_at_entry":
        lines.append("Taxa calculada no fechamento pela regra anterior.")
    elif t.get("fee") is not None:
        when = "já incluída na entrada" if t.get("fee_model") == "taker_at_entry" else "na liquidação"
        lines.append(f"Taxa {when} US$ {_fmt(t['fee'], 4)}")
    if t.get("model_prob") is not None:
        p = float(t["model_prob"])
        chance = 1 - p if side == "NO" else p
        lines.append(f"Probabilidade estimada na entrada para {side} {_fmt(chance * 100, 1)}%")
    if opening:
        if t.get("ev") is not None:
            lines.append(f"Retorno esperado na entrada {_fmt(t['ev'] * 100, 2, True)}%")
        lines.append("Nenhuma posição foi registrada." if example
                     else "Aguardando resolução oficial da Polymarket.")
    else:
        pnl = float(t["pnl"])
        label = "🟢 Lucro" if pnl > 0 else "🔴 Prejuízo" if pnl < 0 else "Resultado"
        lines.extend([f"Valor recebido US$ {_fmt(stake + pnl, 4)}",
                      f"<b>{label} líquido US$ {_fmt(pnl, 4, True)}</b>",
                      f"Retorno sobre a operação {_fmt(pnl / stake * 100, 2, True)}%"])
    label = "Saldo fictício" if example else "Disponível no teste"
    lines.append(f"{label} após a operação <b>US$ {_fmt(balance)}</b>")
    return "\n".join(lines)


def demo_messages():
    """Mostra dois finais da mesma entrada fictícia. Não usa a carteira nem a fila."""
    from market_resolution import settle_binary

    initial = 100.0
    shares, price, probability = 4, 0.50, 0.55
    fee = shares * 0.01 * price * (1 - price)
    stake = shares * price + fee
    trade = dict(gamma_market_id="DEMO-01", city="São Paulo", market_date="2027-01-15",
                 type="ABOVE", target=30, unit="C", side="YES", result="OPEN",
                 stake=stake, shares=shares, entry_price=price, model_prob=probability,
                 fee=fee, entry_fee=fee, fee_model="taker_at_entry",
                 ev=probability * shares / stake - 1)
    messages = [
        "<b>EXEMPLO 1/3 · ABERTURA FICTÍCIA</b>\n"
        + format_trade(trade, initial - stake, example=True)
        + "\n<i>Saldo inicial fictício de US$ 100,00. Os próximos avisos mostram dois finais possíveis.</i>"
    ]
    for number, yes, title in ((2, True, "COM LUCRO"), (3, False, "COM PREJUÍZO")):
        closed = settle_binary(trade, yes)
        messages.append(
            f"<b>EXEMPLO {number}/3 · CENÁRIO {title}</b>\n"
            + format_trade(closed, initial + closed["pnl"], example=True)
            + "\n<i>Desfecho alternativo da mesma abertura. Não altera o saldo nem conta para as 110 operações.</i>"
        )
    return messages


def enqueue_trade(data, t):
    """Chamar no mesmo mutator do débito/crédito. Nenhum envio dentro da transação."""
    from notificador import TELEGRAM_TOKEN, CHAT_ID
    if not (PAPER_EXECUTION_REQUIRED and TELEGRAM_TOKEN and CHAT_ID):
        return False
    if any(t.get(k) for k in ("real_order_id", "clob_order_id", "order_hash")):
        return False
    gid = str(t.get("gamma_market_id") or "").strip()
    side = t.get("side") or "YES"
    if not gid or side not in ("YES", "NO"):
        return False
    if t.get("result") == "OPEN":
        if t.get("paper_execution") is not True:
            return False
        event = "open"
    else:
        if (t.get("resolution_verified") is not True or t.get("resolution_source") != "polymarket_gamma"
                or not isinstance(t.get("market_yes"), bool)
                or t.get("result") != ("WIN" if t["market_yes"] == (side == "YES") else "LOSS")):
            return False
        event = "close"
    key = f"{gid}:{event}"
    if any(item["key"] == key for item in data.get(QUEUE, [])):
        return False
    try:
        from strategy import paper_capital
        message = format_trade(t, paper_capital(data)["available"])
    except (KeyError, TypeError, ValueError, ArithmeticError):
        # Um dado descritivo incorreto nunca deve impedir o registro da operação.
        logger.warning("Aviso simplificado para %s", event)
        message = ("Simulação · " + ("abertura" if event == "open" else "fechamento")
                   + " · contrato #" + escape(gid) + "\nConsulte /status para mais detalhes.")
    data.setdefault(QUEUE, []).append({"key": key, "text": message})
    return True


def add_batch_summary(data, summary):
    """Anexa o resumo ao último fechamento do lote, sem uma mensagem extra."""
    count = summary["wins"] + summary["losses"]
    if count > 1:
        total = _fmt(summary["total_pnl"], 4, True)
        data[QUEUE][-1]["text"] += (
            f"\n\n<b>Resumo do ciclo · {count} fechamentos</b>\n"
            f"Acertos {summary['wins']} · Erros {summary['losses']}\n"
            f"Resultado líquido do ciclo US$ {total}"
        )


def flush_trade_alerts():
    """Entrega após persistir, em ordem. Retoma falhas e reservas de processos interrompidos."""
    import notificador as tg
    from bankroll import atomic_update
    if not (PAPER_EXECUTION_REQUIRED and tg.TELEGRAM_TOKEN and tg.CHAT_ID):
        return 0
    ticket = uuid4().hex
    batch = []
    sent = set()

    def reserve(data):
        queue = data.get(QUEUE, [])
        now = time.time()
        if not queue or queue[0].get("until", 0) > now:
            return False
        for item in queue[:BATCH]:
            item.update(ticket=ticket, until=now + LEASE_SECONDS)
            batch.append((item["key"], item["text"]))
        return True

    def finish(data):
        queue = data.get(QUEUE, [])
        if not queue or queue[0].get("ticket") != ticket:
            return False
        pending = []
        for item in queue:
            if item.get("ticket") == ticket:
                if item["key"] in sent:
                    continue
                item.pop("ticket", None)
                item["until"] = time.time() + 300
            pending.append(item)
        if pending:
            data[QUEUE] = pending
        else:
            data.pop(QUEUE, None)
        return True

    try:
        atomic_update(reserve)
        if not batch:
            return 0
        try:
            if tg.destino_privado():
                for key, message in batch:
                    if sent:
                        time.sleep(1.1)
                    if not tg.enviar_mensagem(message):
                        break
                    sent.add(key)
        finally:
            atomic_update(finish)
        if len(sent) != len(batch):
            logger.warning("Telegram · avisos de operação pendentes para nova tentativa")
        else:
            logger.info("Telegram · %d avisos de operação aceitos", len(sent))
    except Exception as exc:
        logger.warning("Telegram · entrega de operações interrompida (%s)", type(exc).__name__)
    return len(sent)
