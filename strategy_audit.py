"""Estudo reproduzível de entradas observadas. Nunca escreve na carteira."""
import argparse
import csv
import json
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean

import numpy as np

from bankroll import normalize_city_slug
from config import (CITIES, MIN_EV, MIN_TRADE_STAKE, MAX_POSITION,
                    MIN_EDGE, MIN_EDGE_EXACT, MIN_EDGE_RANGE2, MIN_EDGE_NO)
from market_resolution import settle_binary
from model import physical_probability
from reliquidar import market_id_for_audit
from risk import check_guardrails
from strategy import net_estimate

CUTOFF = "2026-11-01"
STATION_CHANGE = "2026-08-19T13:12:51"
ACTIVE = {c["slug"] for c in CITIES}


def selected(p, side):
    return p if side == "YES" else 1 - p


def estimate(t, rate=.01):
    """Reaplica os filtros sobre a oferta média gravada. Não usa o resultado."""
    if not t.get("paper_execution"):
        return None, "sem livro"
    q = t["market_price"]
    price = t["entry_price"]
    cost = price * (1 + rate * (1 - price))
    raw = physical_probability(t["type"], t["target"], t["unit"], t["forecast_c"],
                               t["sigma_total"], t.get("target_lo"), t.get("target_hi"))
    adjusted, _, ev = net_estimate(raw, q, t["side"], cost)
    stats = dict(raw=raw, adjusted=adjusted, ev=ev, effective=cost)
    if normalize_city_slug(t["city"]) not in ACTIVE:
        return stats, "inativa"
    if not MIN_TRADE_STAKE <= t["filled_cost"] <= MAX_POSITION:
        return stats, "valor"
    market = dict(condition=t["type"], target_temp=t["target"], unit=t["unit"],
                  price=q, day_offset=t["forecast_day"], taker_rate=rate,
                  target_lo=t.get("target_lo"), target_hi=t.get("target_hi"))
    ok, why = check_guardrails(market, raw, t["forecast_c"], sigma=t["sigma_total"], side=t["side"])
    if not ok:
        return stats, why
    if ev < MIN_EV:
        return stats, "EV conservador"
    floor = MIN_EDGE_NO if t["side"] == "NO" else dict(EXACT=MIN_EDGE_EXACT, RANGE2=MIN_EDGE_RANGE2).get(t["type"], MIN_EDGE)
    if selected(raw, t["side"]) - cost < floor:
        return stats, "vantagem bruta"
    return stats, "aceita"


def reconcile(data, audit):
    if data.get("seq") != audit["snapshot_seq"] or audit["pending"]:
        raise ValueError("Auditoria incompleta ou de outro snapshot")
    history = [t for t in data["history"] if t.get("result") in ("WIN", "LOSS")]
    rows = []
    for t, r in zip(history, audit["results"], strict=True):
        gid = market_id_for_audit(t)
        if (gid != r["gamma_market_id"] or t["side"] != r["side"] or t["market_date"] != r["date"]
                or t["city"] != r["city"] or r["outcome"] not in ("YES", "NO")):
            raise ValueError(f"Contrato divergente {gid}")
        check = settle_binary(t, r["outcome"] == "YES")
        if check["result"] != r["result"] or abs(check["pnl"] - r["pnl"]) > .0001:
            raise ValueError(f"Resultado divergente {gid}")
        entry = t.get("entry_time") or ""
        part = "teste" if entry >= CUTOFF else ("desenvolvimento" if r["date"] < CUTOFF else "transição")
        suspect = t["city"] in ("Tokyo", "São Paulo") and entry >= STATION_CHANGE
        row = dict(gamma=gid, city=t["city"], date=r["date"], entry=entry, part=part, side=r["side"],
                   type=t["type"], day=t.get("forecast_day"), stake=t["stake"], price=t["entry_price"],
                   old=t["pnl"], old_win=int(t["result"] == "WIN"), pnl=check["pnl"], fee=check["fee"], changed=t["result"] != r["result"],
                   win=int(r["result"] == "WIN"), outcome=r["outcome"], book=bool(t.get("paper_execution")),
                   suspect=suspect)
        if t.get("model_prob") is not None:
            row.update(model=selected(t["model_prob"], t["side"]),
                       market=selected(t["market_price"], t["side"]))
        if row["book"]:
            stats, why = estimate(t)
            row.update(raw=selected(stats["raw"], t["side"]), adjusted=selected(stats["adjusted"], t["side"]),
                       reason=why, accepted=why == "aceita", ev=stats["ev"], effective=stats["effective"],
                       displayed=t["stake"] * (row["win"] / row["market"] - 1),
                       gross=t["shares"] * row["win"] - t["stake"], filled=t["filled_cost"],
                       proxy=t["stake"] * (row["win"] / stats["effective"] - 1),
                       slippage=t["slippage"], levels=t["book_levels_used"])
        rows.append(row)
    if len(rows) != audit["verified"] or abs(sum(r["pnl"] for r in rows) - audit["verified_pnl"]) > .001:
        raise ValueError("Totais divergentes")
    return rows


def summary(rows, key="pnl"):
    n = len(rows)
    pnl = sum(x[key] for x in rows)
    cost = sum(x["stake"] for x in rows)
    win_key = "old_win" if key == "old" else "win"
    return dict(n=n, wins=sum(r[win_key] for r in rows), pnl=round(pnl, 4),
                volume=round(cost, 4), roi=round(pnl / cost * 100, 2) if cost else None,
                changed=sum(r["changed"] for r in rows))


def quality(rows, keys):
    return {k: [round(mean(r[k] for r in rows), 5),
                round(mean((r[k] - r["win"])**2 for r in rows), 5)] for k in keys}


def block_interval(rows):
    """Intervalo descritivo para o delta de resultado, reamostrando semanas inteiras."""
    by_week = defaultdict(float)
    for r in rows:
        if not r["accepted"]:
            by_week[r["entry"][:10]] -= r["proxy"]
        else:
            by_week[r["entry"][:10]] += 0
    from datetime import date
    blocks = defaultdict(float)
    for d, x in by_week.items():
        blocks[date.fromisoformat(d).isocalendar()[:2]] += x
    if len(blocks) < 2:
        return None
    samples = np.random.default_rng(414).choice(list(blocks.values()), size=(10000, len(blocks)))
    return [len(blocks), *np.quantile(samples.sum(axis=1), [.025, .975]).round(2).tolist()]


def study(rows):
    priced = [r for r in rows if "model" in r]
    out = dict(all=summary(rows), distinct=len(set(t["gamma"] for t in rows)),
               fees=round(sum(x["fee"] for x in rows), 4), previous=summary(rows, "old"),
               suspect=summary([r for r in rows if r["suspect"]]),
               priced=summary(priced), quality=quality(priced, ["model", "market", "price", "win"]))
    for k in ("side", "type", "city", "book", "day", "part"):
        out[k] = {str(v): summary([r for r in rows if r[k] == v]) for v in sorted({r[k] for r in rows}, key=str)}
    out["comparison"] = {}
    for part in ["desenvolvimento", "transição", "teste", "total", "teste sem estações trocadas"]:
        a = [x for x in rows if x["book"] and (part == "total" or x["part"] == part
             or (part == "teste sem estações trocadas" and x["part"] == "teste" and not x["suspect"]))]
        if not a:
            continue
        new = [x for x in a if x["accepted"]]
        out["comparison"][part] = dict(
            original=summary(a), base=summary(a, "proxy"), filtered=summary(new, "proxy"),
            filtered_old_cost=summary(new), quality=quality(a, ["model","market","raw","adjusted","win"]),
            gap=round(mean(x["price"] - x["market"] for x in a), 5),
            reasons=Counter(x["reason"] for x in a), interval=block_interval(a),
            displayed=summary(a, "displayed"), gross=summary(a, "gross"),
            rounding_check=summary([r for r in new if r["stake"] <= MAX_POSITION], "proxy"),
            by_month={month: summary([r for r in new if r["entry"][:7]==month], "proxy")
                      for month in sorted({r["entry"][:7] for r in a})})
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("snapshot", type=Path)
    p.add_argument("audit", type=Path)
    p.add_argument("folder", type=Path)
    args = p.parse_args()
    rows = reconcile(*(json.loads(path.read_text(encoding="utf8")) for path in (args.snapshot, args.audit)))
    out = study(rows)
    args.folder.mkdir(exist_ok=True, parents=True)
    with (args.folder/"operacoes.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(dict.fromkeys(k for r in rows for k in r)))
        w.writeheader()
        w.writerows(rows)
    (args.folder/"resultados.json").write_text(json.dumps(out, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf8")
    print(out["all"], out["comparison"].get("teste"))


if __name__ == "__main__":
    main()
