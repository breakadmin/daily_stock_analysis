import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import wx_reports as wx


class ReportTest(unittest.TestCase):
    @patch.dict(os.environ, WXPUSHER_SPT="test")
    @patch.object(wx, "wxpusher")
    def test_reports(self, push):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            wx.analysis(root)
            push.assert_not_called()
            (root / "report_20261218.md").write_text("# **神州信息**" + "股" * 2000)
            wx.analysis(root)
            text = push.call_args.args[0]
            self.assertIn("神州信息", text)
            self.assertLess(len(text), 1600)
            push.side_effect = TimeoutError
            wx.send("test", "body")

    @patch.object(wx, "send")
    @patch.object(wx.subprocess, "check_output")
    def test_close(self, git, send):
        path = "days/2026-12-18.json"
        doc = json.dumps({"close": {"close": 3000, "changePct": 1, "trend": "上涨"}, "outcome": "hit"})
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "days").mkdir()
            (root / path).write_text(doc)
            git.side_effect = [path, "new old", path, doc, path, "new old", path, "{}"]
            wx.market(root, "close")
            send.assert_not_called()
            wx.market(root, "close")
            self.assertIn("预测正确", send.call_args.args[1])

    @patch.object(wx, "send")
    @patch.object(wx.subprocess, "check_output", return_value="weeks/2026-12-18T120000.json")
    def test_rolling(self, git, send):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "weeks").mkdir()
            (root / git.return_value).write_text(json.dumps(
                {"rolling": True, "days": [{"date": "2026-12-21", "direction": "up"}]}))
            wx.market(root, "rolling")
            self.assertIn("预涨", send.call_args.args[1])
