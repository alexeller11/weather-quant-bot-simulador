"""O Telegram e a carteira são substituídos por objetos de teste."""
import copy
import unittest
from unittest.mock import patch

import milestone_alert as alerts
import notificador as tg
import test_strategy
from strategy import forward_summary


class TestTelegramMilestone(unittest.TestCase):
    def setUp(self):
        self.db = {"history": [test_strategy.TestFirst110().trade(i+1) for i in range(109)], "balance": 123}
        self.now = 1000
        def update(fn):
            data = copy.deepcopy(self.db)
            if fn(data) is not False:
                self.db = data
            return self.db
        self.enterContext(patch.object(alerts, "atomic_update", side_effect=update))
        self.enterContext(patch.object(alerts, "TRADING_ENABLED", True))
        self.enterContext(patch.object(alerts, "PAPER_EXECUTION_REQUIRED", True))
        self.enterContext(patch.object(tg, "CHAT_ID", "11"))
        self.enterContext(patch.object(tg, "TELEGRAM_TOKEN", "fixture"))
        self.enterContext(patch.object(alerts.time, "time", side_effect=lambda: self.now))
        self.post = self.enterContext(patch.object(tg.requests, "post", side_effect=self.respond))
        self.confirm = True
        self.private = True
        self.messages = []

    def respond(self, url, json, timeout):
        from unittest.mock import Mock
        res = Mock(status_code=200)
        if url.endswith("/getChat"):
            res.json.return_value = {"ok": True, "result": {"id": 11, "type": "private" if self.private else "group"}}
        elif url.endswith("/sendMessage"):
            self.messages.append(json)
            res.json.return_value = {"ok": self.confirm}
        else:
            self.fail("Rota inesperada")
        return res

    def test_alert_only_once_for_first_110(self):
        self.assertFalse(alerts.notify_milestone())
        self.post.assert_not_called()
        self.db["history"].extend([test_strategy.TestFirst110().trade(111), test_strategy.TestFirst110().trade(110)])
        original = copy.deepcopy(self.db["history"])
        self.assertTrue(alerts.notify_milestone())
        self.now += 3600
        self.assertFalse(alerts.notify_milestone())
        self.assertEqual(len(self.messages), 1)
        self.assertEqual(self.messages[0]["chat_id"], "11")
        self.assertIn("110 de 110", self.messages[0]["text"])
        self.assertIn("US$ 110,00", self.messages[0]["text"])
        self.assertEqual(self.db["balance"], 123)
        self.assertEqual(self.db["history"], original)

    def test_failed_send_retry_and_private_destination(self):
        self.db["history"].append(test_strategy.TestFirst110().trade(110))
        self.private = False
        self.assertFalse(alerts.notify_milestone())
        self.assertEqual(self.messages, [])
        self.now += 3600
        self.private = True
        self.confirm = False
        self.assertFalse(alerts.notify_milestone())
        self.assertFalse(alerts.notify_milestone())
        self.assertEqual(len(self.messages), 1)
        self.confirm = True
        self.now += 3600
        self.assertTrue(alerts.notify_milestone())
        self.assertEqual(len(self.messages), 2)

    def test_lease_expires_but_not_success(self):
        self.db["history"].append(test_strategy.TestFirst110().trade(110))
        self.db["telegram_milestones"] = {alerts.KEY: {"ticket": "old", "until": 1050}}
        self.assertFalse(alerts.notify_milestone())
        self.post.assert_not_called()
        self.now += 3600
        self.assertTrue(alerts.notify_milestone())

    def test_require_simulation_and_saved_reservation(self):
        self.db["history"].append(test_strategy.TestFirst110().trade(110))
        with patch.object(alerts, "PAPER_EXECUTION_REQUIRED", False):
            self.assertFalse(alerts.notify_milestone())
        with patch.object(alerts, "atomic_update", side_effect=RuntimeError):
            self.assertFalse(alerts.notify_milestone())
        self.post.assert_not_called()

    def test_progress_command_does_not_consume_the_alert(self):
        with patch("bankroll.load_bankroll", return_value=self.db):
            tg.processar_comando("/progresso")
        self.assertIn("109 de 110", self.messages[0]["text"])
        self.assertNotIn("telegram_milestones", self.db)
        self.assertIn("0 de 110", alerts.format_progress(forward_summary([])["milestone"]))
