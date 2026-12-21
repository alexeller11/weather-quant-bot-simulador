"""Relatório privado de posições simuladas. Nunca executa ou liquida ordens."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from html import escape
import logging
import math
import time

import requests

from config import PAPER_MAX_BOOK_AGE_SECONDS
from market_resolution import settle_binary
from paper_execution import fetch_order_book
from trade_alerts import _fmt, _label

logger = logging.getLogger(__name__)


def best_bid(trade):
    """Referência no lado comprado, sem presumir liquidez para vender a posição."""
    side = trade["side"]
    token = str(trade.get("clob_token_id") or "")
    if not token or token != str(trade.get(side.lower() + "_token_id") or ""):
        return None
    try:
        book = fetch_order_book(token)
        if not isinstance(book, dict) or str(book.get("asset_id")) != token:
            return None
        ts = float(book["timestamp"])
        if ts > 10**12:
            ts /= 1000
        if not -5 <= time.time() - ts <= PAPER_MAX_BOOK_AGE_SECONDS:
            return None
        bids = [(float(b["price"]), float(b["size"])) for b in book["bids"]]
        return max((p for p, qty in bids if 0 < p < 1 and math.isfinite(qty) and qty > 0), default=None)
    except (requests.RequestException, ValueError, KeyError, TypeError, OverflowError):
        return None


def open_report(history):
    positions = [t for t in history if t.get("result") == "OPEN"
                 and t.get("paper_execution") is True and t.get("side") in ("YES", "NO")
                 and not any(t.get(k) for k in ("real_order_id", "clob_order_id", "order_hash"))]
    if not positions:
        return "Nenhuma posição simulada em aberto."
    exposure = math.fsum(float(t["stake"]) for t in positions)
    with ThreadPoolExecutor(max_workers=5) as executor:
        quotes = list(executor.map(best_bid, positions))
    logger.info("Telegram · relatório de abertas · posições=%d cotações=%d",
                len(positions), sum(x is not None for x in quotes))
    now = datetime.now(timezone.utc).strftime("%d/%m/%Y às %Hh%M UTC")
    sections = [f"<b>🔵 {len(positions)} em aberto · SIMULAÇÃO</b>\n"
                f"{now} · Exposição de US$ {_fmt(exposure)}"]
    for t, quote in zip(positions, quotes):
        where = escape(str(t["city"]))
        date = "/".join(str(t["market_date"]).split("-")[::-1])
        side = t["side"]
        win = settle_binary(t, side == "YES")["pnl"]
        loss = -float(t["stake"])
        bid = "indisponível" if quote is None else "US$ " + _fmt(quote, 4)
        sections.append(
            f"<b>{where} · {escape(date)} · {side}</b> · #{escape(str(t['gamma_market_id']))}\n"
            f"Máxima de {_label(t)} · US$ {_fmt(t['stake'], 4)} investidos\n"
            f"Entrada por cota US$ {_fmt(t['entry_price'], 4)} · Melhor oferta de compra {bid}\n"
            f"Se acertar <b>US$ {_fmt(win, 2, True)}</b> · Se errar US$ {_fmt(loss, 2, True)}"
        )
    sections.append("<i>NO ganha se a condição de temperatura não ocorrer. "
                    "As ofertas são referências do livro, sem garantia de venda. "
                    "Os valores de acerto e erro são cenários líquidos pelas regras de cada entrada. "
                    "Aguardando resultado oficial.</i>")
    return "\n\n".join(sections)
