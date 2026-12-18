from datetime import datetime
from unittest.mock import patch
import unittest
from scripts import intraday as app


class IntradayTest(unittest.TestCase):
    def test_reversals(self):
        for previous, last, expected in [(10.4, 10.3, "高抛"), (9.6, 9.7, "低吸"), (10, 10, None)]:
            rows = [f"093{i} {p} 100 100000" for i, p in enumerate([10, 10, previous, last])]
            payload = {"data": {"sz": {"data": {"date": "20261218", "data": rows}, "qt": {"sz": ["", "test"]}}}}
            result = app.signal(payload, "sz", datetime(2026, 12, 18, 9, 33))
            self.assertEqual(result and result[:2], expected)
            self.assertIsNone(app.signal(payload, "sz", datetime(2026, 12, 18, 9, 40)))

    def test_no_cooldown(self):
        with patch.object(app, "fetch", return_value="signal"), patch.object(app, "ding") as ding, patch.object(app, "email") as mail:
            for _ in range(2):
                app.check(["sz002297"])
            self.assertEqual((ding.call_count, mail.call_count), (2, 2))
