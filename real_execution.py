"""Diagnóstico de elegibilidade do servidor. Nenhum acesso à carteira."""
import requests


def check_geoblock():
    """Consulta pública. Não registra o IP, não autoriza e não envia ordens."""
    try:
        response = requests.get("https://polymarket.com/api/geoblock", timeout=5)
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict):
            return "indeterminado"
        country = data.get("country")
        if data.get("blocked") is True or country in ("BR", "US"):
            return "restrito"
        if (data.get("blocked") is False and isinstance(country, str)
                and len(country) == 2 and country.isascii() and country.isalpha()):
            return "sem bloqueio de IP detectado"
    except (requests.RequestException, ValueError):
        pass
    return "indeterminado"


def execute_real_trade(market, side, stake):
    """Defesa adicional para chamadas antigas, inclusive fora do Render."""
    raise NotImplementedError("Este serviço só observa ou simula. Ordens reais desativadas.")
