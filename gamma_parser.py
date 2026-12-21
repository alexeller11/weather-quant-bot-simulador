"""Gamma parser."""


import json
import logging
import math
import re
import time
from datetime import datetime, timedelta

import requests

from bankroll import canonical_market_base, normalize_city_slug
from config import (
    CITY_SLUG_ALIASES, CITIES,
    MIN_MARKET_LIQUIDITY,
    MIN_MARKET_VOLUME,
    MAX_IMPLIED_SPREAD,
    MAX_FORECAST_DAY,
)
from forecast import city_today

logger = logging.getLogger(__name__)


def _to_float(value, default=None):
    try:
        if value in (None, ""):
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _parse_clob_tokens(market: dict):
    """Parse clob tokens."""


    version = str(market.get("version") or "v1").lower()
    if version == "v2":
        raw = market.get("positionIds")
    elif version == "v1":
        raw = market.get("clobTokenIds") or market.get("clob_token_ids")
    else:
        return "", ""
    if not raw:
        return "", ""
    try:
        ids = json.loads(raw) if isinstance(raw, str) else raw
    except Exception:
        return "", ""
    if not isinstance(ids, (list, tuple)) or len(ids) != 2 or ids[0] == ids[1]:
        return "", ""
    yes, no = (str(v or "").strip() for v in ids)
    if not all(re.fullmatch(r"[1-9][0-9]{0,77}|0x[0-9a-fA-F]{64}", v) for v in (yes, no)):
        return "", ""
    if int(yes, 0) == int(no, 0) or not all(0 < int(v, 0) < 2**256 for v in (yes, no)):
        return "", ""
    return yes, no


BASE_URL = "https://gamma-api.polymarket.com"
HEADERS  = {"User-Agent": "Mozilla/5.0"}


def _get_city_slugs(city):
    slug = normalize_city_slug(city)
    aliases = CITY_SLUG_ALIASES.get(slug, [slug])
    out = []
    for candidate in [slug, *aliases]:
        candidate = normalize_city_slug(candidate)
        if candidate and candidate not in out:
            out.append(candidate)
    return out or [slug]


def safe_request(url, retries=2, timeout=8):
    for attempt in range(retries):
        try:
            r = requests.get(url, headers=HEADERS, timeout=timeout)
            if r.status_code == 200:
                return r.json()
            if r.status_code == 429:
                logger.warning(f"Rate limit (429) para {url}")
                continue
            logger.warning(f"HTTP {r.status_code} para {url}")
        except Exception as e:
            logger.warning(f"Request error (tentativa {attempt+1}): {e}")
        if attempt < retries - 1:
            time.sleep(min(2 ** attempt, 4))
    return None


def detect_unit(question):
    """Detecta unidade da temperatura na pergunta."""
    q = question.lower()
    if "fahrenheit" in q or "°f" in q:
        return "F"
    if "celsius" in q or "°c" in q:
        return "C"

    # Busca por padrões como "72F" ou "22C"
    if re.search(r'\d+\s*f(?!\w)', q):
        return "F"
    if re.search(r'\d+\s*c(?!\w)', q):
        return "C"

    # Heurística: se números > 45 sem unidade explícita, provavelmente °F
    # (Abaixado de 55 para 45 para capturar dias amenos nos EUA)
    nums = re.findall(r'-?\d+', question)
    if nums:
        max_val = max(int(n) for n in nums)
        if max_val > 45:
            return "F"
    return "C"


_NUM = r'(-?\d+(?:\.\d+)?)'

_RE_ABOVE  = re.compile(_NUM + r'\s*°?\s*[CcFf]?\s+or\s+(?:higher|above)', re.IGNORECASE)
_RE_BELOW  = re.compile(_NUM + r'\s*°?\s*[CcFf]?\s+or\s+(?:below|lower)', re.IGNORECASE)
# Bucket "48-49°F" / "-4 - -3°C": unidade OBRIGATÓRIA após o limite superior
_RE_RANGE2 = re.compile(_NUM + r'\s*[-–]\s*' + _NUM + r'\s*°\s*[CcFf]')
_RE_EXACT  = re.compile(_NUM + r'\s*°\s*[CcFf]')


def parse_question(question):
    """
    Reconhece os formatos da Polymarket:
      - "50°F or higher"     → above,  target=50,   unit=F
      - "-2°C or below"      → below,  target=-2,   unit=C
      - "48-49°F"            → range2, lo=48 hi=49, unit=F
      - "-4--3°C"            → range2, lo=-4 hi=-3, unit=C
      - "24°C"               → exact,  target=24,   unit=C
    """
    q = question.strip()
    unit = detect_unit(q)

    m = _RE_ABOVE.search(q)
    if m:
        target = float(m.group(1))
        return {"condition": "above", "target": target, "unit": unit}

    m = _RE_BELOW.search(q)
    if m:
        target = float(m.group(1))
        return {"condition": "below", "target": target, "unit": unit}

    m = _RE_RANGE2.search(q)
    if m:
        lo = float(m.group(1))
        hi = float(m.group(2))
        if hi < lo:
            lo, hi = hi, lo
        mid = round((lo + hi) / 2, 1)
        return {
            "condition": "range2",
            "target":    mid,
            "target_lo": lo,
            "target_hi": hi,
            "unit":      unit,
        }

    m = _RE_EXACT.search(q)
    if m:
        target = float(m.group(1))
        return {"condition": "exact", "target": target, "unit": unit}

    logger.info(f"  Ignorado (formato não reconhecido): {question}")
    return None


def market_is_healthy(yes_price, no_price, market=None):
    """Market is healthy."""


    try:
        yes_price = float(yes_price)
        no_price  = float(no_price)
    except Exception:
        return False, "precos_invalidos"

    if not (0 < yes_price < 1 and 0 < no_price < 1):
        return False, "preco_fora_de_0_1"

    # Rejeita mercados completamente resolvidos
    if yes_price < 0.03 or yes_price > 0.97:
        return False, "mercado_resolvido"

    spread = abs((yes_price + no_price) - 1.0)
    if spread > MAX_IMPLIED_SPREAD:
        return False, f"spread_alto({spread:.3f})"

    if market:
        liquidity = _to_float(market.get("liquidity", market.get("liquidityNum")))
        volume = _to_float(market.get("volume", market.get("volumeNum")))
        if any(v is not None and not math.isfinite(v) for v in (liquidity, volume)):
            return False, "liquidez_ou_volume_invalido"
        if liquidity is not None and liquidity < MIN_MARKET_LIQUIDITY:
            return False, f"liquidez_baixa({liquidity:.0f})"
        if volume is not None and volume < MIN_MARKET_VOLUME:
            return False, f"volume_baixo({volume:.0f})"

    return True, "ok"


def _slug_variants(city, d):
    """Gera variantes de slug para a cidade e data completa."""
    month = d.strftime('%B').lower()
    day   = d.day
    year  = d.year
    variants = []
    for alias in _get_city_slugs(city):
        variants.append(f"highest-temperature-in-{alias}-on-{month}-{day}-{year}")
    out = []
    for item in variants:
        if item not in out:
            out.append(item)
    return out


def matches_event(event, city, day):
    """O ano é obrigatório para não reutilizar contratos da temporada anterior."""
    if not isinstance(event, dict) or event.get("closed") or event.get("archived"):
        return False
    slug = str(event.get("slug") or "").lower()
    if event.get("active") is False:
        return False
    return slug.endswith(f"-{day.year}") and slug in _slug_variants(city, day)


def open_contract(market):
    """A Gamma ainda pode exibir probabilidades de contratos suspensos."""
    return (market.get("active") is True and market.get("closed") is False
            and market.get("acceptingOrders") is True
            and not market.get("archived") and market.get("enableOrderBook") is not False)


def taker_rate(market):
    """Taxa de entrada conforme a Gamma. Uma curva desconhecida não é simulada."""
    if market.get("feesEnabled") is False:
        return 0.0
    schedule = market.get("feeSchedule")
    if not isinstance(schedule, dict) or _to_float(schedule.get("exponent", 1)) != 1:
        return None
    rate = _to_float(schedule.get("rate"))
    return rate if rate is not None and 0 < rate <= 1 else None


def _event_key(event):
    return str(event.get("id") or event.get("slug") or event.get("title") or event.get("name") or "")


_STATION_CODES = {c["slug"]: c.get("station_icao") for c in CITIES
                  if c.get("station_lat") is not None and c.get("station_lon") is not None}


def station_matches(city_slug, event, market):
    """Confere a referência de cada mercado antes de usar a previsão local."""
    code = _STATION_CODES.get(city_slug)
    if not code:
        return False
    references = set()
    for item in (market, event):
        for field in ("resolutionSource", "description"):
            text = str(item.get(field) or "")
            codes = re.findall(
                r"(?:[?&]site=|wunderground\.com/(?:[\w.-]+/)+)([a-z]{4})\b",
                text, re.I,
            )
            references.update(v.upper() for v in codes)
            if re.search(rf"\b{re.escape(code)}\b", text, re.I):
                references.add(code)
    return references == {code}


def fetch_markets(city):
    """Fetch markets."""


    city_slug = normalize_city_slug(city)
    all_markets = []
    seen_market_keys = set()

    local_today = datetime.strptime(city_today(city_slug), "%Y-%m-%d").date()

    for i in range(0, MAX_FORECAST_DAY):  # D+0 até D+(MAX_FORECAST_DAY-1) locais
        d = local_today + timedelta(days=i)

        events = []
        seen_events = set()
        for slug in _slug_variants(city_slug, d):
            logger.debug(f"  Slug: {slug}")
            data = safe_request(f"{BASE_URL}/events?slug={slug}")
            if data and isinstance(data, list) and len(data) > 0:
                for event in data:
                    if not matches_event(event, city_slug, d):
                        continue
                    ekey = _event_key(event)
                    if ekey and ekey not in seen_events:
                        seen_events.add(ekey)
                        events.append(event)
            time.sleep(0.2)

        if not events:
            logger.info(f"  Sem evento para {city_slug} {d.strftime('%B %d')}")
            continue

        for event in events:
            event_slug = event.get("slug", "")
            event_id = event.get("id", "")
            for market in event.get("markets", []):
                try:
                    question  = market.get("question", "")
                    gamma_market_id = market.get("id")
                    if not re.fullmatch(r"[1-9][0-9]*", str(gamma_market_id or "")):
                        continue
                    if not open_contract(market):
                        continue
                    rate = taker_rate(market)
                    if rate is None:
                        logger.warning("Taxa indisponível ou incompatível, Gamma=%s", gamma_market_id)
                        continue
                    yes_token_id, no_token_id = _parse_clob_tokens(market)
                    if not yes_token_id or not no_token_id:
                        continue

                    if not station_matches(city_slug, event, market):
                        logger.warning("Estação ausente ou divergente: %s Gamma=%s", city_slug, gamma_market_id)
                        continue

                    outcome_prices = market.get("outcomePrices")
                    if not outcome_prices:
                        continue

                    prices = json.loads(outcome_prices) if isinstance(outcome_prices, str) else list(outcome_prices)
                    labels = market.get("outcomes")
                    if isinstance(labels, str):
                        labels = json.loads(labels)
                    if not isinstance(labels, list) or [str(v).upper() for v in labels] != ["YES", "NO"]:
                        continue
                    if len(prices) != 2:
                        continue

                    yes_price = float(prices[0])
                    no_price  = float(prices[1])

                    healthy, health_reason = market_is_healthy(yes_price, no_price, market)
                    if not healthy:
                        logger.info(
                            f"  Market rejeitado ({health_reason}) "
                            f"yes={yes_price:.3f} no={no_price:.3f}"
                        )
                        continue

                    parsed = parse_question(question)
                    if not parsed:
                        continue

                    market_key = canonical_market_base(
                        city=city_slug,
                        market_date=d.strftime("%Y-%m-%d"),
                        condition=parsed["condition"],
                        target=parsed["target"],
                        unit=parsed["unit"],
                        target_lo=parsed.get("target_lo"),
                        target_hi=parsed.get("target_hi"),
                    )
                    if market_key in seen_market_keys:
                        continue
                    seen_market_keys.add(market_key)

                    entry = {
                        "taker_rate":      rate,
                        "market_id":      market_key,
                        "market_key":     market_key,
                        "gamma_market_id": str(gamma_market_id),
                        "gamma_event_id":  str(event_id),
                        "question":       question,
                        "market_date":    d.strftime("%Y-%m-%d"),
                        "event_slug":     event_slug,
                        "city_slug":      city_slug,
                        "station_icao":   _STATION_CODES[city_slug],
                        "condition":      parsed["condition"],
                        "target":         parsed["target"],
                        "unit":           parsed["unit"],
                        "yes_price":      yes_price,
                        "no_price":       no_price,
                        "yes_token_id":   yes_token_id,
                        "no_token_id":    no_token_id,
                        "liquidity":      _to_float(market.get("liquidity") or market.get("liquidityNum")),
                        "volume":         _to_float(market.get("volume") or market.get("volumeNum")),
                        "spread":         round(abs((yes_price + no_price) - 1.0), 4),
                    }
                    if parsed["condition"] == "range2":
                        entry["target_lo"] = parsed["target_lo"]
                        entry["target_hi"] = parsed["target_hi"]

                    all_markets.append(entry)
                    logger.info(f"  OK: {parsed['condition']} {parsed['target']}°{parsed['unit']} @ {yes_price:.3f}")

                except Exception as e:
                    logger.warning(f"  Erro ao parsear market: {e}")

        time.sleep(0.8)

    return all_markets
