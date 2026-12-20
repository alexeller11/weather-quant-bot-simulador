"""Gera uma prévia estática sem abrir uma carteira ou acessar o Telegram."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import dashboard
from milestone_alert import format_progress
from strategy import VERSION


def example():
    cities = ["London", "Tokyo", "New York", "São Paulo", "Toronto", "Paris"]
    history = []
    for i in range(26):
        day = datetime(2027, 1, 1, 12, tzinfo=timezone.utc) + timedelta(days=i // 2)
        win = i % 3 != 1
        pending = i >= 24
        side = "NO" if i % 4 else "YES"
        price = (0.55, 0.72, 0.79, 0.61, 0.7)[i % 5]
        unit = "F" if cities[i % 6] == "New York" else "C"
        target = (48 if unit == "F" else 17) + i % 7
        entry = price + 0.01
        model = min(price + 0.09, 0.99)
        qty = round(2 / (entry + 0.01 * entry * (1 - entry)), 4)
        history.append(dict(
            city=cities[i % 6], unit=unit, target=target, market_id=f"demo-{i+1}_{side}",
            gamma_market_id=str(990000+i), type="EXACT", side=side, stake=2, shares=qty,
            question=f"Exemplo fictício {i+1} · máxima de {target} °{unit}?",
            market_date=day.date().isoformat(), entry_time=(day-timedelta(hours=20)).isoformat(),
            exit_time=None if pending else (day+timedelta(hours=14)).isoformat(),
            result="OPEN" if pending else ("WIN" if win else "LOSS"),
            pnl=0 if pending else (round(qty-2, 4) if win else -2),
            model_prob=model if side=="YES" else 1-model, market_price=price if side=="YES" else 1-price,
            entry_price=entry, edge=round(model-entry, 4), slippage=.01, fill_ratio=1, filled_cost=2,
            market_yes=None if pending else (win == (side=="YES")), paper_execution=True,
            strategy_version=VERSION, resolution_source="polymarket_gamma", resolution_verified=not pending,
            forecast_c=20+i%5, sigma_total=2, real_temp_c=None, forecast_day=2))
    # Os marcadores de confirmação são sintéticos e vivem só na memória da demonstração.
    with patch.object(dashboard, "load_decisions", return_value=[]):
        stats = dashboard.build_stats(dict(history=history, start_balance=100,
                                            balance=96 + sum(r["pnl"] for r in history)))
    stats.update(updated="EXEMPLO · DADOS FICTÍCIOS", data_source="demo")
    assert stats["strategy"]["milestone"]["count"] == 24
    assert stats["balance_divergence"] == 0
    return stats


def build():
    data = example()
    preview = format_progress(data["strategy"]["milestone"]).replace("\n", "<br>")
    heading = """<section style="padding:14px 3%;background:#062f3b;border-bottom:1px solid #26c4e8;color:white;font:15px/1.5 system-ui">
    <strong>DEMONSTRAÇÃO · DADOS FICTÍCIOS</strong> &nbsp; Carteira de exemplo. Sem conexão com conta, Telegram ou mercados.
    <a style="color:#9debf8;margin-left:1em" href="https://github.com/alexeller11/weather-quant-bot-simulador">Código e instalação ↗</a>
    <details style="margin-top:6px"><summary style="cursor:pointer;color:#ffd37e">Prévia do Telegram · /progresso</summary>
    <div style="max-width:450px;padding:12px 18px;margin:10px 0;background:#123c56;border-radius:12px">
    """ + preview + "</div></details></section>"
    html = dashboard.HTML.replace("<body>", "<body>" + heading, 1)
    start = html.index("async function fetchData()")
    end = html.index("let _firstRender", start)
    payload = json.dumps(data, ensure_ascii=False, allow_nan=False).replace("<", r"\u003c")
    html = (html[:start] + "function fetchData(){D=" + payload +
            ";render()}\nwindow.addEventListener('load',fetchData);\n" + html[end:])
    html = html.replace("fechados confirmados pela Gamma", "fechamentos fictícios")
    html = html.replace("aguardando resolução", "aguardando resultado fictício")
    html = html.replace("WeatherQuant ⚡ Mission Control", "Weather Quant · Demonstração fictícia")
    html = html.replace("↻ SYNC", "↻ REVER")
    assert "fetch(" not in html and "/api/stats" not in html
    dest = Path(__file__).resolve().parent / "docs" / "index.html"
    dest.parent.mkdir(exist_ok=True)
    dest.write_text(html, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    build()
