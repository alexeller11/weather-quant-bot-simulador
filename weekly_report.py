#!/usr/bin/env python3
"""
weekly_report.py — Relatório semanal automático de performance.

Enviado todo domingo via Telegram.
Inclui: Brier score, Sharpe, calibração, win rate, comparação semana anterior.
Roda via schedule no bot.py (toda domingo às 08:00 UTC).
"""

import math
from collections import defaultdict
from datetime import datetime, timezone, timedelta


# ── helpers ──────────────────────────────────────────────────

def _load_history():
    from bankroll import load_bankroll
    return load_bankroll()


def _brier(trades):
    vals = []
    for t in trades:
        prob = t.get("model_prob")
        side = (t.get("side") or "YES").upper()
        if prob is None:
            continue
        prob_aposta = (1 - prob) if side == "NO" else prob
        outcome = 1.0 if t["result"] == "WIN" else 0.0
        vals.append((prob_aposta - outcome) ** 2)
    return round(sum(vals) / len(vals), 4) if vals else None


def _sharpe(trades):
    if len(trades) < 2:
        return None
    returns = [float(t.get("pnl") or 0) / float(t.get("stake") or 1) for t in trades]
    mu = sum(returns) / len(returns)
    var = sum((r - mu) ** 2 for r in returns) / (len(returns) - 1)
    std = math.sqrt(var) if var > 0 else 0
    return round(mu / std, 3) if std > 0 else None


def _profit_factor(trades):
    wins = sum(float(t.get("pnl") or 0) for t in trades if t["result"] == "WIN")
    losses = sum(abs(float(t.get("pnl") or 0)) for t in trades if t["result"] == "LOSS")
    return round(wins / losses, 2) if losses > 0 else None


def _calibration_text(trades):
    bins = defaultdict(list)
    for t in trades:
        prob = t.get("model_prob")
        side = (t.get("side") or "YES").upper()
        if prob is None:
            continue
        prob_aposta = (1 - prob) if side == "NO" else prob
        b = min(int(prob_aposta * 5), 4)
        bins[b].append((prob_aposta, 1.0 if t["result"] == "WIN" else 0.0))
    lines = []
    labels = ["0-20%", "20-40%", "40-60%", "60-80%", "80-100%"]
    for b in range(5):
        outcomes = bins.get(b, [])
        if not outcomes:
            continue
        wr = sum(y for _, y in outcomes) / len(outcomes) * 100
        mid = sum(p for p, _ in outcomes) / len(outcomes) * 100
        flag = "⚠" if abs(wr - mid) > 20 else "✓"
        lines.append(f"  {labels[b]}: {wr:.0f}% real vs {mid:.1f}% previsto {flag} (n={len(outcomes)})")
    return "\n".join(lines) if lines else "  sem dados"


def _by_city(trades):
    stats = defaultdict(lambda: {"w": 0, "l": 0, "pnl": 0.0})
    for t in trades:
        c = t.get("city", "?")
        if t["result"] == "WIN":
            stats[c]["w"] += 1
        else:
            stats[c]["l"] += 1
        stats[c]["pnl"] += float(t.get("pnl") or 0)
    ranked = sorted(stats.items(), key=lambda x: x[1]["pnl"], reverse=True)
    lines = []
    for city, s in ranked[:6]:
        n = s["w"] + s["l"]
        wr = s["w"] / n * 100 if n else 0
        em = "🟢" if s["pnl"] >= 0 else "🔴"
        lines.append(f"  {em} {city}: {s['w']}W/{s['l']}L ({wr:.0f}%) ${s['pnl']:+.2f}")
    return "\n".join(lines) if lines else "  sem dados"


def _by_type(trades):
    stats = defaultdict(lambda: {"w": 0, "l": 0, "pnl": 0.0})
    for t in trades:
        tp = (t.get("type") or "?").upper()
        if t["result"] == "WIN":
            stats[tp]["w"] += 1
        else:
            stats[tp]["l"] += 1
        stats[tp]["pnl"] += float(t.get("pnl") or 0)
    lines = []
    for tp, s in sorted(stats.items()):
        n = s["w"] + s["l"]
        wr = s["w"] / n * 100 if n else 0
        lines.append(f"  {tp}: {s['w']}W/{s['l']}L ({wr:.0f}%) ${s['pnl']:+.2f}")
    return "\n".join(lines) if lines else "  sem dados"


def _week_trades(history, weeks_ago=0):
    """Retorna trades fechados na semana N (0=esta semana, 1=semana passada)."""
    now = datetime.now(timezone.utc)
    week_start = now - timedelta(days=now.weekday() + 7 * weeks_ago)
    week_start = week_start.replace(hour=0, minute=0, second=0, microsecond=0)
    week_end = week_start + timedelta(days=7)
    result = []
    for t in history:
        if t.get("result") not in ("WIN", "LOSS"):
            continue
        exit_str = t.get("exit_time", "")
        if not exit_str:
            mdate = t.get("market_date", "")
            if not mdate:
                continue
            exit_str = mdate + "T12:00:00+00:00"
        try:
            exit_dt = datetime.fromisoformat(exit_str.replace("Z", "+00:00"))
            if exit_dt.tzinfo is None:
                exit_dt = exit_dt.replace(tzinfo=timezone.utc)
            if week_start <= exit_dt < week_end:
                result.append(t)
        except Exception:
            continue
    return result


# ── relatório principal ───────────────────────────────────────

def gerar_relatorio_semanal(enviar_telegram=True):
    from strategy import MILESTONE_TARGET, verified_trades, paper_capital
    from html import escape
    data = _load_history()
    history = data["history"]
    closed = verified_trades(history)
    opened = [t for t in history if t.get("result") == "OPEN"]
    this_week = _week_trades(closed, 0)
    last_week = _week_trades(closed, 1)
    capital = paper_capital(data)

    def totals(rows):
        if not rows:
            return "Nenhum fechamento verificado"
        wins = sum(t["result"] == "WIN" for t in rows)
        volume = math.fsum(float(t["stake"]) for t in rows)
        pnl = math.fsum(float(t["pnl"]) for t in rows)
        return (f"{len(rows)} fechadas · {wins} acertos · {len(rows)-wins} erros\n"
                f"Resultado líquido US$ {pnl:+.2f} · ROI {100 * pnl/volume:+.2f}%")

    lines = [f"<b>📊 Semana · SIMULAÇÃO · {datetime.now(timezone.utc):%d/%m/%Y}</b>",
             "Somente posições verificadas da estratégia atual.",
             "<b>Esta semana até agora (UTC)</b>\n" + totals(this_week),
             "<b>Semana anterior (UTC)</b>\n" + totals(last_week),
             "<b>Desde o início desta versão</b>\n" + totals(closed),
             f"Progresso do teste {min(len(closed), MILESTONE_TARGET)}/{MILESTONE_TARGET}",
             f"Capital do teste disponível US$ {capital['available']:.2f} · "
             f"{len(opened)} abertas no total"]
    if closed:
        brier, sharpe, pf = _brier(this_week), _sharpe(this_week), _profit_factor(this_week)
        for label, value in (("Brier da semana", brier), ("Sharpe por operação", sharpe),
                             ("Fator de lucro", pf)):
            if value is not None:
                lines.append(f"{label} {value:.4f}")
        lines.extend(["<b>Calibração das últimas 30</b>\n" + _calibration_text(closed[-30:]),
                      "<b>Por cidade</b>\n" + escape(_by_city(closed)),
                      "<b>Por contrato</b>\n" + escape(_by_type(closed))])
    lines.append("<i>O ROI divide o resultado líquido pelo total investido nas posições fechadas.</i>")
    relatorio = "\n\n".join(lines)
    if enviar_telegram:
        from notificador import destino_privado, enviar_mensagem
        if not destino_privado() or not enviar_mensagem(relatorio):
            raise RuntimeError("Telegram não confirmou o envio do relatório")
    return relatorio


if __name__ == "__main__":
    print(gerar_relatorio_semanal(enviar_telegram=False))
