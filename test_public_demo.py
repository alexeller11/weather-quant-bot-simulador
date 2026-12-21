"""A prévia compartilhável independe da carteira e das integrações do visitante."""
import unittest
from unittest.mock import patch

import demo


class TestPublicDemo(unittest.TestCase):
    def test_example_never_uses_external_or_local_trades(self):
        with (patch("bankroll.load_bankroll", side_effect=AssertionError) as wallet,
              patch("dashboard.load_data", side_effect=AssertionError) as database,
              patch("requests.sessions.Session.request", side_effect=AssertionError) as network,
              patch("notificador.enviar_mensagem", side_effect=AssertionError) as telegram):
            data = demo.example()
            html = demo.preview_html()
        for blocked in (wallet, database, network, telegram):
            blocked.assert_not_called()
        self.assertEqual((data["open_count"], data["total_closed"]), (2, 24))
        self.assertEqual(data["strategy"]["milestone"]["count"], 24)
        self.assertEqual(data["test_capital"]["base"], 100)
        self.assertEqual(len(data["all_trades"]), 26)
        self.assertTrue(all(t["market_id"].startswith("demo-") for t in data["all_trades"]))
        self.assertIn("DEMONSTRAÇÃO · DADOS FICTÍCIOS", html)
        for text in ("EXEMPLO 1/3", "EXEMPLO 2/3", "EXEMPLO 3/3", "24 de 110"):
            self.assertIn(text, html)
        for text in ("fetch(", "/api/stats", "api.telegram.org", "CHAT_ID", "TELEGRAM_TOKEN"):
            self.assertNotIn(text, html)
