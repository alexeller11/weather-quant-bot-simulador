"""Market resolution."""
import json
import logging
import math
from decimal import Decimal, InvalidOperation

import requests

logger = logging.getLogger(__name__)
GAMMA_MARKET_URL = "https://gamma-api.polymarket.com/markets/{}"


def parse_resolution(market, expected_id):
    """Aceita apenas um resultado binário final do mercado solicitado."""
    if not isinstance(market, dict) or str(market.get("id")) != str(expected_id):
        return None
    if market.get("closed") is not True:
        return None
    version = str(market.get("version") or "v1").lower()
    uma = str(market.get("umaResolutionStatus") or "").strip().lower()
    if version == "v2":
        # O protocolo V2 não usa o oráculo UMA. Exigir a confirmação explícita da Gamma.
        if market.get("automaticallyResolved") is not True or uma not in ("", "resolved"):
            return None
    elif version != "v1" or uma != "resolved":
        return None
    try:
        labels, prices = market["outcomes"], market["outcomePrices"]
        if isinstance(labels, str):
            labels = json.loads(labels)
        if isinstance(prices, str):
            prices = json.loads(prices, parse_float=Decimal)
        if not isinstance(labels, list) or not isinstance(prices, list):
            return None
        if len(labels) != 2 or len(prices) != 2:
            return None
        labels = [str(v).strip().upper() for v in labels]
        prices = [Decimal(str(v)) for v in prices]
        if set(labels) != {"YES", "NO"} or set(prices) != {0, 1}:
            return None
        return labels[prices.index(1)]
    except (ValueError, KeyError, TypeError, InvalidOperation):
        return None


def fetch_market(gamma_market_id):
    gid = str(gamma_market_id or "").strip()
    if not gid.isascii() or not gid.isdigit():
        return None
    try:
        response = requests.get(GAMMA_MARKET_URL.format(gid), timeout=10)
        response.raise_for_status()
        market = response.json()
        return market if isinstance(market, dict) and str(market.get("id")) == gid else None
    except (requests.RequestException, ValueError) as exc:
        logger.warning("Gamma indisponível para %s: %s", gid, exc)
        return None


def fetch_market_resolution(gamma_market_id):
    return parse_resolution(fetch_market(gamma_market_id), gamma_market_id)


def fetch_history_markets(ids):
    """Busca IDs em lotes na Gamma. Confere IDs e consulta omissões individualmente."""
    results = {}
    ids = sorted(set(ids))
    for i in range(0, len(ids), 25):
        chunk = ids[i:i+25]
        try:
            response = requests.get(GAMMA_MARKET_URL.format("").rstrip("/"),
                                    params={"id": chunk, "limit": len(chunk), "closed": "true"}, timeout=15)
            response.raise_for_status()
            markets = response.json()
            if isinstance(markets, list):
                for m in markets:
                    if isinstance(m, dict) and str(m.get("id")) in chunk:
                        results[str(m["id"])] = m
        except (requests.RequestException, ValueError) as exc:
            logger.warning("Lote da Gamma indisponível: %s", exc)
        for gid in chunk:
            if gid not in results:
                results[gid] = fetch_market(gid)
    return results


def settle_binary(trade, market_yes):
    """Paga as cotas do lado vencedor, descontando a taxa simulada."""
    from config import FEE_RATE

    stake = float(trade["stake"])
    if not math.isfinite(stake) or stake <= 0:
        raise ValueError("Stake inválido")
    side = str(trade.get("side") or "YES").upper()
    if side not in ("YES", "NO") or not isinstance(market_yes, bool):
        raise ValueError("Lado ou resolução inválida")
    won = market_yes == (side == "YES")
    gross = 0.0
    if won:
        if trade.get("shares"):
            gross = float(trade["shares"])
        else:
            price = trade.get("entry_price")
            if not price:
                price = float(trade["market_price"])
                if side == "NO":
                    price = 1 - price
            if not 0 < float(price) < 1:
                raise ValueError("Preço de entrada inválido")
            gross = stake / float(price)
        if not math.isfinite(gross) or gross <= 0:
            raise ValueError("Cotas inválidas")
    if trade.get("fee_model") == "taker_at_entry":
        # O débito inicial inclui a taxa. Paga-se uma unidade por cota vencedora.
        fee = float(trade["entry_fee"])
        if not 0 <= fee < stake:
            raise ValueError("Taxa de entrada inválida")
        return dict(trade, result="WIN" if won else "LOSS", market_yes=market_yes,
                    fee=fee, pnl=round(gross - stake, 4))
    # Preservar a hipótese original em posições históricas sem dados de taxa.
    fee = round(gross * FEE_RATE, 4)
    return dict(trade, result="WIN" if won else "LOSS", market_yes=market_yes,
                fee=fee, pnl=round(gross - stake - fee, 4))
