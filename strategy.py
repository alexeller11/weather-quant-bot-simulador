"""Probabilidades usadas para dimensionar e avaliar novas entradas simuladas."""
import math
from datetime import datetime, timezone

VERSION = "paper-station-v2"
# Hipótese conservadora para teste prospectivo, sem ajuste nos meses de validação.
MODEL_WEIGHT = .25
MILESTONE_TARGET = 110


def anchored_yes(raw_yes, market_yes):
    """Reduz a diferença modelo-mercado antes de dimensionar a posição."""
    if not (0 <= raw_yes <= 1 and 0 < market_yes < 1):
        raise ValueError("Probabilidade ou preço inválido")
    return market_yes + MODEL_WEIGHT * (raw_yes - market_yes)


def net_estimate(raw_yes, market_yes, side, cost_per_share):
    """Avalia o lado comprado pelo custo com taxa já debitada."""
    if side not in ("YES", "NO") or not 0 < cost_per_share < 1:
        raise ValueError("Lado ou custo inválido")
    adjusted = anchored_yes(raw_yes, market_yes)
    chance = adjusted if side == "YES" else 1 - adjusted
    ev = chance / cost_per_share - 1
    if not math.isfinite(ev):
        raise ValueError("Retorno esperado inválido")
    return adjusted, chance, ev


def _instant(value):
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            return dt.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        pass
    return None


def current_paper(t):
    return (isinstance(t, dict) and t.get("strategy_version") == VERSION
            and t.get("paper_execution") is True and t.get("paper_execution_ok") is not False
            and not any(t.get(k) for k in ("real_order_id", "clob_order_id", "order_hash")))


def _probability(value):
    try:
        p = float(value)
        return p if 0 <= p <= 1 else None
    except (TypeError, ValueError, OverflowError):
        return None


def verified_trades(history):
    """Conjunto único, em ordem de fechamento, compartilhado pelo teste e relatórios."""
    from validacao import fechado_verificado
    from market_resolution import settle_binary

    eligible = []
    for t in history:
        if not current_paper(t) or not fechado_verificado(t):
            continue
        entry, end = _instant(t.get("entry_time")), _instant(t.get("exit_time"))
        gid = str(t["gamma_market_id"]).strip()
        if not gid.isascii() or not gid.isdigit() or not entry or not end or end < entry:
            continue
        try:
            cost, pnl = float(t["stake"]), float(t["pnl"])
            if not (cost > 0 and math.isfinite(cost) and math.isfinite(pnl)):
                continue
            if t.get("fee_model") == "taker_at_entry":
                if not t.get("shares") or settle_binary(t, t["market_yes"])["pnl"] != pnl:
                    continue
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        eligible.append((end, entry, gid, t))
    eligible.sort(key=lambda row: row[:3])
    unique = {}
    for _, _, gid, t in eligible:
        unique.setdefault(gid, t)
    return list(unique.values())


def paper_capital(data):
    """Orçamento prospectivo para Kelly. Nunca altera a carteira histórica."""
    from config import START_BALANCE

    history = data.get("history", [])
    base = min(float(data.get("start_balance", START_BALANCE)), START_BALANCE)
    cash = float(data.get("balance", 0))
    reserved = [float(t["stake"]) for t in history if t.get("result") == "OPEN"]
    if not (math.isfinite(base) and base > 0 and math.isfinite(cash)
            and all(math.isfinite(s) and s > 0 for s in reserved)):
        raise ValueError("Capital ou exposição inválidos")
    pnl = math.fsum(float(t["pnl"]) for t in verified_trades(history))
    return dict(base=base, available=round(max(0, min(cash, base + pnl - math.fsum(reserved))), 4))


def _milestone(closed):
    """Primeiras liquidações verificadas da versão. Somente leitura."""
    trades = closed[:MILESTONE_TARGET]
    count = len(trades)
    wins = sum(t["result"] == "WIN" for t in trades)
    volume = round(math.fsum(float(t["stake"]) for t in trades), 4)
    pnl = round(math.fsum(float(t["pnl"]) for t in trades), 4) if count else None
    result = dict(target=MILESTONE_TARGET, count=count, remaining=MILESTONE_TARGET - count,
                  completed=count == MILESTONE_TARGET,
                  first_entry=min(_instant(t["entry_time"]) for t in trades).isoformat() if count else None,
                  last_exit=_instant(trades[-1]["exit_time"]).isoformat() if count else None,
                  wins=wins, losses=count-wins, win_pct=round(100*wins/count, 2) if count else None,
                  volume=volume, pnl=pnl, roi_pct=round(100*pnl/volume, 2) if volume else None)
    # Use exatamente os mesmos contratos para comparar os dois erros.
    paired = [t for t in trades if _probability(t.get("model_prob")) is not None
              and _probability(t.get("market_price")) is not None]
    result["brier_count"] = len(paired)
    for field in ("model_prob", "market_price"):
        errors = [(float(t[field]) - int(t["market_yes"])) ** 2 for t in paired]
        result["brier_" + field] = round(math.fsum(errors) / len(errors), 5) if errors else None
    return result


def forward_summary(history):
    """Acompanha decisões novas e verificadas, sem atribuir o legado a esta versão."""
    current = [t for t in history if current_paper(t)]
    closed = verified_trades(current)
    result = dict(version=VERSION, model_weight=MODEL_WEIGHT, milestone=_milestone(closed),
                  open=sum(t.get("result") == "OPEN" for t in current),
                  verified=len(closed), wins=sum(t["result"] == "WIN" for t in closed),
                  pnl=round(math.fsum(float(t["pnl"]) for t in closed), 4) if closed else None)
    for field in ("raw_model_prob", "model_prob", "market_price"):
        errors = [(float(t[field]) - int(t["market_yes"])) ** 2
                  for t in closed if _probability(t.get(field)) is not None]
        result["brier_" + field] = round(sum(errors) / len(errors), 5) if errors else None
    return result
