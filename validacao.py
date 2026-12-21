"""Validacao."""


import math
from html import escape
from datetime import timezone, datetime

VALIDATION_CUTOFF_ISO = "2026-08-01T19:30:00+00:00"

N_MIN_VALIDACAO   = 110    # README: mínimo de trades fechados
CI_LOWER_MIN      = 0.52   # README: IC 95% inferior do win rate
MIN_RANGE2_TRADES = 10     # README: trades RANGE2 fechados para calibrar sigma
BRIER_MAX         = 0.20


def _pos_corte(trade, cutoff_iso=VALIDATION_CUTOFF_ISO) -> bool:
    """True se o trade foi ABERTO depois do corte de validação."""
    raw = trade.get("entry_time") or ""
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        cutoff = datetime.fromisoformat(cutoff_iso)
        return dt >= cutoff
    except Exception:
        # Sem entry_time parseável (trades muito antigos, pré-schema
        # atual): tratado como pré-corte — não conta para validação.
        return False


# ── Compatibilidade — settlement ainda chama isso ────────────────────────────

def registrar_resultado(market_id, result, real_temp_c, pnl):
    """No-op — dados ficam no bankroll, não precisamos de arquivo separado."""
    pass


# ── Probabilidade apostada (ciente do lado) ──────────────────────────────────

def fechado_verificado(trade):
    """A validação exige a confirmação binária estrita e um resultado coerente."""
    side = str(trade.get("side") or "YES").upper()
    yes = trade.get("market_yes")
    return (
        _pos_corte(trade)
        and trade.get("resolution_verified") is True
        and trade.get("resolution_source") == "polymarket_gamma"
        and bool(trade.get("gamma_market_id"))
        and isinstance(yes, bool)
        and side in ("YES", "NO")
        and trade.get("result") == ("WIN" if yes == (side == "YES") else "LOSS")
    )


def prob_apostada(trade) -> float:
    """
    Probabilidade que o BOT atribuiu ao desfecho em que apostou:
      YES → model_prob ;  NO → 1 − model_prob.
    model_prob é sempre a probabilidade de o mercado resolver YES.
    """
    p = float(trade["model_prob"]) if trade.get("model_prob") is not None else 0.5
    side = str(trade.get("side", "YES")).upper()
    return (1.0 - p) if side == "NO" else p


# ── Intervalo de confiança binomial (Wilson score) ───────────────────────────

def _confianca_binomial(n, wins, confidence=0.95):
    """
    Wilson score interval para a proporção de vitórias.
    Correto para n pequeno (não colapsa para [1,1] com 5/5) e não
    depende de plug-in de p_hat na distribuição.
    """
    if n < 1:
        return None, None

    # z para o nível de confiança (0.95 → 1.959964)
    try:
        from scipy.stats import norm
        z = float(norm.ppf(1 - (1 - confidence) / 2))
    except ImportError:
        z = 1.96  # 95%

    p_hat = wins / n
    z2 = z * z
    denom  = 1 + z2 / n
    center = (p_hat + z2 / (2 * n)) / denom
    margin = (z / denom) * ((p_hat * (1 - p_hat) / n + z2 / (4 * n * n)) ** 0.5)

    ci_lower = max(0.0, center - margin)
    ci_upper = min(1.0, center + margin)
    return round(ci_lower, 4), round(ci_upper, 4)


# ── Veredito ─────────────────────────────────────────────────────────────────

def metricas_modelo(fechados):
    # Brier score — usa a probabilidade DO LADO APOSTADO vs o resultado
    # do trade (WIN/LOSS). Para NO: prob apostada = 1 − model_prob.
    brier = None
    brier_vals = [
        (prob_apostada(t) - (1.0 if t.get("result") == "WIN" else 0.0)) ** 2
        for t in fechados if t.get("model_prob") is not None
    ]
    if brier_vals:
        brier = round(sum(brier_vals) / len(brier_vals), 4)

    # Resultado líquido em centavos por cota. O erro de calibração é
    # separado do ganho sobre o custo efetivamente pago pelo lado escolhido.
    edge_realizado_pct = None
    if fechados:
        try:
            shares = [float(t["shares"]) for t in fechados]
            net = math.fsum(float(t["pnl"]) for t in fechados)
            if all(math.isfinite(q) and q > 0 for q in shares) and math.isfinite(net):
                edge_realizado_pct = round(100 * net / math.fsum(shares), 4)
        except (KeyError, TypeError, ValueError, OverflowError):
            pass
    return brier, edge_realizado_pct


def _veredito(n, wins, brier, edge_realizado_pct, n_range2=None, pnl=None):
    if n < 5:
        return "AGUARDANDO", (
            f"Apenas {n} trades pós-correção resolvidos de {N_MIN_VALIDACAO} — "
            f"mínimo 5 só para diagnóstico inicial, nada aprovável ainda"
        )

    status = "DADOS INSUFICIENTES" if n < N_MIN_VALIDACAO else "AMOSTRA MÍNIMA ATINGIDA"
    msg    = (
        f"{n}/{N_MIN_VALIDACAO} trades pós-correção — veredito provisório"
        if n < N_MIN_VALIDACAO else f"{n} trades pós-correção — amostra mínima atingida"
    )

    ci_lower, ci_upper = _confianca_binomial(n, wins)

    aprovado = (
        n >= N_MIN_VALIDACAO
        and (pnl is None or pnl > 0)
        and ci_lower is not None and ci_lower >= CI_LOWER_MIN
        and brier is not None and brier < BRIER_MAX
        and edge_realizado_pct is not None and edge_realizado_pct > 0
        and (n_range2 is None or n_range2 >= MIN_RANGE2_TRADES)
    )

    ci_str = f"CI 95%: [{ci_lower*100:.1f}%, {ci_upper*100:.1f}%]" if ci_lower is not None else ""

    if aprovado:
        return f"APROVADO ({status})", f"{msg} — {ci_str}"

    razoes = []
    if pnl is not None and pnl <= 0:
        razoes.append(f"PnL simulado ${pnl:+.2f} ≤ 0")
    if n < N_MIN_VALIDACAO:
        razoes.append(f"n={n} < {N_MIN_VALIDACAO}")
    if ci_lower is None or ci_lower < CI_LOWER_MIN:
        razoes.append(f"WR {ci_str} < {CI_LOWER_MIN*100:.0f}%")
    if brier is not None and brier >= BRIER_MAX:
        razoes.append(f"Brier {brier:.4f} ≥ {BRIER_MAX}")
    if brier is None:
        razoes.append("Brier indisponível")
    if edge_realizado_pct is None:
        razoes.append("Cotas insuficientes para a validação")
    elif edge_realizado_pct <= 0:
        razoes.append(f"Resultado por cota {edge_realizado_pct:+.2f} centavos de dólar ≤ 0")
    if n_range2 is not None and n_range2 < MIN_RANGE2_TRADES:
        razoes.append(f"RANGE2: {n_range2} < {MIN_RANGE2_TRADES}")

    return f"REPROVADO ({status})", " | ".join(razoes) if razoes else msg


# ── Relatório ─────────────────────────────────────────────────────────────────

def gerar_relatorio(enviar_telegram=False):
    from bankroll import load_bankroll

    history_completo = load_bankroll().get("history", [])
    history  = [t for t in history_completo if _pos_corte(t)]
    n_pre_corte = len(history_completo) - len(history)

    from strategy import verified_trades
    fechados = verified_trades(history)
    sem_confirmacao = sum(t.get("result") in ("WIN", "LOSS") for t in history) - len(fechados)
    abertos  = [t for t in history_completo if t.get("result") == "OPEN"]
    wins     = [t for t in fechados if t.get("result") == "WIN"]
    losses   = [t for t in fechados if t.get("result") == "LOSS"]
    n_range2 = sum(1 for t in fechados if str(t.get("type", "")).upper() == "RANGE2")

    n        = len(fechados)
    win_rate = len(wins) / n if n > 0 else 0
    pnl_total = sum(t.get("pnl") or 0 for t in fechados)

    brier, edge_realizado_pct = metricas_modelo(fechados)

    # Breakdown por condição (type)
    por_tipo = {}
    for t in fechados:
        tipo = t.get("type", "?").upper()
        if tipo not in por_tipo:
            por_tipo[tipo] = {"wins": 0, "losses": 0, "pnl": 0.0}
        if t.get("result") == "WIN":
            por_tipo[tipo]["wins"] += 1
        else:
            por_tipo[tipo]["losses"] += 1
        por_tipo[tipo]["pnl"] += t.get("pnl") or 0

    tipo_lines = ""
    for tipo, s in sorted(por_tipo.items()):
        total_t = s["wins"] + s["losses"]
        wr_t    = s["wins"] / total_t * 100 if total_t else 0
        tipo_lines += f"\n  {tipo:6} {s['wins']}W/{s['losses']}L ({wr_t:.0f}%) PnL ${s['pnl']:+.2f}"

    # Breakdown por cidade (top 5 por volume)
    por_cidade = {}
    for t in fechados:
        city = t.get("city", "?")
        if city not in por_cidade:
            por_cidade[city] = {"wins": 0, "losses": 0, "pnl": 0.0}
        if t.get("result") == "WIN":
            por_cidade[city]["wins"] += 1
        else:
            por_cidade[city]["losses"] += 1
        por_cidade[city]["pnl"] += t.get("pnl") or 0

    top_cidades = sorted(por_cidade.items(), key=lambda x: -(x[1]["wins"] + x[1]["losses"]))[:5]
    cidade_lines = ""
    for city, s in top_cidades:
        total_c = s["wins"] + s["losses"]
        wr_c    = s["wins"] / total_c * 100 if total_c else 0
        cidade_lines += f"\n  {city:15} {s['wins']}W/{s['losses']}L ({wr_c:.0f}%) ${s['pnl']:+.2f}"

    veredito, detalhe = _veredito(n, len(wins), brier, edge_realizado_pct, n_range2, pnl=pnl_total)

    emoji_pnl   = "🟢" if pnl_total >= 0 else "🔴"
    emoji_brier = "✅" if brier is not None and brier < BRIER_MAX else "⚠️"
    emoji_edge  = "✅" if edge_realizado_pct is not None and edge_realizado_pct > 0 else "⚠️"

    title = "<b>📊 VALIDAÇÃO · ESTRATÉGIA ATUAL · SIMULAÇÃO</b>"
    relatorio = (
        f"{title}\n\n"
        f"Fechados: <b>{n}</b>/{N_MIN_VALIDACAO} ({len(wins)}W / {len(losses)}L)\n"
        f"Abertos na carteira {len(abertos)} | RANGE2 fechados {n_range2}/{MIN_RANGE2_TRADES}\n"
    )
    if n:
        relatorio += (f"Acertos <b>{win_rate*100:.1f}%</b>\n"
                      f"{emoji_pnl} Resultado líquido <b>US$ {pnl_total:+.2f}</b>\n")
        if brier is not None:
            relatorio += f"Brier <b>{brier:.4f}</b> {emoji_brier}\n"
        if edge_realizado_pct is not None:
            relatorio += f"Líquido por cota <b>{edge_realizado_pct:+.2f} centavos de dólar</b> {emoji_edge}\n"
    else:
        relatorio += "Aguardando a primeira liquidação verificada desta versão.\n"

    if tipo_lines:
        relatorio += f"\n<b>Por tipo:</b>{tipo_lines}\n"

    if cidade_lines:
        relatorio += f"\n<b>Top cidades:</b>{cidade_lines}\n"

    relatorio += f"\n<b>Veredito: {veredito}</b>\n<i>{escape(detalhe)}</i>"

    if sem_confirmacao:
        relatorio += f"\n\n<i>{sem_confirmacao} fechamentos fora da amostra atual.</i>"

    if n_pre_corte:
        relatorio += (
            f"\n\n<i>({n_pre_corte} trades anteriores ao fix de fonte de dados "
            f"(coordenada de Los Angeles) excluídos — não contam para este veredito.)</i>"
        )

    if enviar_telegram:
        try:
            from notificador import enviar_mensagem
            enviar_mensagem(relatorio)
        except Exception as e:
            print(f"[validacao] Telegram erro: {e}")

    return relatorio


if __name__ == "__main__":
    print(gerar_relatorio(enviar_telegram=False))
