"""Regressões do Telegram, usando apenas carteiras e respostas fictícias."""
import copy
import unittest
from unittest.mock import patch

import bankroll
from market_resolution import settle_binary
import notificador as tg
import trade_alerts as notices
from operational_health import build_operational_health


class TestTradeAlerts(unittest.TestCase):
    def setUp(self):
        self.db = {"history": [], "balance": 100}
        self.now = 5000
        self.enterContext(patch.object(tg, "TELEGRAM_TOKEN", "teste"))
        self.enterContext(patch.object(tg, "CHAT_ID", "11"))
        self.enterContext(patch.object(notices, "PAPER_EXECUTION_REQUIRED", True))
        self.enterContext(patch.object(notices.time, "time", side_effect=lambda: self.now))
        self.enterContext(patch.object(notices.time, "sleep"))
        self.enterContext(patch.object(bankroll, "atomic_update", side_effect=self.update))
        self.private = self.enterContext(patch.object(tg, "destino_privado", return_value=True))
        self.send = self.enterContext(patch.object(tg, "enviar_mensagem", return_value=True))
        self.trade = dict(city="São Paulo", market_date="2026-12-21", gamma_market_id="731",
                          result="OPEN", target=26.5, target_lo=26, target_hi=27, type="RANGE2",
                          unit="C", side="NO", stake=2, shares=3.5, model_prob=.2, ev=.12,
                          entry_price=.57, fee=.005, fee_model="taker_at_entry", entry_fee=.005,
                          market_id="731_NO", paper_execution=True)

    def update(self, fn):
        data = copy.deepcopy(self.db)
        if fn(data) is not False:
            self.db = copy.deepcopy(data)
        return self.db

    def close(self, yes):
        t = settle_binary(self.trade, yes)
        t.update(resolution_verified=True, resolution_source="polymarket_gamma")
        return t

    def test_demo_command_shows_alternative_results_without_recording(self):
        with patch.object(bankroll, "load_bankroll") as load:
            tg.processar_comando("/exemplos")
            load.assert_not_called()
        bankroll.atomic_update.assert_not_called()
        self.assertEqual(self.send.call_count, 3)
        messages = [call.args[0] for call in self.send.call_args_list]
        for i, msg in enumerate(messages, start=1):
            self.assertIn(f"EXEMPLO {i}/3", msg)
            self.assertIn("SIMULAÇÃO", msg)
            self.assertIn("#DEMO-01", msg)
            self.assertNotIn("oficial", msg)
            self.assertIn("US$ 2,0100", msg)
        self.assertIn("ABERTA", messages[0])
        self.assertIn("US$ 97,99", messages[0])
        self.assertIn("Lucro líquido US$ +1,9900", messages[1])
        self.assertIn("US$ 101,99", messages[1])
        self.assertIn("Prejuízo líquido US$ -2,0100", messages[2])
        self.assertIn("US$ 97,99", messages[2])
        self.assertEqual(self.db, {"history": [], "balance": 100})

    def test_demo_requires_private_destination_and_paper(self):
        self.private.return_value = False
        tg.processar_comando("/exemplos")
        self.private.return_value = True
        with patch.object(notices, "PAPER_EXECUTION_REQUIRED", False):
            tg.processar_comando("/exemplos")
        self.send.assert_not_called()

    def test_deploy_preview_is_opt_in_recent_and_revision_bound(self):
        self.now = 1800000000
        with patch.dict(tg.os.environ, {"RENDER_GIT_COMMIT": "abc"}):
            for value in ("", "other:1800000000", "abc:bad", "abc:1799999760", "abc:1800000001"):
                tg.os.environ["TELEGRAM_DEMO_ONCE"] = value
                tg._previa_do_deploy()
            self.send.assert_not_called()
            tg.os.environ["TELEGRAM_DEMO_ONCE"] = "abc:1799999990"
            tg._previa_do_deploy()
            tg._previa_do_deploy()
            self.assertEqual(self.send.call_count, 3)
            bankroll.atomic_update.assert_not_called()

    def test_open_report_read_only_and_no_is_quoted_directly(self):
        t = dict(self.trade, no_token_id="42", yes_token_id="81", clob_token_id="42")
        history = [t, self.close(False), dict(t, real_order_id="abc")]
        before = copy.deepcopy(history)
        book = dict(timestamp=self.now, asset_id="42", bids=[
            dict(price=".63", size="2"), dict(price=".72", size="1")])
        with patch("dashboard.load_data", return_value=({"history": history}, None)), \
                patch("open_positions.fetch_order_book", return_value=book) as fetch:
            tg.processar_comando("/abertas")
            fetch.assert_called_once_with("42")
        self.send.assert_called_once()
        msg = self.send.call_args.args[0]
        for expected in ("1 em aberto", "0,7200", "US$ +1,50", "US$ -2,00", "NO", "SIMULAÇÃO"):
            self.assertIn(expected, msg)
        self.assertEqual(history, before)
        bankroll.atomic_update.assert_not_called()

    def test_open_report_rejects_wrong_or_stale_quotes_and_non_private_destination(self):
        from open_positions import best_bid
        t = dict(self.trade, no_token_id="42", clob_token_id="42")
        book = dict(timestamp=self.now, asset_id="42", bids=[dict(price=".7", size=3)])
        for invalid in [dict(book, timestamp=0), dict(book, asset_id="17"), dict(book, bids=[])]:
            with patch("open_positions.fetch_order_book", return_value=invalid):
                self.assertIsNone(best_bid(t))
        self.private.return_value = False
        tg.processar_comando("/abertas")
        self.send.assert_not_called()

    def test_status_no_side_and_zero_probability(self):
        t = dict(self.trade, model_prob=0)
        with patch.object(bankroll, "load_bankroll", return_value={"history": [t]}):
            tg.processar_comando("/status")
        self.assertIn("NO", self.send.call_args.args[0])
        self.assertIn("100,0%", self.send.call_args.args[0])

    def test_deploy_open_report_never_sends_examples(self):
        self.now = 1800000000
        with patch.dict(tg.os.environ, {"RENDER_GIT_COMMIT": "abc",
                        "TELEGRAM_DEMO_ONCE": "abc:1799999990:abertas"}), \
                patch.object(tg, "enviar_abertas") as send:
            tg._previa_do_deploy()
            tg._previa_do_deploy()
            send.assert_called_once()
            self.send.assert_not_called()

    def test_opening_after_save_no_replay_or_duplicate(self):
        self.assertTrue(bankroll.record_trade(self.trade))
        self.assertFalse(bankroll.record_trade(self.trade))
        self.send.assert_not_called()
        self.assertEqual(self.db["balance"], 98)
        self.assertEqual(notices.flush_trade_alerts(), 1)
        self.assertEqual(notices.flush_trade_alerts(), 0)
        self.send.assert_called_once()
        msg = self.send.call_args.args[0]
        for part in ["ABERTA", "SIMULAÇÃO", "#731", "NO", "26 a 27 °C", "21/12/2026",
                     "80,0%", "US$ 98,00", "0,0050", "0,5700", "+12,00%"]:
            self.assertIn(part, msg)
        self.assertNotIn("Lucro líquido", msg)

    def test_verified_close_profit_and_loss_and_balance_at_each_event(self):
        self.assertTrue(notices.enqueue_trade(self.db, self.close(False)))
        self.db["balance"] = 103.5
        # O valor deve também ser justificado por um fechamento verificado.
        self.db["history"].append(dict(self.close(False), strategy_version="paper-station-v2",
                                       entry_time="2026-12-21T00:00:00Z", exit_time="2026-12-22T00:00:00Z",
                                       shares=5.5, pnl=3.5))
        self.assertTrue(notices.enqueue_trade(self.db, dict(self.close(True), gamma_market_id="732")))
        self.assertEqual(notices.flush_trade_alerts(), 2)
        win, loss = [c.args[0] for c in self.send.call_args_list]
        for part in ["FECHADA", "oficial <b>NO", "Lucro líquido US$ +1,5000", "+75,00%",
                     "Valor recebido US$ 3,5000", "US$ 100,00"]:
            self.assertIn(part, win)
        for part in ["oficial <b>YES", "Prejuízo líquido US$ -2,0000", "-100,00%",
                     "Valor recebido US$ 0,0000", "US$ 103,50"]:
            self.assertIn(part, loss)
        self.assertNotIn(notices.QUEUE, self.db)

    def test_legacy_keeps_own_fee_and_does_not_replay_history(self):
        old = dict(self.trade)
        for key in ("fee_model","entry_fee","paper_execution"):
            old.pop(key)
        closed = settle_binary(old, False)
        closed.update(resolution_verified=True, resolution_source="polymarket_gamma")
        self.db["history"].append(closed)
        self.assertEqual(notices.flush_trade_alerts(), 0)
        self.assertTrue(notices.enqueue_trade(self.db, closed))
        self.assertFalse(notices.enqueue_trade(self.db, closed))
        notices.flush_trade_alerts()
        self.assertIn("na liquidação", self.send.call_args.args[0])
        self.assertIn(notices._fmt(closed["pnl"], 4, True), self.send.call_args.args[0])

    def test_invalid_events_and_private_destination(self):
        for t in (dict(self.trade, paper_execution=False), dict(self.trade, order_hash="x"),
                  dict(self.close(True), resolution_verified=False), dict(self.close(True), result="WIN"),
                  dict(self.close(False), resolution_source="offline"), dict(self.trade, result="VOID")):
            self.assertFalse(notices.enqueue_trade(self.db, t))
        self.private.return_value = False
        notices.enqueue_trade(self.db, self.trade)
        self.assertEqual(notices.flush_trade_alerts(), 0)
        self.send.assert_not_called()
        self.assertEqual(build_operational_health(self.db, decision_events=[])["pending_trade_alerts"], 1)

    def test_resume_partial_delivery_with_no_repeated_opening(self):
        notices.enqueue_trade(self.db, self.trade)
        notices.enqueue_trade(self.db, self.close(True))
        self.send.side_effect = [True, False, True]
        self.assertEqual(notices.flush_trade_alerts(), 1)
        self.assertEqual(notices.flush_trade_alerts(), 0)
        self.assertEqual(self.db[notices.QUEUE][0]["key"], "731:close")
        self.now += 301
        self.assertEqual(notices.flush_trade_alerts(), 1)
        self.assertEqual(sum("ABERTA" in c.args[0] for c in self.send.call_args_list), 1)
        self.assertNotIn(notices.QUEUE, self.db)

    def test_do_not_send_before_durable_reservation_or_during_another_send(self):
        notices.enqueue_trade(self.db, self.trade)
        with patch.object(bankroll, "atomic_update", side_effect=RuntimeError):
            self.assertEqual(notices.flush_trade_alerts(), 0)
        self.send.assert_not_called()
        def nested_call(_):
            self.assertEqual(notices.flush_trade_alerts(), 0)
            return True
        self.send.side_effect = nested_call
        self.assertEqual(notices.flush_trade_alerts(), 1)
        self.send.assert_called_once()

    def test_thresholds_and_html_are_safe(self):
        msg = notices.format_trade(dict(self.trade, city="A & B <C>", type="ABOVE", target=28), 98)
        self.assertIn("A &amp; B &lt;C&gt;", msg)
        self.assertIn("28 °C ou mais", msg)
        self.assertIn("28 °C ou menos", notices.format_trade(dict(self.trade, type="BELOW", target=28), 98))
