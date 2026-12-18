import unittest
from datetime import datetime
from unittest.mock import patch

from scripts import intraday as app


class TestIntraday(unittest.TestCase):
    def test_crossover_and_divergence(self):
        series = [(i, 10, 100) for i in range(40)]
        self.assertIn("金叉", app.classify(series + [(41, 11, 60)])[0])
        self.assertIn("量缩", app.classify(series + [(41, 11, 60)])[1])
        self.assertIn("死叉", app.classify(series + [(41, 9, 100)])[0])
        self.assertIn("放量", app.classify(series + [(41, 9, 160)])[1])
        self.assertFalse(app.classify(series))
        self.assertFalse(app.classify(series + [(41, 11, 0)]))

    def test_sessions(self):
        session = {"data": ["0930 10 5", "0935 11 20", "1130 9 100",
                            "1300 9 100", "1305 10 110", "1530 10 130"]}
        self.assertEqual(list(app.bars(session, 5)), [(575, 11, 15), (785, 10, 10)])
        self.assertFalse(list(app.bars(session, 5, 574)))
        self.assertFalse(app.technical({"data": [{"date": "20261217"}]}, "x",
                                       datetime(2026, 12, 18, 10, 10), 5))

    def test_independent_delivery(self):
        sent = {}
        with patch.object(app, "fetch", return_value=[("id", "alert")]), \
                patch.object(app, "ding") as ding, patch.object(app, "email") as mail:
            ding.__name__, mail.__name__ = "ding", "email"
            ding.side_effect = [ValueError(), None]
            for _ in range(3):
                app.check(["x"], 5, sent)
            self.assertEqual(mail.call_count, 1)
            self.assertEqual(ding.call_count, 2)

    def test_window(self):
        day = datetime(2026, 12, 18, 9, 15, tzinfo=app.TZ)
        with patch.dict(app.os.environ, {"STOCK_LIST_CONFIG": "600000", "VERIFY_ONLY": "false"}), \
                patch.object(app, "datetime") as dt, patch.object(app.time, "time", return_value=day.timestamp()), \
                patch.object(app.time, "sleep") as sleep, patch.object(app, "check", return_value=0):
            dt.now.return_value = day
            app.main()
            times = [call.args[0] for call in sleep.call_args_list]
            self.assertEqual(times[0], 0)
            self.assertEqual(times[-1], 345 * 60)
            self.assertFalse(any(135 * 60 < t < 225 * 60 for t in times))

    def test_selection(self):
        self.assertEqual(app.select_codes("600000", ""), ["sh600000"])
        self.assertEqual(app.select_codes("600000", "inherit|000555|600000"), ["sz000555"])
        self.assertEqual(app.select_codes("600000", "only|920001|"), ["bj920001"])
        self.assertEqual(app.select_codes("600000", "only||"), [])
        with self.assertRaises(SystemExit):
            app.select_codes("600000", "only|bad|")

    def test_short_alert(self):
        rows = ["0951 12.73 100 131590", "0952 12.75 100 131590",
                "0953 12.74 100 131590", "0954 12.85 100 131590"]
        stock = {"qt": {"sz000555": ["", "神州信息"]}, "data": {"date": "20261218", "data": rows}}
        msg = app.signal({"data": {"sz000555": stock}}, "sz000555", datetime(2026, 12, 18, 9, 54))
        self.assertEqual(msg, "【低吸观察】神州信息 000555 · 09:54 · 12.85 元\n低于均价 2.35%，从 12.73 元反弹 0.94%")

    def test_missing_turnover(self):
        data = {"date": "20261218", "data": ["0930 10 100", "0931 10 110", "0932 10.4 111", "0933 10.3 112"]}
        payload = {"data": {"bj920992": {"qt": {"bj920992": ["", "测试"]}, "data": data}}}
        result = app.signal(payload, "bj920992", datetime(2026, 12, 18, 9, 33))
        self.assertIn("高于估算均价", result)

    def test_wechat_payload_and_target(self):
        import io
        import json
        with patch.dict(app.os.environ, {"WXPUSHER_SPT": "SPT_fixture"}), patch.object(app, "urlopen") as post:
            post.return_value = io.BytesIO(b'{"code":1000,"data":[{"code":1000}]}')
            app.wxpusher("GPT_Flow\n低吸观察\n原因")
            req = post.call_args.args[0]
            self.assertEqual(req.get_method(), "POST")
            self.assertNotIn("SPT_", req.full_url)
            self.assertEqual(json.loads(req.data)["summary"], "低吸观察")
            for answer in [b'{"code":1001}', b'{"code":1000,"data":[{"code":1001}]}', b'{"code":1000,"data":[]}']:
                post.return_value = io.BytesIO(answer)
                with self.assertRaises(RuntimeError):
                    app.wxpusher("test")

    def test_wechat_only(self):
        with patch.dict(app.os.environ, {"WXPUSHER_TEST": "true", "WXPUSHER_SPT": "SPT_fixture"}), \
                patch.object(app, "ding") as ding, patch.object(app, "email") as mail, \
                patch.object(app, "wxpusher") as wx:
            app.main()
            wx.assert_called_once()
            ding.assert_not_called()
            mail.assert_not_called()

    def test_wechat_retry_does_not_repeat_other_channels(self):
        with patch.dict(app.os.environ, {"WXPUSHER_SPT": "SPT_fixture"}), \
                patch.object(app, "fetch", return_value=[("id", "alert")]), \
                patch.object(app, "ding") as ding, patch.object(app, "email") as mail, \
                patch.object(app, "wxpusher") as wx:
            ding.__name__, mail.__name__, wx.__name__ = "ding", "email", "wxpusher"
            wx.side_effect = [ValueError(), None]
            sent = {}
            for _ in range(3):
                app.check(["x"], 5, sent)
            self.assertEqual([ding.call_count, mail.call_count, wx.call_count], [1, 1, 2])
