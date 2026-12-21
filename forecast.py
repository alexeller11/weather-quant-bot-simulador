
import logging
import math
import requests
import time
from datetime import datetime, timezone, timedelta

from config import (
    CITY_COORDS,
    CITIES,
    CITY_TZ,
    CITY_SLUG_NORMALIZE,
    BIAS_WINDOW_DAYS,
    BIAS_MIN_SAMPLES,
    FORECAST_RETRIES,
    FORECAST_RETRY_STATUS,
    FORECAST_RETRY_BACKOFF_BASE,
    FORECAST_RETRY_BACKOFF_CAP,
    OPENWEATHERMAP_KEY,
)

logger = logging.getLogger(__name__)
MET_NO_USER_AGENT = "weather-quant-bot/1.0 github.com/alexeller11/weather-quant-bot-simulador"

try:
    from zoneinfo import ZoneInfo
except ImportError:
    ZoneInfo = None


def city_now(city_slug):
    """datetime atual no fuso da cidade (fallback: UTC)."""
    tz_name = CITY_TZ.get(city_slug)
    if tz_name and ZoneInfo is not None:
        try:
            return datetime.now(ZoneInfo(tz_name))
        except Exception:
            pass
    return datetime.now(timezone.utc)


def city_today(city_slug):
    """'Hoje' no fuso da cidade, como string ISO 'YYYY-MM-DD'."""
    return city_now(city_slug).strftime("%Y-%m-%d")


# =========================================================
# BIAS CORRECTION
# =========================================================

_BIAS_CACHE = {}
_BIAS_CACHE_TTL = 3600


def _city_raw_to_slug(city_raw, slug_normalize):
    slug = slug_normalize.get(city_raw.strip().lower())
    if slug:
        return slug
    return city_raw.lower().replace(" ", "-").replace("_", "-").strip()


def compute_bias(city_slug):
    """
    Calcula bias medio do Open-Meteo para a cidade.
    bias = mean(forecast_c_raw - real_temp_c) com a estação e resolução verificadas.
    Cada (market_date, forecast_day) conta UMA vez.
    Retorna (bias_c, n_samples).
    """
    now = time.time()

    cached = _BIAS_CACHE.get(city_slug)
    if cached:
        bias_c, n, computed_at = cached
        if now - computed_at < _BIAS_CACHE_TTL:
            return bias_c, n

    try:
        from bankroll import load_bankroll
    except Exception as e:
        logger.warning(f"[bias] erro ao importar bankroll: {e}")
        return 0.0, 0

    from validacao import fechado_verificado
    from strategy import VERSION
    current = datetime.now(timezone.utc)
    cutoff = current - timedelta(days=BIAS_WINDOW_DAYS)
    station = next((c.get("station_icao") for c in CITIES if c["slug"] == city_slug), None)
    if not station:
        return 0.0, 0
    try:
        history = load_bankroll()["history"]
    except Exception as exc:
        logger.warning("[bias] erro ao carregar histórico: %s", exc)
        return 0.0, 0

    samples = {}
    for t in history:
        if (t.get("strategy_version") != VERSION or t.get("station_icao") != station
                or not fechado_verificado(t)
                or _city_raw_to_slug(t.get("city", ""), CITY_SLUG_NORMALIZE) != city_slug):
            continue
        try:
            exit_dt = datetime.fromisoformat(t["exit_time"].replace("Z", "+00:00"))
            if not cutoff <= exit_dt <= current:
                continue
            err = float(t["forecast_c_raw"]) - float(t["real_temp_c"])
            if math.isfinite(err):
                samples[(t["market_date"], int(t["forecast_day"]))] = err
        except (ValueError, TypeError, KeyError, AttributeError):
            continue

    errors = list(samples.values())

    if len(errors) < BIAS_MIN_SAMPLES:
        _BIAS_CACHE[city_slug] = (0.0, len(errors), now)
        return 0.0, len(errors)

    bias_c = sum(errors) / len(errors)
    _BIAS_CACHE[city_slug] = (round(bias_c, 3), len(errors), now)

    logger.info(
        f"[bias] {city_slug}: bias={bias_c:+.2f}°C "
        f"({len(errors)} amostras, últimos {BIAS_WINDOW_DAYS}d)"
    )
    return round(bias_c, 3), len(errors)


def get_corrected_forecast(city_slug, forecast_day):
    """Get corrected forecast."""


    raw = get_forecast(city_slug, forecast_day)
    if raw is None or raw[0] is None:
        return None, None, 0.0, None

    forecast_c, raw_sigma = raw
    bias_c, n_samples = compute_bias(city_slug)

    corrected = round(float(forecast_c) - bias_c, 2)

    if bias_c != 0.0:
        logger.info(
            f"[bias] {city_slug} d{forecast_day}: "
            f"{forecast_c:.1f}°C → {corrected:.1f}°C "
            f"(bias={bias_c:+.2f}°C, n={n_samples})"
        )

    return corrected, raw_sigma, bias_c, forecast_c


# =========================================================
# CACHE COM TTL
# =========================================================

_FORECAST_CACHE = {}
_CACHE_TIME     = {}

CACHE_TTL_SECONDS = 3600

# =========================================================
# FORECAST
# =========================================================

def _request_forecast_with_retry(url, params, city_slug):
    """Request forecast with retry."""


    last_status = None
    for attempt in range(FORECAST_RETRIES):
        try:
            r = requests.get(url, params=params, timeout=20)
        except Exception as e:
            logger.warning(f"[forecast] {city_slug}: erro de rede (tentativa {attempt+1}/{FORECAST_RETRIES}): {e}")
            last_status = None
        else:
            if r.status_code == 200:
                return r
            last_status = r.status_code
            if r.status_code not in FORECAST_RETRY_STATUS:
                logger.warning(f"[forecast] {city_slug}: erro status={r.status_code}")
                return None

        if attempt < FORECAST_RETRIES - 1:
            backoff = min(FORECAST_RETRY_BACKOFF_BASE * (2 ** attempt), FORECAST_RETRY_BACKOFF_CAP)
            logger.info(
                f"[forecast] {city_slug}: retry {attempt+1}/{FORECAST_RETRIES} "
                f"em {backoff}s (status={last_status})"
            )
            time.sleep(backoff)

    logger.warning(f"[forecast] {city_slug}: esgotou {FORECAST_RETRIES} tentativas (ultimo status={last_status})")
    return None


def _target_date_for_forecast_day(city_slug, forecast_day):
    """Data (dia LOCAL da cidade) correspondente a forecast_day: 1=hoje, 2=amanha..."""
    local_today = datetime.strptime(city_today(city_slug), "%Y-%m-%d").date()
    return local_today + timedelta(days=forecast_day - 1)


def _base_sigma_for_day(forecast_day):
    base_sigma_by_day = {1: 4.0, 2: 4.5, 3: 5.0, 4: 5.5, 5: 6.0}
    return round(base_sigma_by_day.get(forecast_day, 6.0), 2)


def _get_forecast_openweathermap(city_slug, forecast_day):
    """
    Fallback quando a Open-Meteo esgota as tentativas (rate limit de IP
    compartilhado no plano Free do Render — ver _request_forecast_with_retry).

    Diferente da Open-Meteo, o limite do OpenWeatherMap e' por CHAVE, nao
    por IP: o problema de IP compartilhado simplesmente nao se aplica.
    Free tier: 60 chamadas/min, 1M/mes, sem cartao de credito.

    Usa o endpoint forecast5 (blocos de 3h) e agrega o MAXIMO dos blocos
    que caem no dia-alvo — equivalente ao daily.temperature_2m_max da
    Open-Meteo. So ativa se OPENWEATHERMAP_KEY estiver configurada.
    """
    if not OPENWEATHERMAP_KEY:
        return None, None
    if city_slug not in CITY_COORDS:
        return None, None

    lat, lon = CITY_COORDS[city_slug]
    target_date = _target_date_for_forecast_day(city_slug, forecast_day)
    target_str = target_date.isoformat()

    try:
        r = requests.get(
            "https://api.openweathermap.org/data/2.5/forecast",
            params={"lat": lat, "lon": lon, "appid": OPENWEATHERMAP_KEY, "units": "metric"},
            timeout=20,
        )
        if r.status_code != 200:
            logger.warning(f"[forecast] {city_slug}: fallback OpenWeatherMap erro status={r.status_code}")
            return None, None

        data = r.json()
        zone = ZoneInfo(CITY_TZ[city_slug])
        temps = []
        for item in data.get("list", []):
            value = item.get("main", {}).get("temp_max")
            if value is None:
                continue
            ts = datetime.fromisoformat(item["dt_txt"]).replace(tzinfo=timezone.utc)
            if ts.astimezone(zone).date() == target_date and math.isfinite(float(value)):
                temps.append(float(value))
        if not temps:
            logger.warning(
                f"[forecast] {city_slug}: fallback OpenWeatherMap sem blocos para {target_str} "
                f"(fora da janela de 5 dias do endpoint gratuito?)"
            )
            return None, None

        forecast_c = max(temps)
        sigma = _base_sigma_for_day(forecast_day)

        logger.info(
            f"[forecast] {city_slug} d{forecast_day}: fallback OpenWeatherMap "
            f"= {forecast_c:.1f}°C (de {len(temps)} blocos de 3h)"
        )
        return forecast_c, sigma

    except Exception as e:
        logger.warning(f"[forecast] {city_slug}: fallback OpenWeatherMap erro: {e}")
        return None, None


def _get_forecast_met_no(city_slug, forecast_day):
    """
    Fallback sem chave via MET Norway Locationforecast.

    A API entrega previsao global por coordenada para ate 9 dias. Ela exige
    User-Agent identificavel; sem isso pode responder 403. O payload compact
    traz temperaturas instantaneas, entao usamos o maximo dos pontos que caem
    no dia local do mercado como aproximacao de maxima diaria.
    """
    if city_slug not in CITY_COORDS:
        return None, None

    lat, lon = CITY_COORDS[city_slug]
    target_date = _target_date_for_forecast_day(city_slug, forecast_day)
    tz_name = CITY_TZ.get(city_slug)

    try:
        r = requests.get(
            "https://api.met.no/weatherapi/locationforecast/2.0/compact",
            params={"lat": round(float(lat), 4), "lon": round(float(lon), 4)},
            headers={"User-Agent": MET_NO_USER_AGENT},
            timeout=20,
        )
        if r.status_code != 200:
            logger.warning(f"[forecast] {city_slug}: fallback MET Norway erro status={r.status_code}")
            return None, None

        data = r.json()
        temps = []
        for item in data.get("properties", {}).get("timeseries", []):
            try:
                ts = datetime.fromisoformat(str(item.get("time", "")).replace("Z", "+00:00"))
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=timezone.utc)
                if tz_name and ZoneInfo is not None:
                    local_date = ts.astimezone(ZoneInfo(tz_name)).date()
                else:
                    local_date = ts.astimezone(timezone.utc).date()
                if local_date != target_date:
                    continue
                details = item.get("data", {}).get("instant", {}).get("details", {})
                temp = details.get("air_temperature")
                if temp is not None and not isinstance(temp, bool) and math.isfinite(float(temp)):
                    temps.append(float(temp))
            except Exception:
                continue

        if not temps:
            logger.warning(f"[forecast] {city_slug}: fallback MET Norway sem pontos para {target_date}")
            return None, None

        forecast_c = max(temps)
        sigma = _base_sigma_for_day(forecast_day)
        logger.info(
            f"[forecast] {city_slug} d{forecast_day}: fallback MET Norway "
            f"= {forecast_c:.1f}°C (de {len(temps)} pontos)"
        )
        return forecast_c, sigma

    except Exception as e:
        logger.warning(f"[forecast] {city_slug}: fallback MET Norway erro: {e}")
        return None, None


def daily_max_c(data, target_day):
    """Exige um valor finito e um único registro para o dia civil pedido."""
    daily = data.get("daily") or {}
    unit = (data.get("daily_units") or {}).get("temperature_2m_max")
    days, temps = daily.get("time"), daily.get("temperature_2m_max")
    if (unit not in (None, "°C", "C") or not isinstance(days, list)
            or not isinstance(temps, list) or len(days) != len(temps)
            or days.count(target_day) != 1):
        raise ValueError("Dia ou unidade de temperatura ambíguos")
    value = temps[days.index(target_day)]
    if value is None or isinstance(value, bool) or not math.isfinite(float(value)):
        raise ValueError("Máxima diária inválida")
    return float(value)


def get_forecast(city_slug, forecast_day=1):
    """
    Retorna (forecast_c, raw_sigma) sem correção de bias.
    Use get_corrected_forecast() em bot.py.

    forecast_day: 1 = HOJE (dia local da cidade), 2 = amanhã, ...

    NOTA: sigma retornado e apenas o valor base por horizonte.
    Ajustes por cidade sao responsabilidade do SigmaCalibrator
    (aplicado em model.calculate_probability). Manter ajustes hardcoded
    aqui E no calibrador causava double-stack do mesmo erro sistematico.
    """
    target_day = _target_date_for_forecast_day(city_slug, forecast_day).isoformat()
    cache_key = (city_slug, target_day, forecast_day)
    now       = time.time()

    if cache_key in _FORECAST_CACHE:
        age = now - _CACHE_TIME[cache_key]
        if age < CACHE_TTL_SECONDS:
            return _FORECAST_CACHE[cache_key]
        else:
            del _FORECAST_CACHE[cache_key]
            del _CACHE_TIME[cache_key]

    if city_slug not in CITY_COORDS:
        logger.warning(f"[forecast] cidade desconhecida: {city_slug}")
        return None, None

    lat, lon = CITY_COORDS[city_slug]

    url = "https://api.open-meteo.com/v1/forecast"
    params = {
        "latitude":      lat,
        "longitude":     lon,
        "daily":         "temperature_2m_max",
        "timezone":      CITY_TZ[city_slug],
        "forecast_days": 7,
    }

    try:
        r = _request_forecast_with_retry(url, params, city_slug)
        if r is None:
            fallback = _get_forecast_openweathermap(city_slug, forecast_day)
            if fallback[0] is None:
                fallback = _get_forecast_met_no(city_slug, forecast_day)
            if fallback[0] is not None:
                _FORECAST_CACHE[cache_key] = fallback
                _CACHE_TIME[cache_key] = now
            return fallback

        data = r.json()

        forecast_c = daily_max_c(data, target_day)

        # Sigma base por horizonte apenas.
        # Ajustes por cidade sao feitos pelo SigmaCalibrator em model.py.
        # REMOVIDO: blocos hardcoded (+0.40 Houston/Miami, +0.30 Denver/London,
        # +0.50 Chicago) que causavam double-stack com o calibrador online.
        sigma = _base_sigma_for_day(forecast_day)

        logger.debug(
            f"[forecast] {city_slug} "
            f"forecast={forecast_c:.1f}C sigma_base={sigma:.2f}"
        )

        result = (forecast_c, sigma)
        _FORECAST_CACHE[cache_key] = result
        _CACHE_TIME[cache_key]     = now

        return result

    except Exception as e:
        logger.warning(f"[forecast] erro: {e}")
        return None, None
