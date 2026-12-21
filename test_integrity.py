"""Regressões da simulação. Sem chaves, rede, notificações ou saldo persistido."""
import json
import os
import time
import unittest
from datetime import date
from unittest.mock import Mock, patch

import requests

import bankroll
import bot
import gamma_parser as gamma
import github_sync as sync
import paper_execution as paper
import real_execution
from market_resolution import settle_binary
from risk import expected_value


class TestPublicMarkets(unittest.TestCase):
    contract = dict(
        id="112", active=True, closed=False, acceptingOrders=True, enableOrderBook=True,
        outcomes=["Yes", "No"], outcomePrices=["0.48", "0.52"], version="v2",
        positionIds=["123", "456"], feesEnabled=True, feeSchedule={"rate": "0.01", "exponent": 1},
        question="Will the highest temperature in São Paulo be 28°C on December 20?",
        resolutionSource="https://www.wunderground.com/history/daily/br/guarulhos/SBGR",
    )

    def test_only_requested_city_and_date(self):
        day = date(2026, 12, 20)
        slug = "highest-temperature-in-sao-paulo-on-december-20-2026"
        self.assertTrue(gamma.matches_event({"slug": slug}, "sao-paulo", day))
        for invalid in (slug[:-5], slug.replace("2026", "2025"), slug.replace("20-", "21-"),
                        slug.replace("sao-paulo", "sao-jose")):
            self.assertFalse(gamma.matches_event({"slug": invalid}, "sao-paulo", day))

    def test_parse_active_contract(self):
        event = dict(id="14", slug="highest-temperature-in-sao-paulo-on-december-20-2026",
                     markets=[dict(self.contract, acceptingOrders=False), self.contract])
        with (patch.object(gamma, "city_today", return_value="2026-12-20"),
              patch.object(gamma, "safe_request", return_value=[event]),
              patch.object(gamma.time, "sleep")):
            contract, = gamma.fetch_markets("sao-paulo")
        self.assertEqual(contract["gamma_market_id"], "112")
        self.assertEqual(contract["market_date"], "2026-12-20")
        self.assertEqual(contract["taker_rate"], 0.01)
        self.assertEqual(contract["no_token_id"], "456")

    def test_invalid_contracts(self):
        for flags in [dict(closed=True), dict(archived=True), dict(acceptingOrders=False),
                      dict(enableOrderBook=False), dict(active=None), dict(closed="false")]:
            self.assertFalse(gamma.open_contract(dict(self.contract, **flags)))
        for ids in ([1, "1"], ["", "2"], [None, "2"], ["bad", 3]):
            self.assertEqual(gamma._parse_clob_tokens(dict(self.contract, positionIds=ids)), ("", ""))
        for yes, no in [(float("nan"), .5), (.5, float("nan")), (0.05, 1.01)]:
            self.assertFalse(gamma.market_is_healthy(yes, no)[0])
        self.assertFalse(gamma.market_is_healthy(.5, .5, {"volume": 0})[0])

    def test_fee_schedule_is_required_unless_disabled(self):
        self.assertEqual(gamma.taker_rate({"feesEnabled": False}), 0)
        for schedule in (None, {}, {"rate": "nan"}, {"rate": ".01", "exponent": 2}):
            self.assertIsNone(gamma.taker_rate({"feesEnabled": True, "feeSchedule": schedule}))


class TestPaperAccounting(unittest.TestCase):
    market = dict(yes_token_id="123", no_token_id="456", taker_rate=.01)
    book = dict(timestamp=time.time(), asset_id="456", min_order_size="5", asks=[dict(price=".50", size="20")])

    def test_quantity_and_fee_included_in_debit(self):
        with patch.object(paper, "fetch_order_book", return_value=self.book):
            result = paper.simulate_paper_buy(self.market, "NO", 3.015)
        self.assertTrue(result.ok)
        self.assertAlmostEqual(result.shares, 6)
        self.assertAlmostEqual(result.entry_fee, .015)
        self.assertAlmostEqual(result.filled_cost, 3.015)
        trade = dict(result.as_trade_fields(), shares=6, side="NO", stake=3.015)
        for outcome, pnl in ((True, -3.015), (False, 2.985)):
            closed = settle_binary(trade, outcome)
            self.assertEqual(closed["pnl"], pnl)
            self.assertEqual(closed["fee"], .015)
        self.assertAlmostEqual(expected_value(.75, .5, .01), 6 * .75 / 3.015 - 1)

    def test_each_level_contributes_its_own_fee(self):
        levels = [dict(price=.44, size=5), dict(price=.40, size=2)]
        debit = 2 * .40 + 5 * .44
        fee = .01 * (2 * .40 * .60 + 5 * .44 * .56)
        with patch.object(paper, "PAPER_MAX_SLIPPAGE", .05):
            result = paper.simulate_buy_from_levels(levels, debit + fee, taker_rate=.01)
        self.assertTrue(result.ok)
        self.assertAlmostEqual(result.entry_fee, fee)
        self.assertAlmostEqual(result.shares, 7)
        self.assertEqual(result.best_ask, .40)

    def test_never_walk_past_limit_even_when_average_looks_good(self):
        levels = [dict(price=.40, size=9), dict(price=.60, size=10)]
        with patch.object(paper, "PAPER_MAX_SLIPPAGE", .05):
            result = paper.simulate_buy_from_levels(levels, 4)
        self.assertEqual(result.levels_used, 1)
        self.assertAlmostEqual(result.filled_cost, 3.6)

    def test_invalid_book_or_minimum(self):
        for book in (None, {}, dict(self.book, asset_id="123"), dict(self.book, min_order_size=99),
                     dict(self.book, asks=[dict(price=".3", size="NaN")]),
                     dict(self.book, asks=[dict(price="nan", size=20)])):
            with patch.object(paper, "fetch_order_book", return_value=book):
                self.assertFalse(paper.simulate_paper_buy(self.market, "NO", 3).ok)

    def test_timestamp_in_seconds_and_milliseconds(self):
        now = 1800000000
        with patch.object(paper.time, "time", return_value=now):
            for ts, ok in ((now, True), (str(now * 1000), True), (0, False),
                           ("nan", False), (now + 100, False), (now - 3600, False)):
                with patch.object(paper, "fetch_order_book", return_value=dict(self.book, timestamp=ts)):
                    result = paper.simulate_paper_buy(self.market, "NO", 3)
                    self.assertEqual(result.ok, ok, ts)
                    if ok:
                        self.assertEqual(result.book_ts, now)

    def test_invalid_order_never_queries_book(self):
        with patch.object(paper, "fetch_order_book") as fetch:
            for side, size in (("BAD", 1), ("YES", float("nan")), ("NO", -1)):
                self.assertFalse(paper.simulate_paper_buy(self.market, side, size).ok)
            fetch.assert_not_called()

    def test_no_order_or_record_when_paper_disabled(self):
        with (patch.object(bot, "PAPER_EXECUTION_REQUIRED", False),
              patch.object(bot, "TRADING_ENABLED", True), patch.object(bot, "record_decision"),
              patch.object(bot, "record_trade") as record, patch.object(bot, "simulate_paper_buy") as sim,
              patch.object(real_execution, "execute_real_trade") as live):
            bot._execute_trade("Tokyo", self.market, "2026-12-20", "EXACT", 20, "C",
                               .4, .7, .3, 2, 1, 2, 20, None, None, "x_YES")
        for action in (live, record, sim):
            action.assert_not_called()

    def test_geoblock_uses_official_endpoint_and_omits_ip(self):
        with patch.object(real_execution.requests, "get") as get:
            for country in ("US", "BR"):
                get.return_value.json.return_value = dict(country=country, blocked=False)
                self.assertEqual(real_execution.check_geoblock(), "restrito")
            get.assert_called_with("https://polymarket.com/api/geoblock", timeout=5)
            get.return_value.json.return_value = {"blocked": None}
            self.assertEqual(real_execution.check_geoblock(), "indeterminado")
            get.side_effect = requests.Timeout()
            self.assertEqual(real_execution.check_geoblock(), "indeterminado")


class TestMessages(unittest.TestCase):
    def test_legacy_win_does_not_generate_fake_profit(self):
        import notificador
        data = dict(balance=180, history=[dict(result="WIN", pnl=80)])
        with (patch.object(bankroll, "load_bankroll", return_value=data),
              patch.object(notificador, "enviar_mensagem") as send):
            notificador.processar_comando("/status")
            self.assertIn("Ainda sem resultados", send.call_args.args[0])
            self.assertNotIn("+80.00", notificador._build_context())

    def test_no_side_quote_is_reported_as_simulation(self):
        from trade_alerts import format_trade
        msg = format_trade(dict(city="Tokyo", market_date="2026-12-20", target=18, unit="C",
                                gamma_market_id="12", stake=2, result="OPEN", side="NO",
                                entry_price=.57, model_prob=.20, shares=3.5, fee=.005,
                                fee_model="taker_at_entry"), 23)
        for field in ("SIMULAÇÃO", "NO", "80,0%", "0,5700", "0,0050"):
            self.assertIn(field, msg)


class TestBackup(unittest.TestCase):
    def test_large_snapshot_is_read_by_immutable_sha(self):
        sha = "a" * 40
        meta = Mock(status_code=200)
        meta.json.return_value = dict(encoding="none", sha=sha, content="")
        blob = Mock(content=b"data")
        with patch.object(sync.requests, "get", side_effect=[meta, blob]) as get:
            self.assertEqual(sync._get_remote_file("t", "owner/repo", "data-backup", "bankroll.json"),
                             (sha, "data"))
        self.assertTrue(get.call_args.args[0].endswith("/git/blobs/" + sha))

    def test_no_write_on_ambiguous_remote_state(self):
        data = dict(seq=5, history=[], balance=10)
        with (patch.object(sync, "_get_config", return_value=dict(token="t", repo="r", branch="data-backup")),
              patch.object(sync, "_get_remote_file") as read, patch.object(sync.requests, "put") as put):
            for remote in (None, ("sha", "broken"), ("sha", json.dumps(dict(data, balance=9)))):
                read.return_value = remote
                self.assertFalse(sync.commit_bankroll(data))
            read.return_value = ("sha", json.dumps(data))
            self.assertTrue(sync.commit_bankroll(data))
            put.assert_not_called()

    def test_no_local_publication_on_failed_save(self):
        with (patch.object(bankroll, "persistence_mode", return_value="github"),
              patch.object(bankroll, "github_persistence_primary", return_value=True),
              patch.object(sync, "commit_bankroll", return_value=False),
              patch.object(bankroll, "_write_local") as write):
            with self.assertRaises(RuntimeError):
                bankroll._persist_unlocked(dict(seq=5, history=[], balance=10))
            write.assert_not_called()

    def test_risk_checks_fail_closed(self):
        with (patch.object(bot, "load_bankroll", return_value={"history": []}),
              patch.object(bot, "record_decision"), patch.object(bot, "process_city") as process,
              patch.object(bot, "check_balance_invariant") as check):
            for diff in (float("nan"), .51, -.51):
                check.return_value = diff
                bot.scheduled_trading()
            check.side_effect = RuntimeError("indisponível")
            bot.scheduled_trading()
        process.assert_not_called()

    def test_invalid_debit_does_not_change_state(self):
        data = dict(balance=3, history=[])
        with patch.object(bankroll, "atomic_update", side_effect=lambda fn: fn(data)):
            for stake in (4, -1, 0, "nan", "inf", None):
                self.assertFalse(bankroll.record_trade(dict(stake=stake)))
        self.assertEqual(data, dict(balance=3, history=[]))


@unittest.skipUnless(os.getenv("TEST_OPEN_BOOK") == "1", "consulta opcional ao livro público")
class TestPublicBook(unittest.TestCase):
    def test_public_book(self):
        """Só leitura. Não inicia bot, Telegram, gravação ou envio de ordens."""
        from collections import Counter
        from config import MAX_POSITION
        reasons = Counter()
        for city in ("sao-paulo", "tokyo", "london", "miami"):
            markets = gamma.fetch_markets(city)
            print(city, "contratos elegíveis", len(markets))
            for market in sorted(markets, key=lambda m: abs(m["yes_price"] - .30))[:4]:
                quote = paper.simulate_paper_buy(market, "YES", MAX_POSITION)
                if not quote.ok:
                    reasons[quote.reason] += 1
                    continue
                self.assertEqual(quote.token_id, market["yes_token_id"])
                self.assertGreater(quote.shares, 0)
                self.assertLessEqual(quote.filled_cost, MAX_POSITION + 1e-9)
                print("Simulação em memória", market["gamma_market_id"], market["station_icao"],
                      market["market_date"], "taxa", quote.taker_rate, "níveis", quote.levels_used)
                return
        self.fail(f"Nenhum livro pôde ser validado na amostra. Motivos {dict(reasons)}")
