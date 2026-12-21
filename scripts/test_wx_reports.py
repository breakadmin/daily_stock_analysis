import os
from pathlib import Path
import unittest
from unittest.mock import patch

from scripts import intraday


class WeChatRoutingTest(unittest.TestCase):
    def test_only_intraday_workflow_uses_token(self):
        root = Path(__file__).resolve().parents[1] / ".github/workflows"
        self.assertEqual([p.name for p in root.glob("*.y*ml") if "WXPUSHER_SPT" in p.read_text()],
                         ["intraday.yml"])

    @patch.dict(os.environ, WXPUSHER_SPT="test")
    def test_only_reversal_alerts_reach_wechat(self):
        events = [("a", "【高抛观察】A"), ("b", "【低吸观察】B"), ("c", "C 买入观察 · MACD 金叉")]
        calls = [[], [], []]
        with patch.object(intraday, "fetch", return_value=events), \
                patch.object(intraday, "ding", calls[0].append), \
                patch.object(intraday, "email", calls[1].append), \
                patch.object(intraday, "wxpusher", calls[2].append):
            self.assertEqual(intraday.check(["example"], 5, {}), 0)
            for channel in calls:
                self.assertIn("高抛观察", channel[0])
                self.assertIn("低吸观察", channel[0])
            self.assertNotIn("MACD", calls[2][0])
            self.assertIn("MACD", calls[0][0])
            self.assertEqual(calls[0], calls[1])
