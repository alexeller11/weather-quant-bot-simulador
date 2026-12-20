#!/usr/bin/env python3
"""Model."""


import logging
import math
from datetime import datetime, timezone

from sigma_calibrator import SigmaCalibrator
from ml_adjuster import MLProbabilityAdjuster

logger = logging.getLogger(__name__)

_calibrator  = SigmaCalibrator()
_ml_adjuster = MLProbabilityAdjuster()


def normal_cdf(x: float) -> float:
    """CDF da Normal padrao sem depender de scipy em runtime."""
    return 0.5 * (1.0 + math.erf(float(x) / math.sqrt(2.0)))


def get_base_sigma(day_offset: int) -> float:
    """Get base sigma."""


    base = {1: 4.0, 2: 4.5, 3: 5.0, 4: 5.5, 5: 6.0}
    return base.get(int(day_offset), 6.0)


def to_celsius(value: float, unit: str) -> float:
    """Converte um VALOR ABSOLUTO de temperatura para °C."""
    if str(unit).upper() == "F":
        return (value - 32) * 5 / 9
    return value


def delta_to_celsius(delta: float, unit: str) -> float:
    """
    Converte uma DIFERENÇA/LARGURA de temperatura para °C.
    Diferente de to_celsius: largura de 0.5°F = 0.5 x 5/9 = 0.2778°C
    (sem o offset de -32, que só se aplica a valores absolutos).
    """
    if str(unit).upper() == "F":
        return delta * 5 / 9
    return delta


def rounded_bounds_c(condition, target_c, unit, target_lo=None, target_hi=None):
    """Limites do contrato após arredondamento em graus inteiros, [lo, hi)."""
    condition = condition.upper()
    half = delta_to_celsius(0.5, unit)
    if condition == "ABOVE":
        return target_c - half, math.inf
    if condition == "BELOW":
        return -math.inf, target_c + half
    if condition == "EXACT":
        return target_c - half, target_c + half
    if condition != "RANGE2":
        raise ValueError("Tipo de contrato desconhecido")
    if target_lo is None or target_hi is None:
        return target_c - 2 * half, target_c + 2 * half
    low, high = sorted((float(target_lo), float(target_hi)))
    return to_celsius(low - .5, unit), to_celsius(high + .5, unit)


def physical_probability(condition, target, unit, forecast_c, sigma, lo=None, hi=None):
    a, b = rounded_bounds_c(condition, to_celsius(target, unit), unit, lo, hi)
    return normal_cdf((b - forecast_c) / sigma) - normal_cdf((a - forecast_c) / sigma)


def calculate_probability(
    city: str,
    target_temp: float,
    forecast_temp: float,
    day_offset: int,
    condition: str = "ABOVE",
    unit: str = "C",
    sigma: float = None,
    target_lo: float = None,
    target_hi: float = None,
    sigma_calibrated: bool = False,
) -> float:
    """
    Retorna probabilidade do mercado resolver YES.

    Parâmetros extras para range2:
        target_lo — limite inferior do bucket (na unidade original)
        target_hi — limite superior do bucket (na unidade original)
    """
    condition = condition.upper()

    # Determina sigma base (passado ou calculado internamente)
    if sigma is None or sigma <= 0:
        sigma = get_base_sigma(day_offset)

    # O ciclo principal compartilha o mesmo sigma entre previsão e risco.
    if not sigma_calibrated:
        sigma = _calibrator.get_adjusted_sigma(city, sigma, condition=condition)
    if sigma <= 0:
        sigma = get_base_sigma(day_offset)

    if condition not in ("ABOVE", "BELOW", "EXACT", "RANGE2"):
        return 0.0
    model_prob = physical_probability(condition, target_temp, unit, forecast_temp,
                                      sigma, target_lo, target_hi)
    model_prob = max(0.0, min(1.0, model_prob))

    hour_now = datetime.now(timezone.utc).hour
    adjusted_prob = _ml_adjuster.adjust_probability(
        model_prob=model_prob,
        day_offset=day_offset,
        city=city,
        calibrator=_calibrator,
        hour_utc=hour_now,
    )
    adjusted_prob = max(0.0, min(1.0, adjusted_prob))

    logger.debug(
        f"{city} D+{day_offset} {condition} {target_temp}°{unit}: "
        f"forecast={forecast_temp:.1f}°C sigma={sigma:.2f} "
        f"prob_raw={model_prob:.4f} prob_adj={adjusted_prob:.4f}"
    )

    return adjusted_prob


def get_calibrator():
    return _calibrator


def get_ml_adjuster():
    return _ml_adjuster
