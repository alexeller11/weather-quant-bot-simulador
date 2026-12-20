#!/usr/bin/env python3
"""
settlement.py — Liquidação de trades

A Gamma decide a liquidação. Temperaturas servem apenas para calibração.
As consultas de rede ocorrem antes da atualização atômica.
"""

import logging
import json
import os
import time
import requests
from datetime import datetime, timezone, timedelta
from typing import Dict, List, Optional, Tuple

from market_resolution import fetch_market_resolution, settle_binary
from model import get_calibrator, get_ml_adjuster, delta_to_celsius
from bankroll import (
    load_bankroll,
    atomic_update,
    normalize_city_slug,
)
from forecast import city_today
from config import CITIES, MAX_OPEN_TRADE_DAYS, SETTLE_TEMP_RETRIES
from strategy import VERSION

logger = logging.getLogger("settlement")

_calibrator  = get_calibrator()
_ml_adjuster = get_ml_adjuster()


def get_actual_temperature(lat: float, lon: float, date: str) -> Optional[float]:
    """
    Máxima do DIA LOCAL `date` na coordenada.
    1) archive-api (ERA5) com timezone=auto;
    2) fallback: forecast-api com past_days=5.

    Retries com backoff exponencial (SETTLE_TEMP_RETRIES tentativas).
    """
    for attempt in range(SETTLE_TEMP_RETRIES):
        result = _fetch_actual_temperature(lat, lon, date)
        if result is not None:
            return result
        if attempt < SETTLE_TEMP_RETRIES - 1:
            backoff = min(2 ** (attempt + 1), 8)
            logger.info(f"Retry temperatura ({attempt+1}/{SETTLE_TEMP_RETRIES}) em {backoff}s")
            time.sleep(backoff)
    return None


def _fetch_actual_temperature(lat: float, lon: float, date: str) -> Optional[float]:
    """Single attempt to fetch actual temperature."""
    try:
        url = "https://archive-api.open-meteo.com/v1/archive"
        params = {
            "latitude":   lat,
            "longitude":  lon,
            "start_date": date,
            "end_date":   date,
            "daily":      "temperature_2m_max",
            "timezone":   "auto",
        }
        resp = requests.get(url, params=params, timeout=15)
        resp.raise_for_status()
        data = resp.json()
        days  = data.get("daily", {}).get("time", []) or []
        temps = data.get("daily", {}).get("temperature_2m_max", []) or []
        for d, t in zip(days, temps):
            if d == date and t is not None:
                return float(t)
        raise ValueError("Temperatura ausente no archive")
    except Exception as e:
        logger.warning(f"archive-api indisponível para ({lat},{lon}) em {date}: {e}")

    try:
        url = "https://api.open-meteo.com/v1/forecast"
        params = {
            "latitude":  lat,
            "longitude": lon,
            "daily":     "temperature_2m_max",
            "timezone":  "auto",
            "past_days": 5,
            "forecast_days": 1,
        }
        resp = requests.get(url, params=params, timeout=15)
        resp.raise_for_status()
        data = resp.json()
        days  = data.get("daily", {}).get("time", []) or []
        temps = data.get("daily", {}).get("temperature_2m_max", []) or []
        for d, t in zip(days, temps):
            if d == date and t is not None:
                logger.info(f"Temperatura real via forecast-api (past_days): {date} = {t}°C")
                return float(t)
        raise ValueError(f"Data {date} fora da janela past_days")
    except Exception as e:
        logger.error(f"Temperatura real indisponível para ({lat},{lon}) em {date}: {e}")
        return None


def _get_city_coordinates(city_name: str) -> tuple:
    """
    Coordenadas de RESOLUÇÃO da cidade (slug, display ou alias).

    Usa station_lat/station_lon quando definidas — a liquidação tem de
    usar o mesmo ponto que o forecast, e esse ponto tem de ser a estação
    que resolve o mercado. Cidades inativas continuam pesquisáveis aqui
    de propósito: trades já abertos precisam liquidar.
    """
    from config import resolution_coords

    name_lower = city_name.strip().lower()

    def _match(city: dict) -> bool:
        if city.get("slug", "").lower() == name_lower:
            return True
        if city.get("display", "").lower() == name_lower:
            return True
        if name_lower in [a.lower() for a in city.get("aliases", [])]:
            return True
        # Fallback compat: se existir chave "name" legada
        if city.get("name", "").lower() == name_lower:
            return True
        return False

    try:
        cities_path = os.path.join(os.path.dirname(__file__), "cities.json")
        with open(cities_path, "r", encoding="utf-8") as f:
            cities = json.load(f)
        for city in cities:
            if _match(city):
                return resolution_coords(city)
    except Exception as e:
        logger.warning(f"cities.json: {e}")

    try:
        from config import ALL_CITIES
        for city in ALL_CITIES:
            if _match(city):
                return resolution_coords(city)
    except Exception:
        pass

    logger.error(f"Coordenadas não encontradas para: {city_name}")
    return None, None


def _trade_is_ready(trade: Dict) -> bool:
    market_date_str = trade.get("market_date", "")
    if not market_date_str:
        return False
    try:
        market_date = datetime.strptime(market_date_str, "%Y-%m-%d").date()
        slug = normalize_city_slug(trade.get("city", ""))
        local_today = datetime.strptime(city_today(slug), "%Y-%m-%d").date()
        return market_date < local_today
    except Exception:
        return False


def _entry_hour_utc(trade: Dict) -> int:
    raw = trade.get("entry_time") or ""
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).hour
    except Exception:
        return datetime.now(timezone.utc).hour


def _compute_settlement(trade: Dict, actual_temp_c: float) -> Dict:
    """
    Calcula o trade liquidado (puro: sem I/O, sem efeitos colaterais).
    Retorna o dict do trade com result/pnl/fee/real_temp_c/exit_time e
    o crédito de settlement em trade["_settlement_credit"] (interno).
    """
    condition   = (trade.get("type") or "ABOVE").upper()
    target      = float(trade.get("target", 0))
    unit        = (trade.get("unit") or "C").upper()
    target_lo   = trade.get("target_lo")
    target_hi   = trade.get("target_hi")

    if unit == "F":
        target_c = (target - 32) * 5 / 9
        lo_c = ((target_lo - 32) * 5 / 9) if target_lo is not None else None
        hi_c = ((target_hi - 32) * 5 / 9) if target_hi is not None else None
    else:
        target_c = target
        lo_c = target_lo
        hi_c = target_hi

    half_exact  = delta_to_celsius(0.5, unit)
    half_range2 = delta_to_celsius(1.0, unit)

    if condition == "ABOVE":
        won = actual_temp_c >= target_c
    elif condition == "BELOW":
        won = actual_temp_c <= target_c
    elif condition == "RANGE2":
        if lo_c is not None and hi_c is not None:
            if lo_c > hi_c:
                lo_c, hi_c = hi_c, lo_c
            won = lo_c <= actual_temp_c <= hi_c
        else:
            won = abs(actual_temp_c - target_c) <= half_range2
    else:  # EXACT
        won = abs(actual_temp_c - target_c) <= half_exact

    # Apenas simulações offline utilizam a temperatura como desfecho.
    settled = settle_binary(trade, bool(won))
    settled["real_temp_c"] = actual_temp_c
    settled["exit_time"] = datetime.now(timezone.utc).isoformat()
    settled["_settlement_credit"] = round(float(trade["stake"]) + settled["pnl"], 4)
    return settled


def settle_trade(trade: Dict, bankroll_data: Dict) -> Dict:
    """REMOVIDA — operava o bankroll fora de lock. Use settle_all()."""
    raise NotImplementedError(
        "settle_trade() foi removida: operava o bankroll fora de lock e "
        "podia corromper o saldo em execucao concorrente. Use settle_all()."
    )


def settle_all():
    # 1) Leitura SEM lock para descobrir o que está pronto.
    snapshot   = load_bankroll()
    history    = snapshot.get("history", [])
    open_trades = [t for t in history if t.get("result") == "OPEN"]
    ready       = [t for t in open_trades if _trade_is_ready(t)]

    if not ready:
        logger.info(f"Settlement: {len(open_trades)} abertos, nenhum pronto.")

        return

    # Cada faixa de temperatura tem seu próprio mercado. Uma falha de rede
    # não permite presumir vitória, derrota ou reembolso, mesmo após o prazo.
    outcomes = {}
    temps = {}
    stale_limit = datetime.now(timezone.utc).date() - timedelta(days=MAX_OPEN_TRADE_DAYS)
    for t in ready:
        gid = str(t.get("gamma_market_id") or "").strip()
        if gid not in outcomes:
            outcomes[gid] = fetch_market_resolution(gid)
        city = t.get("city") or ""
        mdate = t["market_date"]
        if outcomes[gid] is None:
            if mdate < stale_limit.isoformat() or not gid:
                logger.warning("Resolução pendente: %s %s Gamma=%s", city, mdate, gid or "ausente")
            continue
        key = (city.lower(), mdate)
        if key not in temps and t.get("forecast_c") is not None:
            lat, lon = _get_city_coordinates(city)
            if lat is not None and lon is not None:
                temps[key] = get_actual_temperature(lat, lon, mdate)

    if not any(outcomes.values()):
        logger.info("Settlement: aguardando resolução oficial.")
        return

    # 3) Aplica TUDO numa única seção crítica (atomic_update).
    settled_trades: List[Dict] = []
    summary = {"wins": 0, "losses": 0, "total_pnl": 0.0, "saldo": 0.0}

    def _mutator(data):
        hist = data.get("history", [])
        changed = False
        for i, tr in enumerate(hist):
            if tr.get("result") != "OPEN" or not _trade_is_ready(tr):
                continue
            key = ((tr.get("city", "") or "").lower(), tr.get("market_date", ""))
            gid = str(tr.get("gamma_market_id") or "").strip()
            outcome = outcomes.get(gid)
            if outcome not in ("YES", "NO"):
                continue
            try:
                settled = settle_binary(tr, outcome == "YES")
            except (KeyError, ValueError, TypeError) as exc:
                logger.warning("Trade inválido Gamma=%s: %s", gid, exc)
                continue
            settled.update(real_temp_c=temps.get(key), resolution_source="polymarket_gamma",
                           resolution_verified=True, exit_time=datetime.now(timezone.utc).isoformat())
            credit = round(float(tr["stake"]) + settled["pnl"], 4)
            data["balance"] = round(float(data.get("balance", 0)) + credit, 4)
            hist[i] = settled
            changed = True
            settled_trades.append(settled)
            if settled["result"] == "WIN":
                summary["wins"] += 1
            else:
                summary["losses"] += 1
            summary["total_pnl"] += float(settled.get("pnl", 0))
        if changed:
            data["history"] = hist
            summary["saldo"] = float(data.get("balance", 0))
        return changed

    atomic_update(_mutator)

    if not settled_trades:
        logger.info("Settlement: nada liquidado (sem resolução ou já liquidado).")
        return

    logger.info(
        f"Settlement: {summary['wins']}W/{summary['losses']}L "
        f"PnL={summary['total_pnl']:+.2f} Saldo=${summary['saldo']:.2f}"
    )

    # 4) Efeitos colaterais SOMENTE APÓS persistir o bankroll.
    for settled in settled_trades:
        city        = settled.get("city", "")
        market_date = settled.get("market_date", "")
        condition   = (settled.get("type") or "ABOVE").upper()
        target      = float(settled.get("target", 0))
        unit        = (settled.get("unit") or "C").upper()
        stake       = float(settled.get("stake", 0))
        model_prob  = float(settled["model_prob"]) if settled.get("model_prob") is not None else 0.5
        side_prob = 1 - model_prob if settled.get("side") == "NO" else model_prob
        forecast_c  = settled.get("forecast_c")
        day_offset  = settled.get("forecast_day", 1)
        won         = settled.get("result") == "WIN"
        pnl         = float(settled.get("pnl", 0))
        actual_temp_c = settled.get("real_temp_c")

        logger.info(
            f"{'WIN' if won else 'LOSS'}: {city} {condition} {target}°{unit} "
            f"Gamma={settled['gamma_market_id']} PnL={pnl:+.2f}"
        )

        station = next((c.get("station_icao") for c in CITIES if c["display"] == city), None)
        eligible = (settled.get("strategy_version") == VERSION and station
                    and settled.get("station_icao") == station)
        if eligible and settled.get("raw_model_prob") is not None:
            try:
                _ml_adjuster.update(
                    model_prob=settled["raw_model_prob"], day_offset=day_offset,
                    city=city, calibrator=_calibrator,
                    market_resolved_yes=bool(settled.get("market_yes", won)),
                    hour_utc=_entry_hour_utc(settled),
                )
            except Exception as e:
                logger.warning(f"ML update: {e}")

        if eligible and settled.get("forecast_c_raw") is not None and actual_temp_c is not None:
            raw_forecast = settled.get("forecast_c_raw")
            if raw_forecast is None:
                raw_forecast = forecast_c
            try:
                _calibrator.record_trade_result(
                    city=city, day_offset=day_offset,
                    predicted_temp=float(raw_forecast),
                    actual_temp=float(actual_temp_c),
                    condition=condition,
                    market_date=market_date,
                )
            except Exception as e:
                logger.warning(f"Calibração: {e}")

        try:
            if won:
                from notificador import notificar_settlement_win
                notificar_settlement_win(
                    city=city, market_date=market_date, target=target, unit=unit,
                    stake=stake, pnl=pnl, saldo=summary["saldo"],
                    model_prob=side_prob, real_temp_c=actual_temp_c,
                )
            else:
                from notificador import notificar_settlement_loss
                notificar_settlement_loss(
                    city=city, market_date=market_date, target=target, unit=unit,
                    stake=stake, pnl=pnl, saldo=summary["saldo"],
                    model_prob=side_prob, real_temp_c=actual_temp_c,
                )
        except Exception as e:
            logger.warning(f"Telegram settlement: {e}")

    if summary["wins"] + summary["losses"] > 0:
        try:
            from notificador import notificar_settlement_resumo
            notificar_settlement_resumo(
                total_resolved=summary["wins"] + summary["losses"],
                wins=summary["wins"], losses=summary["losses"],
                total_pnl=summary["total_pnl"], saldo=summary["saldo"],
            )
        except Exception as e:
            logger.warning(f"Telegram resumo: {e}")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    settle_all()
