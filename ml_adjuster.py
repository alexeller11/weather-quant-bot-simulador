#!/usr/bin/env python3
"""Ml adjuster."""


import os
import json
import pickle
import logging
import time
from datetime import datetime, timezone
from typing import Optional, Dict

import numpy as np

from config import (
    ML_BLEND_WEIGHT,
    ML_MAX_DEVIATION,
    ML_MAX_RATIO,
    ML_MIN_TRADES,
)

try:
    from sklearn.linear_model import SGDClassifier
except Exception:
    SGDClassifier = None

logger = logging.getLogger(__name__)

MODEL_FILE   = "ml_adjuster.pkl"
# v4: alvo de treino mudou de trade_success para market_resolved_yes.
# Chave nova para nao reutilizar pesos treinados com o rotulo errado.
_DB_KEY_PFX  = "ml_model_v4_"
_DB_KEY_PERF = "ml_performance"
_MODEL_CACHE_TTL = 3600  # segundos; recarrega do DB apos 1h


class _FallbackSGDClassifier:
    """Modelo neutro quando scikit-learn nao esta disponivel."""
    def partial_fit(self, *args, **kwargs):
        return self

    def predict_proba(self, X):
        return np.array([[0.5, 0.5] for _ in range(len(X))])


# ── PostgreSQL helpers ─────────────────────────────────────────────

def _db_connect():
    url = os.environ.get("DATABASE_URL", "")
    if not url:
        return None
    try:
        import psycopg2
        conn = psycopg2.connect(url, sslmode="require")
        _ensure_kv(conn)
        return conn
    except Exception as e:
        logger.debug(f"[ml] db connect: {e}")
        return None


def _ensure_kv(conn):
    with conn.cursor() as cur:
        cur.execute("""
            CREATE TABLE IF NOT EXISTS kv_store (
                key      TEXT PRIMARY KEY,
                value    JSONB NOT NULL,
                saved_at TIMESTAMP DEFAULT NOW()
            )
        """)
    conn.commit()


def _kv_get(conn, key) -> Optional[dict]:
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT value FROM kv_store WHERE key = %s", (key,))
            row = cur.fetchone()
        return row[0] if row else None
    except Exception as e:
        logger.debug(f"[ml] kv_get {key}: {e}")
        return None


def _kv_set(conn, key, value: dict):
    try:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO kv_store (key, value)
                VALUES (%s, %s)
                ON CONFLICT (key) DO UPDATE
                    SET value = EXCLUDED.value, saved_at = NOW()
            """, (key, json.dumps(value)))
        conn.commit()
    except Exception as e:
        logger.debug(f"[ml] kv_set {key}: {e}")


# ── modelo por cidade ─────────────────────────────────────────────────

def _new_model() -> SGDClassifier:
    if SGDClassifier is None:
        return _FallbackSGDClassifier()
    m = SGDClassifier(loss="log_loss", random_state=42, max_iter=1, tol=1e-3)
    X = np.array([
        [0.7, 1 / 3.0,  6 / 24.0, 2.0 / 5.0, 1.0 / 5.0,  0.0,        0.0],
        [0.3, 3 / 3.0,  9 / 24.0, 3.5 / 5.0, 1.5 / 5.0, -0.5 / 5.0,  0.0],
    ])
    y = np.array([1, 0])
    m.partial_fit(X, y, classes=np.array([0, 1]))
    return m


def _load_model(city_key: str):
    import base64
    conn = _db_connect()
    if conn:
        try:
            data = _kv_get(conn, _DB_KEY_PFX + city_key)
            conn.close()
            if data and data.get("pkl_b64"):
                model = pickle.loads(base64.b64decode(data["pkl_b64"]))
                n_trades = int(data.get("n_trades", 0))
                return model, n_trades
        except Exception as e:
            logger.debug(f"[ml] load_model {city_key}: {e}")
            try:
                conn.close()
            except Exception:
                pass
    return _new_model(), 0


def _save_model(city_key: str, model: SGDClassifier, n_trades: int):
    import base64
    pkl_b64 = base64.b64encode(pickle.dumps(model)).decode()
    conn = _db_connect()
    if conn:
        try:
            _kv_set(conn, _DB_KEY_PFX + city_key, {
                "pkl_b64":  pkl_b64,
                "n_trades": int(n_trades),
            })
            conn.close()
        except Exception as e:
            logger.debug(f"[ml] save_model {city_key}: {e}")
            try:
                conn.close()
            except Exception:
                pass


# ── features ───────────────────────────────────────────────────────

def compute_features(
    model_prob: float,
    day_offset: int,
    city_errors: list,
    hour_utc: int = 12,
    temp_trend: float = 0.0,
) -> np.ndarray:
    """
    Features v4 (7 dimensões, NORMALIZADAS).

    Agora o mês (estacionalidade) ocupa o slot 6.
    """
    if not city_errors:
        mean_err, std_err = 2.0, 1.0
    else:
        mean_err = float(np.mean(city_errors))
        std_err  = float(np.std(city_errors)) if len(city_errors) > 1 else 1.0

    recent_trend = 0.0
    if len(city_errors) >= 2:
        recent_trend = float(city_errors[-1]) - float(city_errors[-2])

    month_norm = datetime.now(timezone.utc).month / 12.0

    return np.array([
        float(model_prob),
        float(day_offset) / 3.0,
        float(hour_utc) / 24.0,
        mean_err / 5.0,
        std_err / 5.0,
        recent_trend / 5.0,
        month_norm,
    ]).reshape(1, -1)


def _errors_for_city(calibrator, city_key: str) -> list:
    try:
        if hasattr(calibrator, "get_recent_errors"):
            return list(calibrator.get_recent_errors(city_key))
    except Exception as e:
        logger.debug(f"[ml] get_recent_errors {city_key}: {e}")

    out = []
    try:
        conds = calibrator.calibration_data.get(city_key, {})
        if isinstance(conds, dict):
            merged = []
            for data in conds.values():
                if isinstance(data, dict):
                    for e in data.get("errors", []):
                        if isinstance(e, dict) and "error" in e:
                            merged.append((e.get("timestamp", ""), float(e["error"])))
            merged.sort(key=lambda t: t[0])
            out = [v for _, v in merged]
    except Exception as e:
        logger.debug(f"[ml] errors fallback {city_key}: {e}")
    return out


# ── API pública ───────────────────────────────────────────────────────

class MLProbabilityAdjuster:
    def __init__(self):
        self._models: Dict[str, SGDClassifier] = {}
        self._n_trades: Dict[str, int] = {}
        self._loaded_at: Dict[str, float] = {}  # timestamp do ultimo load por cidade
        logger.info("Modelo ML carregado.")

    def _get_model(self, city_key: str) -> SGDClassifier:
        """
        Retorna o modelo da cidade, recarregando do DB se o cache expirou.
        TTL de _MODEL_CACHE_TTL segundos garante que bot.py veja atualizacoes
        feitas por settlement.py (processos separados no Railway).
        """
        now = time.time()
        age = now - self._loaded_at.get(city_key, 0)
        if city_key not in self._models or age >= _MODEL_CACHE_TTL:
            model, n_trades = _load_model(city_key)
            self._models[city_key] = model
            self._n_trades[city_key] = n_trades
            self._loaded_at[city_key] = now
            logger.debug(f"[ml] {city_key}: modelo carregado/recarregado (age={age:.0f}s)")
        return self._models[city_key]

    @staticmethod
    def _clamp_to_physical(adjusted: float, model_prob: float) -> float:
        """Clamp to physical."""


        lo = max(0.0, model_prob - ML_MAX_DEVIATION)
        hi = min(1.0, model_prob + ML_MAX_DEVIATION)
        if ML_MAX_RATIO > 1.0:
            lo = max(lo, model_prob / ML_MAX_RATIO)
            hi = min(hi, model_prob * ML_MAX_RATIO)
        if lo > hi:
            return model_prob
        return max(lo, min(hi, adjusted))

    def adjust_probability(
        self,
        model_prob: float,
        day_offset: int,
        city: str,
        calibrator,
        hour_utc: int = 12,
        temp_trend: float = 0.0,
    ) -> float:
        if ML_BLEND_WEIGHT <= 0:
            return model_prob

        city_key = city.strip().lower()

        model = self._get_model(city_key)
        errors = _errors_for_city(calibrator, city_key)
        n = self._n_trades.get(city_key, 0)

        if n < ML_MIN_TRADES:
            return model_prob

        X = compute_features(model_prob, day_offset, errors, hour_utc, temp_trend=temp_trend)
        try:
            proba = model.predict_proba(X)[0][1]
            # Peso cresce com a amostra mas nunca passa de ML_BLEND_WEIGHT.
            peso_ml = min(ML_BLEND_WEIGHT, n * 0.02)
            adjusted = (1 - peso_ml) * model_prob + peso_ml * proba
            adjusted = self._clamp_to_physical(adjusted, model_prob)
            return float(max(0.0, min(1.0, adjusted)))
        except Exception as e:
            logger.debug(f"[ml] predict {city_key}: {e}")
            return model_prob

    def update(
        self,
        model_prob: float,
        day_offset: int,
        city: str,
        calibrator,
        market_resolved_yes: bool,
        hour_utc: int = 12,
        temp_trend: float = 0.0,
    ):
        """Update."""


        city_key = city.strip().lower()
        errors = _errors_for_city(calibrator, city_key)
        model = self._get_model(city_key)
        X = compute_features(model_prob, day_offset, errors, hour_utc, temp_trend=temp_trend)
        y = np.array([1 if market_resolved_yes else 0])
        try:
            model.partial_fit(X, y)
            self._models[city_key] = model
            self._n_trades[city_key] = self._n_trades.get(city_key, 0) + 1
            self._loaded_at[city_key] = time.time()  # atualiza timestamp apos treino
            _save_model(city_key, model, self._n_trades[city_key])
            logger.info(f"[ml] {city_key} atualizado (n={self._n_trades[city_key]})")
        except Exception as e:
            logger.warning(f"[ml] update {city_key}: {e}")

    def registrar_performance_semanal(self, brier: float):
        conn = _db_connect()
        if not conn:
            return
        try:
            data = _kv_get(conn, _DB_KEY_PERF) or {"historico": []}
            data["historico"].append({
                "semana": datetime.now(timezone.utc).strftime("%Y-W%W"),
                "brier":  round(brier, 4),
                "ts":     datetime.now(timezone.utc).isoformat(),
            })
            data["historico"] = data["historico"][-52:]
            _kv_set(conn, _DB_KEY_PERF, data)
            conn.close()
        except Exception as e:
            logger.debug(f"[ml] perf: {e}")
            try:
                conn.close()
            except Exception:
                pass

    def tendencia_brier(self) -> str:
        conn = _db_connect()
        if not conn:
            return "N/A"
        try:
            data = _kv_get(conn, _DB_KEY_PERF) or {}
            conn.close()
            hist = data.get("historico", [])
            if len(hist) < 2:
                return f"Semana 1 de {len(hist)+1}"
            ultimo = hist[-1]["brier"]
            anterior = hist[-2]["brier"]
            diff = ultimo - anterior
            sinal = "↓ melhorou" if diff < -0.01 else ("↑ piorou" if diff > 0.01 else "→ estável")
            return f"{ultimo:.4f} ({sinal} vs {anterior:.4f})"
        except Exception:
            return "N/A"

    def compute_features(self, model_prob, day_offset, city_errors):
        """Compatibilidade com codigo antigo."""
        return compute_features(model_prob, day_offset, city_errors)
