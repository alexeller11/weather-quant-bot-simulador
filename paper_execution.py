#!/usr/bin/env python3
"""
paper_execution.py — execução simulada contra o order book real da Polymarket.

Nao assina nem envia ordens. O modulo apenas busca o book CLOB publico e
simula uma compra marketable atravessando asks reais para estimar fill,
preco medio, slippage e liquidez executavel.
"""

import math
import time
from dataclasses import dataclass
from typing import Dict, List, Optional

import requests

from config import (
    ORDERBOOK_TIMEOUT,
    PAPER_MAX_BOOK_AGE_SECONDS,
    PAPER_MAX_SLIPPAGE,
    PAPER_MIN_FILL_RATIO,
)


CLOB_BOOK_URL = "https://clob.polymarket.com/book"


@dataclass
class PaperExecution:
    ok: bool
    reason: str
    side: str
    token_id: str = ""
    requested_stake: float = 0.0
    filled_cost: float = 0.0
    shares: float = 0.0
    avg_price: float = 0.0
    best_ask: Optional[float] = None
    slippage: float = 0.0
    fill_ratio: float = 0.0
    levels_used: int = 0
    book_ts: float = 0.0
    entry_fee: float = 0.0
    taker_rate: float = 0.0

    def as_trade_fields(self) -> Dict:
        return {
            "paper_execution": True,
            "paper_execution_ok": self.ok,
            "paper_execution_reason": self.reason,
            "clob_token_id": self.token_id,
            "requested_stake": round(self.requested_stake, 4),
            "filled_cost": round(self.filled_cost, 4),
            "fee_model": "taker_at_entry",
            "entry_fee": round(self.entry_fee, 4),
            "taker_rate": self.taker_rate,
            "avg_entry_price": round(self.avg_price, 4),
            "best_ask": round(self.best_ask, 4) if self.best_ask is not None else None,
            "slippage": round(self.slippage, 4),
            "fill_ratio": round(self.fill_ratio, 4),
            "book_levels_used": self.levels_used,
            "orderbook_ts": self.book_ts,
        }


def _to_float(value, default=None):
    try:
        if value in (None, ""):
            return default
        return float(value)
    except Exception:
        return default


def _book_levels(book: Dict) -> List[Dict[str, float]]:
    asks = book.get("asks") or []
    levels = []
    for raw in asks:
        price = _to_float(raw.get("price") if isinstance(raw, dict) else None)
        size = _to_float(raw.get("size") if isinstance(raw, dict) else None)
        if price is None or size is None:
            continue
        if not 0 < price < 1 or not math.isfinite(size) or size <= 0:
            continue
        levels.append({"price": price, "size": size})
    return sorted(levels, key=lambda level: level["price"])


def fetch_order_book(token_id: str) -> Dict:
    resp = requests.get(
        CLOB_BOOK_URL,
        params={"token_id": str(token_id)},
        timeout=ORDERBOOK_TIMEOUT,
    )
    resp.raise_for_status()
    return resp.json()


def simulate_buy_from_levels(
    levels: List[Dict[str, float]],
    stake: float,
    token_id: str = "",
    side: str = "YES",
    taker_rate: float = 0.0,
) -> PaperExecution:
    requested = _to_float(stake, 0.0)
    if not (math.isfinite(requested) and requested > 0 and side in ("YES", "NO")
            and 0 <= taker_rate <= 1):
        return PaperExecution(False, "entrada inválida", side=side, token_id=token_id)
    if not (0 < PAPER_MIN_FILL_RATIO <= 1 and 0 <= PAPER_MAX_SLIPPAGE < 1):
        return PaperExecution(False, "limites de execução inválidos", side=side, token_id=token_id)
    levels = _book_levels({"asks": levels})
    if not levels:
        return PaperExecution(False, "order book sem asks", side=side, token_id=token_id, requested_stake=requested)

    remaining = requested
    notional = shares = entry_fee = 0.0
    used = 0
    best_ask = levels[0]["price"]
    for level in levels:
        price = level["price"]
        if price - best_ask > PAPER_MAX_SLIPPAGE + 1e-12:
            break
        # A taxa faz parte do orçamento, inclusive se a posição perder.
        fee_per_share = taker_rate * price * (1 - price)
        take = min(level["size"], remaining / (price + fee_per_share))
        notional += take * price
        entry_fee += take * fee_per_share
        shares += take
        remaining = requested - notional - entry_fee
        used += 1
        if remaining <= 1e-9:
            break

    filled_cost = notional + entry_fee
    fill_ratio = filled_cost / requested
    avg_price = notional / shares if shares > 0 else 0.0
    slippage = max(0.0, avg_price - best_ask)
    if (not all(math.isfinite(v) for v in (shares, avg_price, filled_cost, entry_fee))
            or not 0 < avg_price < 1 or filled_cost > requested + 1e-9
            or fill_ratio + 1e-12 < PAPER_MIN_FILL_RATIO):
        return PaperExecution(False, f"fill insuficiente ({fill_ratio:.1%})", side=side,
                              token_id=token_id, requested_stake=requested, filled_cost=filled_cost,
                              shares=shares, avg_price=avg_price, best_ask=best_ask,
                              slippage=slippage, fill_ratio=fill_ratio, levels_used=used)
    return PaperExecution(
        True,
        "filled",
        side=side,
        token_id=token_id,
        requested_stake=requested,
        filled_cost=filled_cost,
        shares=shares,
        avg_price=avg_price,
        best_ask=best_ask,
        slippage=slippage,
        fill_ratio=fill_ratio,
        levels_used=used,
        book_ts=time.time(),
        entry_fee=entry_fee,
        taker_rate=taker_rate,
    )


def simulate_paper_buy(market: Dict, side: str, stake: float) -> PaperExecution:
    side = str(side or "").upper()
    token_key = "yes_token_id" if side == "YES" else "no_token_id"
    token_id = str(market.get(token_key) or "").strip()
    rate = _to_float(market.get("taker_rate"))
    if (side not in ("YES", "NO") or not token_id or rate is None or not 0 <= rate <= 1
            or not 0 < _to_float(stake, 0) < math.inf):
        return PaperExecution(False, "lado, token, taxa ou valor inválido", side=side)
    try:
        book = fetch_order_book(token_id)
    except (requests.RequestException, ValueError):
        return PaperExecution(False, "livro indisponível", side=side, token_id=token_id)
    if (not isinstance(book, dict) or str(book.get("asset_id")) != token_id
            or not isinstance(book.get("asks"), list)):
        return PaperExecution(False, "livro inválido ou de outro ativo", side=side, token_id=token_id)
    timestamp = _to_float(book.get("timestamp"), 0.0)
    if timestamp > 10**12:  # Alguns livros publicam milissegundos.
        timestamp /= 1000
    if not -5 <= time.time() - timestamp <= PAPER_MAX_BOOK_AGE_SECONDS:
        return PaperExecution(False, "livro desatualizado ou sem data", side=side, token_id=token_id)
    minimum = _to_float(book.get("min_order_size"))
    if minimum is None or not 0 < minimum < math.inf:
        return PaperExecution(False, "mínimo do livro inválido", side=side, token_id=token_id)
    result = simulate_buy_from_levels(book["asks"], stake, token_id, side, rate)
    result.book_ts = timestamp
    if result.ok and result.shares + 1e-10 < minimum:
        result.ok = False
        result.reason = "abaixo do mínimo de cotas do livro"
    return result
