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


def _milestone(closed):
    """Primeiras liquidações verificadas da versão. Somente leitura."""
    eligible = []
    for t in closed:
        entry, end = _instant(t.get("entry_time")), _instant(t.get("exit_time"))
        gid = str(t["gamma_market_id"]).strip()
        if not gid or not entry or not end or end < entry:
            continue
        try:
            cost, pnl = float(t["stake"]), float(t["pnl"])
        except (KeyError, TypeError, ValueError):
            continue
        if cost > 0 and math.isfinite(cost) and math.isfinite(pnl):
            eligible.append((end, entry, gid, t))
    eligible.sort(key=lambda row: row[:3])
    sample, seen = [], set()
    for record in eligible:
        gid = record[2]
        if gid not in seen:
            sample.append(record)
            seen.add(gid)
            if len(sample) == MILESTONE_TARGET:
                break
    trades = [row[3] for row in sample]
    count = len(trades)
    wins = sum(t["result"] == "WIN" for t in trades)
    volume = round(math.fsum(float(t["stake"]) for t in trades), 4)
    pnl = round(math.fsum(float(t["pnl"]) for t in trades), 4) if count else None
    result = dict(target=MILESTONE_TARGET, count=count, remaining=MILESTONE_TARGET - count,
                  completed=count == MILESTONE_TARGET,
                  first_entry=min(row[1] for row in sample).isoformat() if count else None,
                  last_exit=sample[-1][0].isoformat() if count else None,
                  wins=wins, losses=count-wins, win_pct=round(100*wins/count, 2) if count else None,
                  volume=volume, pnl=pnl, roi_pct=round(100*pnl/volume, 2) if volume else None)
    # Use exatamente os mesmos contratos para comparar os dois erros.
    paired = [t for t in trades if t.get("model_prob") is not None and t.get("market_price") is not None]
    result["brier_count"] = len(paired)
    for field in ("model_prob", "market_price"):
        errors = [(float(t[field]) - int(t["market_yes"])) ** 2 for t in paired]
        result["brier_" + field] = round(math.fsum(errors) / len(errors), 5) if errors else None
    return result


def forward_summary(history):
    """Acompanha decisões novas e verificadas, sem atribuir o legado a esta versão."""
    from validacao import fechado_verificado
    current = [t for t in history if isinstance(t, dict)
               and t.get("strategy_version") == VERSION and t.get("paper_execution") is True
               and not any(t.get(k) for k in ("real_order_id", "clob_order_id", "order_hash"))]
    closed = [t for t in current if fechado_verificado(t)]
    result = dict(version=VERSION, model_weight=MODEL_WEIGHT, milestone=_milestone(closed),
                  open=sum(t.get("result") == "OPEN" for t in current),
                  verified=len(closed), wins=sum(t["result"] == "WIN" for t in closed),
                  pnl=round(sum(float(t["pnl"]) for t in closed), 4) if closed else None)
    for field in ("raw_model_prob", "model_prob", "market_price"):
        errors = [(float(t[field]) - int(t["market_yes"])) ** 2
                  for t in closed if t.get(field) is not None]
        result["brier_" + field] = round(sum(errors) / len(errors), 5) if errors else None
    return result
