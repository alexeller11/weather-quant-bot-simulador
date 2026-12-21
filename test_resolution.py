import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import requests

from market_resolution import fetch_market_resolution, parse_resolution, settle_binary


class TestResolution(unittest.TestCase):
    market = dict(id="12", closed=True, umaResolutionStatus="resolved",
                  outcomes='["Yes","No"]', outcomePrices='["1","0"]')

    def test_outcome_order(self):
        self.assertEqual(parse_resolution(self.market, "12"), "YES")
        market = dict(self.market, outcomes=["No", "Yes"], outcomePrices=[1, 0])
        self.assertEqual(parse_resolution(market, 12), "NO")

    def test_protocol_v2_requires_explicit_finality(self):
        m = dict(self.market, version="v2", umaResolutionStatus=None, automaticallyResolved=True)
        self.assertEqual(parse_resolution(m, "12"), "YES")
        self.assertEqual(parse_resolution(dict(m, outcomePrices=[0, 1]), "12"), "NO")
        for change in (dict(automaticallyResolved=False), dict(closed=False),
                       dict(umaResolutionStatus="disputed"), dict(version="v1"),
                       dict(version="future"), dict(outcomePrices=[0.01,0.99])):
            with self.subTest(change=change):
                self.assertIsNone(parse_resolution(dict(m, **change), "12"))

    def test_protocol_v2_book_uses_position_ids(self):
        from gamma_parser import _parse_clob_tokens
        m = dict(version="v2", clobTokenIds=["1","2"], positionIds=["3","4"])
        self.assertEqual(_parse_clob_tokens(m), ("3", "4"))
        self.assertEqual(_parse_clob_tokens(dict(m, positionIds=None)), ("", ""))

    def test_no_inference_from_prices(self):
        for change in (dict(id="13"), dict(closed=False), dict(umaResolutionStatus="disputed"),
                       dict(umaResolutionStatus=None), dict(outcomePrices=[0.99, 0.01]),
                       dict(outcomes=["Yes", "Yes"]), dict(outcomePrices=[1, 1]),
                       dict(outcomePrices="bad"), dict(outcomePrices=[0.5, 0.5])):
            with self.subTest(change=change):
                self.assertIsNone(parse_resolution(dict(self.market, **change), "12"))

    @patch("market_resolution.requests.get", side_effect=requests.Timeout())
    def test_network_failure(self, get):
        self.assertIsNone(fetch_market_resolution("12"))
        self.assertIsNone(fetch_market_resolution(""))
        get.assert_called_once()

    def test_no_without_shares(self):
        from config import FEE_RATE
        trade = dict(side="NO", market_price=0.75, stake=2)
        self.assertEqual(settle_binary(trade, False)["pnl"], round(8 - 2 - 8 * FEE_RATE, 4))
        self.assertEqual(settle_binary(trade, True)["pnl"], -2)

    def test_validation_excludes_legacy_and_inconsistent(self):
        from validacao import fechado_verificado
        trade = dict(entry_time="2026-12-01T00:00:00Z", side="NO", result="WIN",
                     market_yes=False, resolution_source="polymarket_gamma", gamma_market_id="12")
        self.assertFalse(fechado_verificado(trade))
        trade["resolution_verified"] = True
        self.assertTrue(fechado_verificado(trade))
        self.assertFalse(fechado_verificado(dict(trade, market_yes=True)))

    def test_cycle_by_market_and_no_double_credit(self):
        import settlement
        from config import FEE_RATE
        base = dict(city="Miami", market_date="2020-01-01", side="NO",
                    result="OPEN", stake=2, shares=4, forecast_c=25)
        data = dict(balance=94, history=[dict(base, gamma_market_id=k) for k in ("12","13","14")])
        answers = {"12":"NO", "13":"YES", "14":None}
        with (patch("settlement.load_bankroll", return_value=data),
              patch("settlement.atomic_update", side_effect=lambda fn: fn(data)) as update,
              patch("settlement.fetch_market_resolution", side_effect=answers.get),
              patch("settlement.get_actual_temperature", return_value=None),
              patch("notificador.TELEGRAM_TOKEN", "teste"), patch("notificador.CHAT_ID", "1"),
              patch("settlement.flush_trade_alerts") as flush):
            settlement.settle_all()
            settlement.settle_all()
            update.assert_called_once()
            flush.assert_called_once()
        first, second = data["telegram_trade_alerts"]
        self.assertEqual([first["key"], second["key"]], ["12:close", "13:close"])
        self.assertIn("Lucro líquido", first["text"])
        self.assertIn("Prejuízo líquido", second["text"])
        self.assertNotIn("Resumo do ciclo", first["text"])
        self.assertIn("Resumo do ciclo · 2 fechamentos", second["text"])
        self.assertIn("Acertos 1 · Erros 1", second["text"])
        self.assertEqual([t["result"] for t in data["history"]], ["WIN","LOSS","OPEN"])
        self.assertEqual(data["balance"], round(94 + 4 * (1 - FEE_RATE), 4))
        self.assertTrue(data["history"][0]["resolution_verified"])

    def test_legacy_id_requires_matching_contract(self):
        from reliquidar import market_id_for_audit, legacy_matches
        t = dict(market_id="9100011_NO", city="Toronto", side="NO", market_date="2026-06-02",
                 type="EXACT", target=25, unit="C")
        m = dict(slug="highest-temperature-in-toronto-on-june-2-2026-25c",
                 question="Will the highest temperature in Toronto be 25°C on June 2?")
        self.assertEqual(market_id_for_audit(t), "9100011")
        self.assertIsNone(market_id_for_audit(dict(t, side="YES")))
        self.assertTrue(legacy_matches(t, m))
        self.assertFalse(legacy_matches(dict(t, city="Madrid"), m))
        self.assertFalse(legacy_matches(dict(t, target=24), m))

    @patch("market_resolution.requests.get")
    def test_batch_matches_by_id(self, get):
        from market_resolution import fetch_history_markets
        get.return_value.json.side_effect = [[self.market, {"id":"99"}], {"id":"13"}]
        self.assertEqual(fetch_history_markets(["12","13","13"]), {"12":self.market,"13":{"id":"13"}})

    def test_high_win_rate_cannot_approve_negative_pnl(self):
        from dashboard import _readiness_report
        from validacao import _veredito
        sample = [dict(type="RANGE2", result="WIN", model_prob=0.8, pnl=0.01)] * 100
        sample += [dict(type="RANGE2", result="LOSS", model_prob=0.8, pnl=-1)] * 10
        report = _readiness_report(sample, [], 0, {}, sample)
        self.assertFalse(report["model_ok"])
        self.assertIn("REPROVADO", report["level"])
        verdict, reason = _veredito(110, 100, 0.1, 10, 110, pnl=-9)
        self.assertIn("REPROVADO", verdict)
        self.assertIn("PnL", reason)

    def test_no_partial_rewrite(self):
        import reliquidar
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "bankroll.json"
            raw = json.dumps(dict(history=[dict(result="WIN", gamma_market_id="12")]))
            path.write_text(raw, encoding="utf8")
            with (patch("sys.argv", ["reliquidar", "--apply", "--file", str(path)]),
                  patch("reliquidar.fetch_history_markets", return_value={})):
                self.assertEqual(reliquidar.main(), 1)
            self.assertEqual(path.read_text(encoding="utf8"), raw)


class TestPaperCycle(unittest.TestCase):
    def test_order_book_to_settlement(self):
        """A posição só debita o fill e só paga uma vez, com o resultado da Gamma."""
        import bot
        import settlement
        from bankroll import check_balance_invariant
        from validacao import fechado_verificado

        data = dict(start_balance=200, balance=200, history=[])
        market = dict(gamma_market_id="5123106", station_icao="SBGR", taker_rate=0.01,
                      yes_token_id="yes", no_token_id="no")
        book = {"timestamp": time.time(), "asset_id": "no", "min_order_size": "1", "asks": [{"price": "0.40", "size": "2"},
                         {"price": "0.41", "size": "10"}]}
        response = dict(id="5123106", outcomes=["Yes", "No"], outcomePrices=["0", "1"],
                        closed=True, umaResolutionStatus="resolved")

        with (patch("bot.TRADING_ENABLED", True), patch("bot.PAPER_EXECUTION_REQUIRED", True),
              patch("paper_execution.fetch_order_book", return_value=book) as order_book,
              patch("bankroll.atomic_update", side_effect=lambda fn: fn(data)),
              patch("bot.load_bankroll", return_value=data),
              patch("notificador.TELEGRAM_TOKEN", "teste"), patch("notificador.CHAT_ID", "1"),
              patch("bot.flush_trade_alerts") as flush, patch("bot.record_decision"),
              patch("real_execution.execute_real_trade") as real):
            bot._execute_trade("São Paulo", market, "2026-10-01", "EXACT", 28, "C",
                               0.60, 0.15, 0.45, 2.0, 1, 2, 26, None, None, "test_NO", "NO")
            order_book.assert_called_once_with("no")
            flush.assert_called_once()
            self.assertEqual(data["telegram_trade_alerts"][0]["key"], "5123106:open")
            real.assert_not_called()
        self.assertEqual(data["balance"], 198)
        trade, = data["history"]
        self.assertEqual(trade["stake"], trade["filled_cost"])
        self.assertEqual(trade["book_levels_used"], 2)
        self.assertEqual(trade["station_icao"], "SBGR")
        self.assertEqual(trade["result"], "OPEN")

        live = os.getenv("TEST_GAMMA_LIVE") == "1"
        with (patch("settlement.load_bankroll", return_value=data),
              patch("settlement.atomic_update", side_effect=lambda fn: fn(data)),
              patch("settlement._trade_is_ready", return_value=True),
              patch("settlement.get_actual_temperature", return_value=28),
              patch("settlement._ml_adjuster"), patch("settlement._calibrator"),
              patch("notificador.TELEGRAM_TOKEN", "teste"), patch("notificador.CHAT_ID", "1"),
              patch("settlement.flush_trade_alerts") as flush,
              patch("market_resolution.requests.get", wraps=requests.get if live else None) as get):
            if not live:
                get.return_value.json.return_value = response
            settlement.settle_all()
            settlement.settle_all()
            get.assert_called_once_with("https://gamma-api.polymarket.com/markets/5123106", timeout=10)
            flush.assert_called_once()
            opened, closed_notice = data["telegram_trade_alerts"]
            self.assertEqual(closed_notice["key"], "5123106:close")
            self.assertIn("Lucro líquido", closed_notice["text"])
            self.assertIn("para NO 51,2%", closed_notice["text"])
            self.assertIn("para NO 51,2%", opened["text"])
            self.assertAlmostEqual(1 - trade["model_prob"], .5125)
            self.assertAlmostEqual(trade["raw_model_prob"], .15)
            self.assertAlmostEqual(trade["model_prob"], .4875)
            self.assertNotIn("Prejuízo", closed_notice["text"])
        closed, = data["history"]
        self.assertTrue(fechado_verificado(closed))
        self.assertEqual(closed["result"], "WIN")
        self.assertGreater(closed["fee"], 0)
        self.assertEqual(data["balance"], round(198 + trade["shares"], 4))
        self.assertEqual(check_balance_invariant(data), 0)


class TestRenderPaperMode(unittest.TestCase):
    def test_render_forces_paper_even_with_legacy_settings(self):
        from config import _paper_required
        for marker, value in [("RENDER","true"),("RENDER_SERVICE_ID","srv-test"),
                              ("RENDER_GIT_COMMIT","1234567890abcdef")]:
            with patch.dict(os.environ, {marker:value, "PAPER_EXECUTION_REQUIRED":"0"}, clear=True):
                self.assertTrue(_paper_required())

    def test_health_reports_mode_and_deploy(self):
        import operational_health as health
        with (patch.dict(os.environ, {"RENDER_GIT_COMMIT":"1234567890abcdef"}),
              patch.object(health,"PAPER_EXECUTION_REQUIRED",True),
              patch.object(health,"TRADING_ENABLED",True)):
            info = health.build_operational_health({}, decision_events=[])
            self.assertEqual(info["deploy_commit"], "1234567890ab")
            self.assertTrue(info["paper_required"])
            self.assertEqual(info["execution_mode"], "paper")
            self.assertFalse(info["bot_active"])


class TestStations(unittest.TestCase):
    def test_active_locations(self):
        from config import CITIES
        for city in CITIES:
            with self.subTest(city=city["slug"]):
                self.assertTrue(city.get("station_icao"))
                self.assertLess(abs(city["lat"] - city["station_lat"]), 1)
                self.assertLess(abs(city["lon"] - city["station_lon"]), 1)

    def test_source_match(self):
        from gamma_parser import station_matches
        event = {"description": "https://www.wunderground.com/history/daily/br/guarulhos/SBGR."}
        self.assertTrue(station_matches("sao-paulo", event, {}))
        self.assertFalse(station_matches("tokyo", event, {}))
        self.assertFalse(station_matches("sao-paulo", {}, {}))
        market = {"resolutionSource":"https://www.weather.gov/wrh/timeseries?site=rjtt"}
        self.assertTrue(station_matches("tokyo", {}, market))
        self.assertFalse(station_matches("sao-paulo", event, market))


# Resoluções públicas para o teste opcional de integração Gamma.
REFERENCE = {"3655226":"NO","3687076":"NO","3689001":"NO","3715068":"NO","3715125":"NO","3754923":"NO","3867537":"NO","4465727":"NO","4944496":"YES","5123106":"NO"}


@unittest.skipUnless(os.getenv("TEST_GAMMA_LIVE") == "1", "integração opcional com Gamma")
class TestLiveGamma(unittest.TestCase):
    def test_public_results(self):
        for gid, expected in REFERENCE.items():
            with self.subTest(gid=gid):
                self.assertEqual(fetch_market_resolution(gid), expected)
