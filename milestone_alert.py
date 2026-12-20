"""Aviso do primeiro grupo de simulações no chat privado já configurado."""
import logging
import time
from uuid import uuid4

from bankroll import atomic_update
from config import PAPER_EXECUTION_REQUIRED, TRADING_ENABLED
from strategy import VERSION, MILESTONE_TARGET, forward_summary

logger = logging.getLogger(__name__)
KEY = f"{VERSION}:{MILESTONE_TARGET}"
LEASE_SECONDS = 600


def _number(value, places=2):
    return f"{value:.{places}f}".replace(".", ",")


def format_progress(m):
    """Mesmo grupo e mesmos custos do painel, sem depender do saldo legado."""
    title = "Teste concluído" if m["completed"] else "Teste em andamento"
    lines = [f"<b>{title} · SIMULAÇÃO</b>",
             f"{m['count']} de {m['target']} operações verificadas · faltam {m['remaining']}"]
    if m["count"]:
        first, last = ["/".join(m[k][:10].split("-")[::-1]) for k in ("first_entry", "last_exit")]
        label = "Lucro" if m["pnl"] > 0 else "Prejuízo" if m["pnl"] < 0 else "Resultado"
        lines.extend([
            f"{first} a {last} (UTC)",
            f"{m['wins']} vitórias e {m['losses']} derrotas · {_number(m['win_pct'])}% de acerto",
            f"Volume simulado de US$ {_number(m['volume'])}",
            f"<b>{label} líquido de US$ {_number(abs(m['pnl']))}</b>",
            f"Retorno sobre o volume de {_number(m['roi_pct'])}%",
        ])
        if m["brier_count"]:
            lines.append(f"Erro de Brier em {m['brier_count']} pares (menor é melhor)\n"
                         f"Estratégia {_number(m['brier_model_prob'], 4)} · mercado {_number(m['brier_market_price'], 4)}")
    if m["completed"]:
        lines.append("Vamos analisar a amostra? O resultado não garante lucro futuro.")
    lines.append("Somente simulação. Nenhuma ordem real.")
    return "\n".join(lines)


def notify_milestone():
    """Reserva persistente, chamada de rede fora do lock, confirmação após sucesso."""
    import notificador as tg
    if not (PAPER_EXECUTION_REQUIRED and TRADING_ENABLED and tg.TELEGRAM_TOKEN and tg.CHAT_ID):
        return False
    ticket = uuid4().hex
    message = None

    def reserve(data):
        nonlocal message
        state = data.get("telegram_milestones", {}).get(KEY, {})
        if state.get("sent") or state.get("until", 0) > time.time():
            return False
        m = forward_summary(data.get("history", []))["milestone"]
        if not m["completed"]:
            return False
        message = format_progress(m)
        data.setdefault("telegram_milestones", {})[KEY] = {
            "ticket": ticket, "until": time.time() + LEASE_SECONDS}
        return True

    def finish(data):
        state = data.get("telegram_milestones", {}).get(KEY, {})
        if state.get("ticket") != ticket:
            return False
        data["telegram_milestones"][KEY] = ({"sent": True, "sent_at": time.time()}
                                           if delivered else {"until": time.time() + LEASE_SECONDS})
        return True

    try:
        atomic_update(reserve)
        if message is None:
            return False
        delivered = False
        try:
            delivered = tg.destino_privado() and tg.enviar_mensagem(message)
        finally:
            atomic_update(finish)
        if delivered:
            logger.info("Telegram · resultado da amostra entregue (%s)", KEY)
        else:
            logger.warning("Telegram · aviso pendente para a próxima liquidação (%s)", KEY)
        return delivered
    except Exception as exc:
        logger.warning("Aviso da amostra pendente (%s)", type(exc).__name__)
        return False
