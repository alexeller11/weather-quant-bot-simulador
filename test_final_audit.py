"""Cenários de validação sem rede, persistência, Telegram ou ordens."""
import copy
from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import patch

import bankroll
import dashboard
import forecast
import gamma_parser
import risk
import station_data
import weekly_report
from market_resolution import settle_binary
from settlement import _compute_settlement
from strategy import VERSION, forward_summary, paper_capital
from validacao import metricas_modelo


def verified(gid="21", yes=False):
    t = dict(strategy_version=VERSION, resolution_verified=True,
             resolution_source="polymarket_gamma", side="NO", paper_execution=True,
             city="Tokyo", gamma_market_id=gid, entry_time="2026-12-22T10:00:00Z",
             exit_time="2026-12-23T01:00:00Z", market_date="2026-12-22", type="EXACT",
             model_prob=.25, market_price=.30, entry_price=.70,
             stake=3.51, shares=5, entry_fee=.01, fee_model="taker_at_entry")
    return settle_binary(t, yes)


class TestValidationBudget(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("config.START_BALANCE", 100.))
        self.data = dict(start_balance=200, balance=350.00, history=[
            dict(verified("11"), strategy_version=None, pnl=500),
            dict(verified("12"), result="OPEN", strategy_version=None, stake=4),
            verified("13"), verified("13"), verified("14", True),
        ])

    def test_old_profits_and_duplicate_cannot_inflate_capital(self):
        snapshot = copy.deepcopy(self.data)
        info = forward_summary(self.data["history"])
        self.assertEqual((info["verified"], info["milestone"]["count"]), (2, 2))
        self.assertEqual(info["pnl"], -2.02)
        self.assertEqual(paper_capital(self.data), {"base": 100, "available": 93.98})
        self.assertEqual(self.data, snapshot)
        self.assertEqual(paper_capital(dict(self.data, balance=18))["available"], 18.)

    def test_invalid_economics_and_timestamps_excluded_from_all_counts(self):
        for change in [dict(pnl=20), dict(exit_time=None), dict(paper_execution_ok=False),
                       dict(gamma_market_id="x"), dict(entry_fee=-1), dict(shares=0),
                       dict(entry_time="2027-01-01T00:00:00Z")]:
            info = forward_summary([dict(verified(), **change)])
            self.assertEqual(info["verified"], 0)
            self.assertIsNone(info["pnl"])
            self.assertEqual(info["milestone"]["count"], 0)

    def test_dashboard_and_weekly_use_same_roi_and_never_send(self):
        with patch.object(weekly_report, "_load_history", return_value=self.data), \
                patch("notificador.enviar_mensagem") as send:
            message = weekly_report.gerar_relatorio_semanal(False)
            send.assert_not_called()
        stats = dashboard.build_stats(self.data)
        self.assertEqual(stats["total_closed"], 2)
        self.assertEqual(stats["open_count"], 1)
        self.assertEqual(stats["roi_pct"], round(100 * -2.02 / 7.02, 2))
        self.assertEqual(stats["test_capital"]["available"], 93.98)
        self.assertIn("2/110", message)
        self.assertIn(f"ROI {stats['roi_pct']:+.2f}%", message)
        self.assertNotIn("350.00", message)

    def test_edge_measures_net_per_share_not_calibration(self):
        win = verified()
        brier, edge = metricas_modelo([win, verified("22", True)])
        self.assertEqual((brier, edge), (.3125, -20.2))
        self.assertEqual(metricas_modelo([dict(win, model_prob=0)])[1], 29.8)
        self.assertIn("75.0% previsto", weekly_report._calibration_text([win]))

    def test_full_wallet_skips_only_entry_scan(self):
        import bot
        with patch.object(bot, "cities", ["city"]), patch.object(bot, "load_bankroll", return_value=self.data), \
                patch.object(bot, "check_balance_invariant", return_value=0), \
                patch.object(bot, "MAX_OPEN_TRADES", 1), \
                patch.object(bot, "record_decision") as record, patch.object(bot, "process_city") as scan:
            bot.scheduled_trading()
            record.assert_called_once_with("blocked", "max_open_trades", open_count=1)
            scan.assert_not_called()

    def test_limit_rechecked_even_if_another_signal_already_filled(self):
        t = dict(verified("45"), result="OPEN")
        with patch.object(bankroll, "atomic_update", side_effect=lambda fn: fn(self.data)):
            with patch.object(risk, "MAX_OPEN_TRADES", 1):
                self.assertFalse(bankroll.record_trade(t))
            with patch.object(risk, "MAX_TOTAL_EXPOSURE", 7):
                self.assertFalse(bankroll.record_trade(t))
            with patch.object(risk, "MAX_EVENT_EXPOSURE", 4):
                self.assertFalse(bankroll.record_trade(t))
        self.assertEqual(self.data["balance"], 350.00)


class TestClosingClock(unittest.TestCase):
    def test_last_loss_is_determined_by_instant_not_insertion(self):
        now = datetime.now(timezone.utc)
        events = [dict(result="LOSS", city="Tokyo", exit_time=(now-timedelta(minutes=i))
                       .astimezone(timezone(timedelta(hours=-6))).isoformat()) for i in [4, 2, 3]]
        events.append(dict(result="WIN", city="Tokyo", exit_time=(now-timedelta(minutes=8)).isoformat()))
        events.append(dict(result="VOID", city="Tokyo", exit_time=now.isoformat()))
        self.assertEqual(risk.consecutive_losses(events), 3)
        self.assertTrue(risk.trading_cooldown(events)[0])
        self.assertTrue(risk.city_trading_cooldown(events, "Tokyo")[0])
        self.assertFalse(risk.city_trading_cooldown(events, "Miami")[0])
        events.insert(0, dict(result="WIN", exit_time=now.isoformat()))
        self.assertFalse(risk.trading_cooldown(events)[0])

    def test_loss_exactly_at_limit_and_utc_midnight(self):
        midnight = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        ts = midnight.astimezone(timezone(timedelta(hours=-3))).isoformat()
        with patch("config.MAX_DAILY_LOSS", 10):
            t = dict(result="LOSS", exit_time=ts, pnl=-10.)
            self.assertFalse(risk.risk_limits_ok([t], 100., 100.)[0])
            self.assertTrue(risk.risk_limits_ok([dict(t, pnl=-9.99)], 100., 100.)[0])
            self.assertFalse(risk.risk_limits_ok([dict(t, pnl=float("nan"))], 100., 100.)[0])


class TestWeatherAudit(unittest.TestCase):
    def test_inconsistent_resolution_sources_block_entry(self):
        event = dict(resolutionSource="https://www.wunderground.com/history/daily/br/guarulhos/SBGR")
        market = dict(resolutionSource="https://example.org/?site=KJFK")
        self.assertTrue(gamma_parser.station_matches("sao-paulo", event, event))
        self.assertFalse(gamma_parser.station_matches("sao-paulo", market, event))

    def test_daily_reading_is_local_unique_and_celsius(self):
        day = "2026-12-20"
        for days, values, unit in [([day, day], [20, 22], "°C"), ([day], [72], "°F"),
                                   ([day], [20, 22], "°C"), ([day], ["nan"], "°C"),
                                   (["2026-12-21"], [24], "°C")]:
            payload = dict(daily=dict(time=days, temperature_2m_max=values),
                           daily_units=dict(temperature_2m_max=unit))
            with self.assertRaises(ValueError):
                forecast.daily_max_c(payload, day)

    def test_future_and_wrong_day_excluded_from_intraday(self):
        readings = [("2026-12-19T12:00", 38), ("2026-12-20T15:00", 36),
                    ("2026-12-20T11:00", float("inf")), ("2026-12-20T10:00", 19)]
        with patch.object(station_data, "_fetch_hourly", return_value=readings), \
                patch.object(station_data, "city_today", return_value="2026-12-20"), \
                patch.object(station_data, "city_now", return_value=datetime(2026, 12, 20, 12)):
            result = station_data.get_intraday_confirmation("tokyo", "ABOVE", 30)
        self.assertEqual(result["current_max"], 19)

    def test_offline_rounding_uses_half_open_intervals(self):
        base = dict(target=25, type="EXACT", unit="C", side="YES", stake=2, shares=4)
        self.assertEqual(_compute_settlement(base, 25.5)["result"], "LOSS")
        self.assertEqual(_compute_settlement(dict(base, type="ABOVE", target=26), 25.5)["result"], "WIN")
        band = dict(base, type="RANGE2", target_lo=24, target_hi=25)
        self.assertEqual(_compute_settlement(band, 23.5)["result"], "WIN")
        self.assertEqual(_compute_settlement(band, 25.5)["result"], "LOSS")
