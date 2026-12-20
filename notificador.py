"""Notificador."""


import os
import requests
import json
import time
import logging
from datetime import datetime, timezone
from threading import Thread

logger = logging.getLogger(__name__)

from validacao import fechado_verificado
from config import (
    TELEGRAM_TOKEN,
    CHAT_ID,
)

BOT_DIR      = os.path.dirname(os.path.abspath(__file__))
TELEGRAM_TOKEN = TELEGRAM_TOKEN.strip().strip(chr(34) + chr(39)).strip().removeprefix("bot")
CHAT_ID = CHAT_ID.strip().strip(chr(34) + chr(39)).strip()
TELEGRAM_API = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}"

# ──────────────────────────────────────────────────────────────
# ENVIO BASE
# ──────────────────────────────────────────────────────────────

def destino_privado():
    """Confere o tipo de conversa sem escrever mensagens ou identificadores nos logs."""
    if not TELEGRAM_TOKEN or not CHAT_ID:
        return False
    try:
        r = requests.post(f"{TELEGRAM_API}/getChat", json={"chat_id": CHAT_ID}, timeout=10)
        obj = r.json()
        if r.status_code != 200 or obj.get("ok") is not True:
            logger.warning("Telegram getChat recusado · HTTP %d", r.status_code)
            return False
        chat = obj.get("result") or {}
        tipo = chat.get("type")
        if tipo not in ("private", "group", "supergroup", "channel"):
            tipo = "unknown"
        match = str(chat.get("id")) == CHAT_ID
        logger.info("Telegram getChat · tipo=%s · corresponde=%s", tipo, match)
        return tipo == "private" and match
    except (requests.RequestException, ValueError, AttributeError, TypeError) as exc:
        logger.warning("Telegram getChat indisponível (%s)", type(exc).__name__)
        return False


def enviar_mensagem(texto, parse_mode="HTML"):
    if not TELEGRAM_TOKEN or not CHAT_ID:
        logger.warning("Telegram: token ou chat_id não configurados")
        return False
    try:
        r = requests.post(
            f"{TELEGRAM_API}/sendMessage",
            json={"chat_id": CHAT_ID, "text": texto, "parse_mode": parse_mode},
            timeout=10,
        )
        return r.status_code == 200 and r.json().get("ok") is True
    except Exception as e:
        logger.error("Falha de envio ao Telegram (%s)", type(e).__name__)
        return False


def _tabela_validacao(target, unit, model_prob, real_temp_c, resultado):
    if model_prob is None or real_temp_c is None:
        return ""
    if str(unit).upper() == "F":
        real_val = real_temp_c * 9 / 5 + 32
        real_str = f"{real_temp_c:.1f}C = {real_val:.1f}F"
        tgt_str  = f"{target}F"
        acertou  = abs(real_val - float(target)) < 0.6
    else:
        real_val = real_temp_c
        real_str = f"{real_temp_c:.1f}C"
        tgt_str  = f"{target}C"
        acertou  = abs(real_temp_c - float(target)) < 0.5
    icone_t = "EXATO" if acertou else ("CORRETO" if resultado=="WIN" else "ERRADO")
    icone_p = "CORRETO" if resultado=="WIN" else "ERRADO"
    brier   = round((model_prob - (1.0 if resultado=="WIN" else 0.0))**2, 4)
    b_label = "Excelente" if brier < 0.1 else ("Bom" if brier < 0.25 else "Ruim")
    return (
        f"\n\n<b>Validacao</b>\n"
        f"<pre>"
        f"Temp    | {tgt_str:<8} | {real_str} | {icone_t}\n"
        f"Modelo  | {model_prob*100:.0f}%      | {icone_p}\n"
        f"Brier   | --       | {brier} ({b_label})"
        f"</pre>"
    )


# ──────────────────────────────────────────────────────────────
# NOTIFICAÇÕES DE TRADE
# ──────────────────────────────────────────────────────────────

def notificar_quase_trade(city, market_date, target, unit, model_prob, market_price, edge, min_edge, reason):
    """Notificar quase trade."""
    enviar_mensagem(
        f"<b>⚠️ QUASE-TRADE (BLOQUEADO)</b>\n\n"
        f"<b>Cidade:</b> {city}\n"
        f"<b>Data:</b> {market_date}\n"
        f"<b>Target:</b> {target}°{unit}\n"
        f"<b>Motivo:</b> {reason}\n\n"
        f"Modelo: <b>{model_prob*100:.1f}%</b> | "
        f"Mercado: <b>{market_price*100:.1f}%</b>\n"
        f"Edge: <b>{edge*100:+.1f}%</b> (Min: {min_edge*100:.1f}%)"
    )


def notificar_entrada_trade(city, market_date, target, unit, stake,
                             model_prob, market_price, edge,
                             balance, shares, side, ev, fee):
    enviar_mensagem(
        f"<b>ENTRADA SIMULADA · {side}</b>\n\n"
        f"{city} · {market_date} · {target}°{unit}\n"
        f"Cotas simuladas {shares:.4f} a US$ {market_price:.4f} em média\n"
        f"Débito de US$ {stake:.4f}, incluindo US$ {fee:.4f} de taxa\n"
        f"Probabilidade do modelo para {side} {model_prob:.1%}\n"
        f"Vantagem líquida {edge*100:+.1f} p.p. · EV {ev:+.1%}\n"
        f"Saldo simulado US$ {balance:.2f}\n\n"
        "Aguardando resolução oficial."
    )


def notificar_settlement_win(city, market_date, target, unit, stake, pnl, saldo,
                              model_prob=None, real_temp_c=None):
    tabela = _tabela_validacao(target, unit, model_prob, real_temp_c, "WIN")
    enviar_mensagem(
        f"<b>SIMULAÇÃO · VITÓRIA</b>\n\n"
        f"<b>Cidade:</b> {city} | <b>Data:</b> {market_date}\n"
        f"<b>Target:</b> {target}°{unit}\n"
        f"<b>Aposta:</b> ${stake:.2f} | <b>Ganho: +${pnl:.2f}</b>"
        f"{tabela}\n\nSaldo: <b>${saldo:.2f}</b>"
    )


def notificar_settlement_loss(city, market_date, target, unit, stake, pnl, saldo,
                               model_prob=None, real_temp_c=None):
    tabela = _tabela_validacao(target, unit, model_prob, real_temp_c, "LOSS")
    enviar_mensagem(
        f"<b>SIMULAÇÃO · DERROTA</b>\n\n"
        f"<b>Cidade:</b> {city} | <b>Data:</b> {market_date}\n"
        f"<b>Target:</b> {target}°{unit}\n"
        f"<b>Aposta:</b> ${stake:.2f} | <b>Perda: -${abs(pnl):.2f}</b>"
        f"{tabela}\n\nSaldo: <b>${saldo:.2f}</b>"
    )


def notificar_settlement_resumo(total_resolved, wins, losses, total_pnl, saldo):
    taxa  = wins / (wins + losses) * 100 if (wins + losses) > 0 else 0.0
    emoji = "🟢" if total_pnl >= 0 else "🔴"
    enviar_mensagem(
        f"<b>SIMULAÇÃO · RESULTADOS OFICIAIS</b>\n\n"
        f"Resolvidos: {total_resolved} | "
        f"{wins}W / {losses}L | WR: {taxa:.1f}%\n\n"
        f"{emoji} PnL: <b>${total_pnl:+.2f}</b> | Saldo: <b>${saldo:.2f}</b>"
    )


def _build_context():
    try:
        from bankroll import load_bankroll
        bankroll = load_bankroll()
    except Exception:
        bankroll = {"balance": 0, "history": []}

    history  = bankroll.get("history", [])
    balance  = bankroll.get("balance", 0)
    abertos  = [t for t in history if t.get("result") == "OPEN"]
    fechados = [t for t in history if fechado_verificado(t)]
    wins     = [t for t in fechados if t.get("result") == "WIN"]
    pnl      = sum(t.get("pnl", 0) for t in fechados)
    win_rate = round(len(wins)/len(fechados)*100,1) if fechados else 0
    exposicao = sum(t.get("stake",0) for t in abertos)

    ultimos = fechados[-5:] if fechados else []
    trades_str = ""
    for t in ultimos:
        trades_str += (
            f"\n- {t.get('city')} {t.get('market_date')} | "
            f"{t.get('result')} | Stake ${t.get('stake',0):.2f} | "
            f"PnL ${t.get('pnl',0):+.2f} | "
            f"Model {t.get('model_prob',0)*100:.0f}% vs Mkt {t.get('market_price',0)*100:.0f}%"
        )

    abertos_str = ""
    for t in abertos[:8]:
        abertos_str += (
            f"\n- {t.get('city')} {t.get('market_date')} | "
            f"Stake ${t.get('stake',0):.2f} | "
            f"Model {t.get('model_prob',0)*100:.0f}% vs Mkt {t.get('market_price',0)*100:.0f}%"
        )

    validacao_str = ""
    if fechados and any(t.get("model_prob") for t in fechados):
        def _prob_lado(t):
            p = t.get("model_prob", 0) or 0
            return (1.0 - p) if str(t.get("side", "YES")).upper() == "NO" else p
        brier_scores = [
            (_prob_lado(t) - (1.0 if t.get("result") == "WIN" else 0))**2
            for t in fechados if t.get("model_prob")
        ]
        if brier_scores:
            brier_mean = round(sum(brier_scores) / len(brier_scores), 4)
            validacao_str = f"\n- Brier Score médio: {brier_mean}"

    try:
        from config import (
            MIN_PROB_ABOVE_BELOW, MIN_PRICE, MIN_TARGET_ZSCORE,
            MAX_POSITION, MAX_TOTAL_EXPOSURE, MAX_OPEN_TRADES,
            START_BALANCE,
        )
    except Exception:
        MIN_PROB_ABOVE_BELOW = 0.72
        MIN_PRICE = 0.15
        MIN_TARGET_ZSCORE = 1.0
        MAX_POSITION = 4.0
        MAX_TOTAL_EXPOSURE = 20.0
        MAX_OPEN_TRADES = 5
        START_BALANCE = 100.0

    return f"""SIMULAÇÃO METEOROLÓGICA SEM DINHEIRO REAL

SITUACAO ATUAL:
- Saldo simulado inclui operações antigas sem validação oficial, ${balance:.2f}
- PnL simulado verificado após o corte, ${pnl:+.2f}
- Win rate: {win_rate}% ({len(wins)}W/{len(fechados)-len(wins)}L)
- Trades abertos: {len(abertos)} (exposição ${exposicao:.2f})
- Encerradas com confirmação após o corte, {len(fechados)}{validacao_str}

TRADES ABERTOS:{abertos_str if abertos_str else ' Nenhum'}

ÚLTIMOS TRADES FECHADOS:{trades_str if trades_str else ' Nenhum'}

SOBRE O BOT (Weather Quant v5.1):
- Usa Open-Meteo para forecast de temperatura máxima diária (22 cidades)
- Modelo Normal com sigma calibrado: D+1=4.0°C, D+2=4.5°C, D+3=5.0°C
- Filtros ativos: prob >= {MIN_PROB_ABOVE_BELOW*100:.0f}%, zscore >= {MIN_TARGET_ZSCORE:.1f}, market_price >= {MIN_PRICE:.2f}
- Kelly dinâmico: 50% base → 35% após 2 perdas → 25% após 3+ perdas
- Cooldown: 3 losses = 4h, 5 losses = 12h (settlement continua)
- Cap ${MAX_POSITION:.0f} por trade, exposição máxima ${MAX_TOTAL_EXPOSURE:.0f}, máximo {MAX_OPEN_TRADES} abertos
- Beijing e Hong Kong bloqueados (erro histórico > 5°C)
- Confirmação intra-dia para mercados D+0/D+1
- Settlement automático via scheduler horário
- Saldo inicial: ${START_BALANCE:.0f}

Responda de forma concisa em português. Máximo 3 parágrafos."""


def _perguntar_groq(pergunta_usuario):
    """
    Envia pergunta para Groq (api.groq.com), não xAI Grok.
    Usa llama-3.3-70b-versatile.
    Variável de ambiente: GROQ_API_KEY
    """
    contexto = _build_context()

    groq_api_key = os.environ.get("GROQ_API_KEY", "")

    if not groq_api_key:
        return "GROQ_API_KEY não configurada.\n\nAdicione a variável de ambiente com sua chave Groq (groq.com)."

    try:
        r = requests.post(
            "https://api.groq.com/openai/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {groq_api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": "llama-3.3-70b-versatile",
                "max_tokens": 600,
                "messages": [
                    {"role": "system", "content": contexto},
                    {"role": "user",   "content": pergunta_usuario},
                ],
            },
            timeout=30,
        )

        if r.status_code == 200:
            data = r.json()
            return data["choices"][0]["message"]["content"]
        else:
            data = r.json() if r.text else {}
            erro = data.get("error", {}).get("message", "erro desconhecido") if isinstance(data, dict) else str(data)
            return f"Erro Groq {r.status_code}: {erro}"

    except requests.exceptions.Timeout:
        return "Timeout — Groq demorou muito. Tente novamente."
    except requests.exceptions.ConnectionError as e:
        return f"Falha de conexão com Groq: {str(e)[:100]}"
    except Exception as e:
        return f"Erro ao conectar com Groq: {str(e)[:200]}"


# Aliases para compatibilidade com código existente
_perguntar_ia     = _perguntar_groq
_perguntar_claude = _perguntar_groq
_perguntar_grok   = _perguntar_groq  # alias para código antigo que ainda usa esse nome


# ──────────────────────────────────────────────────────────────
# COMANDOS DO TELEGRAM
# ──────────────────────────────────────────────────────────────

def processar_comando(texto):
    cmd = texto.lower().strip()

    if cmd == "/settlement":
        enviar_mensagem("Executando settlement...")
        try:
            # Em processo, sob o mesmo lock do bankroll — NÃO mais via
            # subprocesso paralelo (que escrevia o bankroll por fora do
            # processo principal, sem coordenação).
            from settlement import settle_all
            settle_all()
            from milestone_alert import notify_milestone
            notify_milestone()
            enviar_mensagem("Settlement executado!")
        except Exception as e:
            enviar_mensagem(f"Erro no settlement:\n<pre>{str(e)[:400]}</pre>")

    elif cmd == "/progresso":
        try:
            from bankroll import load_bankroll
            from milestone_alert import format_progress
            from strategy import forward_summary
            m = forward_summary(load_bankroll().get("history", []))["milestone"]
            enviar_mensagem(format_progress(m))
        except Exception:
            enviar_mensagem("Progresso indisponível. Tente novamente mais tarde.")

    elif cmd == "/status":
        try:
            from bankroll import load_bankroll
            data = load_bankroll()
            saldo    = data.get("balance", 0)
            history  = data.get("history", [])
            abertos  = [t for t in history if t.get("result") == "OPEN"]
            fechados = [t for t in history if fechado_verificado(t)]
            wins     = [t for t in fechados if t.get("result") == "WIN"]
            taxa     = round(len(wins)/len(fechados)*100,1) if fechados else 0
            pnl      = sum(t.get("pnl",0) for t in fechados)
            expo     = sum(t.get("stake",0) for t in abertos)
            emoji    = "🟢" if pnl >= 0 else "🔴"

            det = "".join(
                f"\n  • {t.get('city','?')} {t.get('market_date','?')} "
                f"${t.get('stake',0):.2f} @ {t.get('model_prob',0)*100:.0f}%"
                for t in abertos[:6]
            )

            enviar_mensagem(
                f"<b>STATUS · SIMULAÇÃO</b>\n\n"
                f"Saldo com histórico legado <b>${saldo:.2f}</b> | Exposição ${expo:.2f}\n"
                f"Abertos: {len(abertos)}{det}\n"
                f"Verificados após o corte {len(fechados)} ({len(wins)}W/{len(fechados)-len(wins)}L)\n"
                + (f"Acertos {taxa}%\n{emoji} PnL verificado <b>${pnl:+.2f}</b>"
                   if fechados else "Ainda sem resultados verificados para medir o desempenho.")
            )
        except Exception as e:
            enviar_mensagem(f"Erro ao ler status: {e}")

    elif cmd == "/validacao":
        try:
            from validacao import gerar_relatorio
            gerar_relatorio(enviar_telegram=True)
        except Exception as e:
            enviar_mensagem(f"Erro na validacao: {e}")

    elif cmd == "/health":
        try:
            from dashboard import load_data
            from operational_health import build_operational_health

            data, warning = load_data()
            health = build_operational_health(data or {}, warning)
            counts = health.get("decision_counts", {})
            enviar_mensagem(
                "<b>HEALTH OPERACIONAL</b>\n\n"
                f"Status: <b>{health.get('status')}</b>\n"
                f"Resumo: {health.get('summary')}\n"
                f"Bot ativo: {health.get('bot_active')}\n"
                f"DB ok: {health.get('db_ok')} ({health.get('data_source')})\n"
                f"Ultima decisao: {health.get('last_decision_ts')}\n"
                f"Idade decisao: {health.get('last_decision_age_seconds')}s\n"
                f"Motivo dominante: {health.get('dominant_block_reason')}\n\n"
                f"Decisoes recentes: {counts.get('total', 0)} | "
                f"bloqueadas {counts.get('blocked', 0)} | "
                f"trades {counts.get('recorded', 0)} | "
                f"sinais {counts.get('signal', 0)} | "
                f"erros {counts.get('error', 0)}"
            )
        except Exception as e:
            enviar_mensagem(f"Erro ao ler health: {e}")

    elif cmd.startswith("/resetbankroll"):
        parts = cmd.split()
        confirm_token = parts[1] if len(parts) > 1 else ""
        if confirm_token != "confirmar":
            try:
                valor = float(parts[1]) if len(parts) > 1 else 200.0
            except Exception:
                valor = 200.0
            enviar_mensagem(
                f"<b>CONFIRMAÇÃO NECESSÁRIA</b>\n\n"
                f"Estás prestes a resetar o bankroll para <b>${valor:.2f}</b>, "
                f"apagando TODO o histórico de trades.\n\n"
                f"Isto é irreversível.\n\n"
                f"Para confirmar, envia:\n"
                f"<code>/resetbankroll confirmar {valor:g}</code>"
            )
            return
        # Segundo passo: CONFIRMAR presente
        try:
            valor = float(parts[2]) if len(parts) > 2 else 200.0
            valor = max(10.0, min(valor, 10000.0))
        except Exception:
            valor = 200.0
        try:
            from bankroll import reset_bankroll
            reset_bankroll(valor)
            enviar_mensagem(
                f"<b>BANKROLL RESETADO</b>\n\n"
                f"Novo saldo: <b>${valor:.2f}</b>\n"
                f"Histórico zerado.\n\n"
                f"Bot vai começar com dados limpos no próximo ciclo."
            )
        except Exception as e:
            enviar_mensagem(f"Erro ao resetar: {e}")

    elif cmd == "/help":
        enviar_mensagem(
            "<b>⚡ WEATHER QUANT BOT — COMANDOS</b>\n\n"
            "/progresso               — Primeiras 110 simulações verificadas\n"
            "/status                  — Saldo e trades abertos\n"
            "/health                  — Saúde operacional do loop\n"
            "/validacao               — Relatório do modelo\n"
            "/settlement              — Liquidar agora\n"
            "/resetbankroll [valor]   — Resetar saldo (exige CONFIRMAR)\n"
            "/help                    — Esta mensagem\n\n"
            "<b>💬 Conversa livre com IA</b>\n"
            "<i>Manda qualquer pergunta — a IA (Groq llama-3.3-70b) "
            "analisa o bot em tempo real e responde.</i>\n\n"
            "Exemplos:\n"
            "• Como está o desempenho?\n"
            "• Quais trades estão abertos?\n"
            "• O modelo está calibrado?\n"
            "• Vale a pena continuar apostando?"
        )

    else:
        logger.info("[Groq] Processando: %s", texto[:50])
        resposta = _perguntar_groq(texto)
        enviar_mensagem(resposta)


# ──────────────────────────────────────────────────────────────
# LISTENER LONG-POLLING
# ──────────────────────────────────────────────────────────────

def _chat_autorizado(msg: dict) -> bool:
    """
    Só o CHAT_ID configurado pode comandar o bot. Sem isto, qualquer
    pessoa que encontre o bot no Telegram pode resetar o bankroll ou
    disparar settlement.
    """
    try:
        chat_id = str(msg.get("chat", {}).get("id", ""))
        return bool(CHAT_ID) and chat_id == str(CHAT_ID)
    except Exception:
        return False


def iniciar_listener():
    if not TELEGRAM_TOKEN or not CHAT_ID:
        logger.info("Telegram sem configuração. Listener desativado.")
        return False

    def listen():
        for attempt in range(3):
            if destino_privado():
                logger.info("Telegram · destino privado da amostra confirmado=True")
                break
            if attempt < 2:
                time.sleep(3)
        else:
            logger.warning("Telegram · destino privado da amostra confirmado=False")
        offset = -1
        logger.info("Listener Telegram iniciado...")
        while True:
            try:
                r = requests.get(
                    f"{TELEGRAM_API}/getUpdates",
                    params={"offset": offset, "timeout": 30},
                    timeout=35,
                )
                if r.status_code == 200:
                    dados = r.json()
                    if dados.get("ok") and dados.get("result"):
                        for update in dados["result"]:
                            offset = update["update_id"] + 1
                            msg    = update.get("message", {})
                            texto  = msg.get("text", "").strip()
                            if not texto:
                                continue
                            # PATCH: trava de segurança reativada — estava
                            # comentada ("diagnóstico"), o que permitia
                            # qualquer chat executar comandos sensíveis
                            # (/resetbankroll, /settlement).
                            if not _chat_autorizado(msg):
                                logger.warning("Telegram · chat não autorizado ignorado")
                                continue
                            processar_comando(texto)
                time.sleep(1)
            except Exception as e:
                logger.error("Erro do listener Telegram (%s)", type(e).__name__)
                time.sleep(5)

    Thread(target=listen, daemon=True).start()
    return True


if __name__ == "__main__":
    print("Testando Telegram...")
    ok = enviar_mensagem("Notificador OK!")
    print("OK" if ok else "Falhou")
