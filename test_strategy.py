"""Test strategy."""
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch, Mock

import bankroll
import bot
import forecast
from consensus import _bucket_contains_temp
from model import physical_probability, rounded_bounds_c
from operational_health import build_operational_health
from risk import _bucket_distance
from strategy import VERSION, anchored_yes, net_estimate, forward_summary
from strategy_audit import estimate, reconcile, summary


class TestFirst110(unittest.TestCase):
    def trade(self, n):
        entry = datetime(2026, 12, 22, tzinfo=timezone.utc)
        end = entry + timedelta(hours=n)
        return dict(strategy_version=VERSION, side="NO", result="WIN", market_yes=False,
                    paper_execution=True, resolution_verified=True, resolution_source="polymarket_gamma",
                    entry_time=entry.isoformat(), exit_time=end.isoformat(), gamma_market_id=str(n),
                    pnl=1, stake=4, model_prob=.2, market_price=.3)

    def test_milestone_is_capped_and_sorted_by_actual_closing_time(self):
        a = [self.trade(i) for i in range(1, 110)]
        pending = forward_summary(a)["milestone"]
        self.assertEqual((pending["count"], pending["remaining"], pending["completed"]), (109, 1, False))
        loss = dict(self.trade(110), result="LOSS", market_yes=True, pnl=-4)
        sample = forward_summary(a + [loss])["milestone"]
        self.assertTrue(sample["completed"])
        self.assertEqual((sample["count"], sample["wins"], sample["losses"]), (110, 109, 1))
        self.assertEqual((sample["pnl"], sample["volume"], sample["roi_pct"]), (105, 440, 23.86))
        self.assertEqual(sample["last_exit"], loss["exit_time"])
        next_market = self.trade(111)
        next_market["exit_time"] = datetime.fromisoformat(next_market["exit_time"]).astimezone(
            timezone(-timedelta(hours=5))).isoformat()
        later = forward_summary([next_market, loss, *reversed(a)])
        self.assertEqual(later["verified"], 111)
        self.assertEqual(later["milestone"], sample)

    def test_only_unique_verified_simulated_markets_with_valid_closings(self):
        bad = [dict(strategy_version=None), dict(paper_execution=False), dict(real_order_id="x"),
               dict(clob_order_id="x"), dict(order_hash="x"), dict(result="OPEN"), dict(result="VOID"),
               dict(resolution_verified=False), dict(resolution_source="offline"), dict(market_yes=True),
               dict(exit_time=None), dict(exit_time="2026-12-10T00:00:00Z"), dict(stake=0)]
        skipped = [dict(self.trade(n+1), **fields) for n, fields in enumerate(bad)]
        empty = forward_summary(skipped)["milestone"]
        self.assertEqual(empty["count"], 0)
        self.assertIsNone(empty["roi_pct"])
        self.assertIsNone(empty["pnl"])
        trade = self.trade(50)
        m = forward_summary([*skipped, trade, dict(trade), dict(self.trade(51), market_price=None)])["milestone"]
        self.assertEqual((m["count"], m["brier_count"]), (2, 1))
        self.assertEqual((m["brier_model_prob"], m["brier_market_price"]), (.04, .09))


class TestAuditSummary(unittest.TestCase):
    def test_original_wins_are_distinct_from_verified_wins(self):
        rows = [dict(old_win=1, win=0, old=2, pnl=-3, stake=3, changed=True)]
        self.assertEqual(summary(rows, "old")["wins"], 1)
        self.assertEqual(summary(rows)["wins"], 0)
        self.assertEqual(summary(rows)["pnl"], -3)


class TestIntervals(unittest.TestCase):
    def test_contiguous_fahrenheit_contracts_sum_to_one(self):
        for mean in [-15, 0, 10, 20, 45]:
            a = physical_probability("BELOW", 47, "F", mean, 2)
            b = physical_probability("RANGE2", 48.5, "F", mean, 2, 48, 49)
            c = physical_probability("ABOVE", 50, "F", mean, 2)
            self.assertAlmostEqual(a + b + c, 1, places=12)
            self.assertAlmostEqual(b, sum(physical_probability("EXACT", t, "F", mean, 2)
                                          for t in (48, 49)), places=12)

    def test_negative_range_consistent_at_ties(self):
        self.assertEqual(rounded_bounds_c("RANGE2", -2.5, "C", -2, -3), (-3.5, -1.5))
        for val, inside in [(-3.5, True), (-1.5, False), (-2, True), (-4, False)]:
            self.assertEqual(_bucket_distance(val, "RANGE2", -2.5, "C", -3, -2)[0], inside)
            self.assertEqual(_bucket_contains_temp(val, "RANGE2", -2.5, "C", -3, -2), inside)


class TestForecastInputs(unittest.TestCase):
    def test_bias_is_station_specific_verified_and_raw(self):
        now = datetime(2026, 12, 20, tzinfo=timezone.utc)
        clock = patch.object(forecast, "datetime", wraps=datetime)
        clock.start().now.return_value = now
        self.addCleanup(clock.stop)
        valid = dict(result="WIN", side="NO", market_yes=False, resolution_verified=True,
                     resolution_source="polymarket_gamma", gamma_market_id="1234", strategy_version=VERSION,
                     entry_time=(now-timedelta(days=7)).isoformat(), exit_time=now.isoformat(),
                     station_icao="SBGR", forecast_c=24, forecast_c_raw=26, real_temp_c=23,
                     forecast_day=2, city="São Paulo")
        rows = [dict(valid, market_date=str((now-timedelta(days=i)).date())) for i in range(1, 4)]
        for bad in [dict(station_icao="LEMD"), dict(strategy_version=None), dict(resolution_verified=False),
                    dict(exit_time=(now+timedelta(days=1)).isoformat()), dict(forecast_c_raw=None)]:
            rows.append(dict(dict(valid, market_date="2026-01-01", real_temp_c=0), **bad))
        with patch.object(bankroll, "load_bankroll", return_value={"history": rows}), patch.dict(forecast._BIAS_CACHE, clear=True):
            self.assertEqual(forecast.compute_bias("sao-paulo"), (3, 3))

    def test_date_cache_rotates_at_midnight(self):
        r = Mock()
        r.json.return_value = {"daily": {"time": ["2026-11-10", "2026-11-11"], "temperature_2m_max": [20, 23]}}
        with (patch.object(forecast, "_request_forecast_with_retry", return_value=r),
              patch.object(forecast, "city_today", side_effect=["2026-11-10", "2026-11-11", "2026-11-12"]),
              patch.dict(forecast._FORECAST_CACHE, clear=True), patch.dict(forecast._CACHE_TIME, clear=True)):
            self.assertEqual(forecast.get_forecast("tokyo", 1)[0], 20)
            self.assertEqual(forecast.get_forecast("tokyo", 1)[0], 23)
            self.assertEqual(forecast.get_forecast("tokyo", 1), (None, None))

    def test_owm_uses_local_date(self):
        response = Mock(status_code=200)
        response.json.return_value = {"list": [
            dict(dt_txt="2026-12-01 03:00:00", main=dict(temp_max=35)),
            dict(dt_txt="2026-12-02 03:00:00", main=dict(temp_max=18))]}
        with (patch.object(forecast.requests, "get", return_value=response),
              patch.object(forecast, "OPENWEATHERMAP_KEY", "example"),
              patch.object(forecast, "city_today", return_value="2026-12-01")):
            self.assertEqual(forecast._get_forecast_openweathermap("new-york", 1)[0], 18)

    def test_past_dates_do_not_reuse_today(self):
        with patch.object(bot, "city_today", return_value="2026-12-31"):
            self.assertEqual(bot._forecast_day_for_market("2027-01-01", "tokyo"), 2)
            self.assertLess(bot._forecast_day_for_market("2026-12-30", "tokyo"), 1)
            self.assertLess(bot._forecast_day_for_market("inválida", "tokyo"), 1)


class TestFilters(unittest.TestCase):
    def test_adjustment_and_net_cost_for_no(self):
        self.assertAlmostEqual(anchored_yes(.04, .24), .19)
        _, chance, ev = net_estimate(.04, .24, "NO", .80)
        self.assertAlmostEqual(chance, .81)
        self.assertLess(ev, .05)
        with self.assertRaises(ValueError):
            net_estimate(float("nan"), .24, "NO", .80)

    def test_no_paper_debit_when_edge_disappears(self):
        market = dict(no_token_id="123", taker_rate=.01)
        book = dict(asset_id="123", min_order_size="1", timestamp=datetime.now(timezone.utc).timestamp(),
                    asks=[dict(price=".80", size="100")])
        with (patch.object(bot, "TRADING_ENABLED", True), patch.object(bot, "PAPER_EXECUTION_REQUIRED", True),
              patch("paper_execution.fetch_order_book", return_value=book),
              patch.object(bot, "record_decision") as log, patch.object(bot, "record_trade") as debit):
            bot._execute_trade("Tokyo", market, "2026-12-22", "EXACT", 19, "C",
                               .24, .04, .20, 4, 2, 4.5, 13, None, None, "x_NO", "NO")
            self.assertEqual(log.call_args.args[1], "post_execution_ev_insuficiente")
            debit.assert_not_called()

    def test_prevent_repeated_gamma_with_different_key(self):
        data = dict(balance=30, history=[dict(market_id="9100012")])
        with patch.object(bankroll, "atomic_update", side_effect=lambda fn: fn(data)):
            self.assertFalse(bankroll.record_trade(dict(gamma_market_id="9100012", market_id="x_YES", stake=4)))
        self.assertEqual(data["balance"], 30)

    def test_forward_counters_only_count_verified_new_simulations(self):
        t = dict(strategy_version=VERSION, market_yes=False, side="NO", result="WIN",
                 resolution_verified=True, resolution_source="polymarket_gamma", gamma_market_id="9",
                 entry_time="2026-12-22T10:20:00+00:00", exit_time="2026-12-23T11:00:00Z",
                 stake=4, pnl=1, model_prob=.25, raw_model_prob=.10,
                 market_price=.30, paper_execution=True)
        old = dict(t, strategy_version=None)
        events = [old, t, dict(t, result="OPEN"), dict(t, resolution_verified=False)]
        self.assertIsNone(forward_summary([old])["pnl"])
        info = build_operational_health({"history": events}, decision_events=[])["strategy"]
        self.assertEqual((info["open"], info["verified"], info["pnl"]), (1, 1, 1))
        self.assertAlmostEqual(info["brier_model_prob"], .0625)
        self.assertAlmostEqual(info["brier_market_price"], .09)

    def test_replay_does_not_read_outcome_or_use_rounded_stake_for_limits(self):
        row = dict(side="NO", market_price=.25, entry_price=.75, forecast_c=35, sigma_total=4.5,
                   paper_execution=True, city="Tokyo", forecast_day=2, type="EXACT", unit="C",
                   target=29, stake=4.0002, filled_cost=4)
        result = estimate(row)
        self.assertNotEqual(result[1], "valor")
        self.assertEqual(result, estimate(dict(row, result="WIN", market_yes=False, pnl=3)))
        self.assertEqual(result, estimate(dict(row, result="LOSS", market_yes=True, pnl=-4)))

    def test_reject_mismatched_audit(self):
        with self.assertRaises(ValueError):
            reconcile(dict(seq=2), dict(snapshot_seq=1))
