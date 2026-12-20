#!/usr/bin/env python3
"""Reliquidar."""


import argparse
import json
import logging
import os
import sys
import re
from collections import Counter
from datetime import datetime, timezone

from market_resolution import fetch_history_markets, parse_resolution, settle_binary

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
logger = logging.getLogger("reliquidar")

BANKROLL_FILE = "bankroll.json"
BACKUP_FILE = "bankroll.pre-reliquidacao.json"


def market_id_for_audit(trade):
    gid = str(trade.get("gamma_market_id") or "").strip()
    if gid:
        return gid if gid.isascii() and gid.isdigit() else None
    match = re.fullmatch(r"([0-9]+)(?:_(YES|NO))?", str(trade.get("market_id") or ""))
    if match and (not match[2] or match[2] == trade.get("side")):
        return match[1]
    return None


def legacy_matches(trade, market):
    from bankroll import normalize_city_slug
    from gamma_parser import parse_question
    import calendar

    try:
        date = datetime.strptime(trade["market_date"], "%Y-%m-%d")
        city = normalize_city_slug(trade["city"])
        month = calendar.month_name[date.month].lower()
        prefix = f"highest-temperature-in-{city}-on-{month}-{date.day}-{date.year}-"
        if not (market.get("slug") or "").startswith(prefix):
            return False
        parsed = parse_question(market["question"])
        return bool(parsed and parsed["condition"].upper() == trade["type"]
                    and parsed["unit"] == trade["unit"]
                    and parsed["target"] == float(trade["target"])
                    and trade["side"] in ("YES", "NO")
                    and all(parsed.get(k) == trade.get(k) for k in ("target_lo", "target_hi")))
    except (KeyError, TypeError, ValueError):
        return False


def recompute(trade: dict, market_yes: bool) -> dict:
    out = settle_binary(trade, market_yes)
    out.update(resolution_source="polymarket_gamma", resolution_verified=True)
    out["reliquidado_em"] = datetime.now(timezone.utc).isoformat()
    return out


def main():
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--dry-run", action="store_true", help="só relatório")
    g.add_argument("--apply", action="store_true", help="reescreve o bankroll")
    ap.add_argument("--file", default=BANKROLL_FILE)
    ap.add_argument("--report", help="salva uma auditoria JSON em um arquivo novo")
    args = ap.parse_args()

    with open(args.file, encoding="utf-8") as f:
        data = json.load(f)

    history = data.get("history", [])
    closed = [t for t in history if t.get("result") in ("WIN", "LOSS")]
    logger.info("%d trades fechados a verificar", len(closed))

    stats = Counter()
    changes = []
    new_history = []

    markets = fetch_history_markets(gid for t in closed if (gid := market_id_for_audit(t)))
    pending = Counter()
    verified_pnl = 0.0
    audit = []
    for t in history:
        if t.get("result") not in ("WIN", "LOSS"):
            new_history.append(t)
            continue

        gid = market_id_for_audit(t)
        if not gid:
            t = dict(t)
            if not t.get("resolution_verified"):
                t["resolution_source"] = "unverified"
            stats["sem_gamma_market_id"] += 1
            new_history.append(t)
            continue

        market = markets.get(gid) or {}
        resolution = parse_resolution(market, gid)
        if not t.get("gamma_market_id") and resolution is not None:
            if legacy_matches(t, market):
                t = dict(t, gamma_market_id=gid)
                stats["ids_recuperados"] += 1
            else:
                logger.warning("Contrato antigo não corresponde ao registro %s (%s)", gid, market.get("slug"))
                resolution = None

        if resolution is None:
            fields = ("closed", "umaResolutionStatus", "automaticallyResolved", "outcomePrices", "version")
            pending[tuple(str(market.get(k)) for k in fields)] += 1
            t = dict(t)
            if not t.get("resolution_verified"):
                t["resolution_source"] = "unverified"
            stats["nao_resolvido_na_api"] += 1
            new_history.append(t)
            continue

        rebuilt = recompute(t, resolution == "YES")
        audit.append(dict(gamma_market_id=gid, version=market.get("version") or "v1",
                          date=t.get("market_date"), city=t.get("city"), side=t.get("side"),
                          question=market.get("question"), outcome=resolution,
                          previous=t["result"], result=rebuilt["result"],
                          previous_pnl=t.get("pnl"), pnl=rebuilt["pnl"]))
        verified_pnl += rebuilt["pnl"]
        if rebuilt["result"] != t.get("result"):
            stats["INVERTIDO"] += 1
            changes.append((t, rebuilt))
        else:
            stats["confirmado"] += 1
        new_history.append(rebuilt)

    print()
    print("=" * 72)
    for k, v in stats.most_common():
        print(f"  {k:24} {v}")

    if pending:
        print("  Pendentes (closed, UMA, auto, preços, versão):")
        for key, count in pending.most_common():
            print(f"    {count} x {key}")
    print(f"  PnL só dos {stats['confirmado'] + stats['INVERTIDO']} verificados: {verified_pnl:+.2f}")
    old_pnl = sum(float(t.get("pnl") or 0) for t in history
                  if t.get("result") in ("WIN", "LOSS"))
    new_pnl = sum(float(t.get("pnl") or 0) for t in new_history
                  if t.get("result") in ("WIN", "LOSS"))
    print("=" * 72)
    print(f"  PnL antes : {old_pnl:+.2f}")
    print(f"  PnL depois: {new_pnl:+.2f}   (delta {new_pnl - old_pnl:+.2f})")

    if changes:
        print()
        print("  Trades cujo resultado INVERTEU:")
        for old, new in changes[:40]:
            print(f"    {old.get('market_date')} {old.get('city','?'):14} "
                  f"{old.get('type','?'):6} {old.get('side','?'):3} "
                  f"{old.get('result')} -> {new['result']}  "
                  f"pnl {float(old.get('pnl') or 0):+.2f} -> {new['pnl']:+.2f}")
        if len(changes) > 40:
            print(f"    ... e mais {len(changes) - 40}")

    if args.report:
        report = dict(snapshot_seq=data.get("seq"), snapshot_time=data.get("saved_at"),
                      audited_at=datetime.now(timezone.utc).isoformat(), closed=len(closed),
                      verified=len(audit), pending=len(closed)-len(audit),
                      changed=stats["INVERTIDO"], previous_pnl=round(old_pnl, 4),
                      verified_pnl=round(verified_pnl, 4), results=audit)
        with open(args.report, "x", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2, allow_nan=False)

    if args.dry_run:
        print()
        print("  DRY-RUN — nada foi escrito.")
        return 0 if len(audit) == len(closed) else 2

    if stats["nao_resolvido_na_api"] or stats["sem_gamma_market_id"]:
        print("Aplicação cancelada: há mercados sem confirmação da Gamma.")
        return 1

    # --apply
    with open(BACKUP_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4, ensure_ascii=False)
    logger.info("backup gravado em %s", BACKUP_FILE)

    start = float(data.get("start_balance", 0))
    open_stakes = sum(float(t.get("stake") or 0) for t in new_history
                      if t.get("result") == "OPEN")
    data["history"] = new_history
    data["balance"] = round(start - open_stakes + new_pnl, 4)
    data["seq"] = int(data.get("seq", 0)) + 1
    data["saved_at"] = datetime.now(timezone.utc).isoformat()
    data["reliquidacao_note"] = (
        "Historico reliquidado contra a resolucao oficial da Polymarket. "
        "Trades marcados resolution_source=unverified nao foram verificaveis."
    )

    tmp = args.file + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, args.file)

    print()
    print(f"  APLICADO. Novo saldo: ${data['balance']:.2f}")
    print("  Rode `python -c \"import bankroll,json;"
          "print(bankroll.check_balance_invariant(json.load(open('bankroll.json'))))\"`"
          " para conferir a invariante.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
