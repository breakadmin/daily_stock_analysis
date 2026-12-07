import json
from tempfile import TemporaryDirectory
from unittest.mock import patch
from io import BytesIO
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock, patch
from urllib.error import URLError
from datetime import date, datetime

import market_review as market
import market_mail
import us_calendar as calendar


class MarketReviewTest(unittest.TestCase):
    def test_recovers_from_a_transient_transport_failure(self):
        with patch.object(market, "urlopen", side_effect=[URLError("connection interrupted"), BytesIO(b"{}")]) as request:
            self.assertEqual("{}", market.fetch(market.DAILY))
            self.assertEqual(2, request.call_count)

    def test_forecast_gate_never_uses_a_late_or_historical_run(self):
        day = date(2026, 12, 4)
        self.assertTrue(market.can_publish_forecast(day, datetime(2026, 12, 4, 9, 12, tzinfo=market.SHANGHAI)))
        self.assertFalse(market.can_publish_forecast(day, datetime(2026, 12, 4, 9, 30, tzinfo=market.SHANGHAI)))
        self.assertFalse(market.can_publish_forecast(day, datetime(2026, 12, 5, 9, 12, tzinfo=market.SHANGHAI)))

    def test_forecast_ignores_target_day_bar_and_is_immutable(self):
        day = date(2026, 12, 4)
        now = datetime(2026, 12, 4, 9, 12, tzinfo=market.SHANGHAI)
        days = [date(2026, 11, 26), date(2026, 11, 27), date(2026, 11, 30),
                date(2026, 12, 1), date(2026, 12, 2), date(2026, 12, 3), day]
        bars = {d: [v, v, v, v] for d, v in zip(days, [3500, 3510, 3520, 3530, 3540, 3550, 3000])}
        forecast = market.make_forecast(bars, days[-2], now)
        self.assertEqual("up", forecast["direction"])
        entry = {"forecast": forecast}
        result = market.merge(entry, "forecast", {"direction": "down"})
        self.assertEqual(forecast, result["forecast"])
        self.assertEqual("hit", market.merge(entry, "close", {"changePct": 0.2})["outcome"])

    def test_overseas_validates_time_and_changes_forecast(self):
        now = datetime(2026, 12, 7, 9, 7, tzinfo=market.SHANGHAI)
        fields = [""] * 33
        fields[3], fields[4] = "97", "100"
        fields[30] = "2026-12-04 16:45:25"
        quote = f'v_us.INX="{"~".join(fields)}";'
        signals = market.read_overseas(quote, now)
        self.assertEqual(-3.0, signals[0]["changePct"])
        self.assertEqual("2026-12-05T05:45:25+08:00", signals[0]["asOf"])
        self.assertEqual([], market.read_overseas(quote, now.replace(day=14)))
        self.assertEqual([], market.read_overseas(quote, now.replace(day=4)))
        self.assertEqual([], market.read_overseas(quote.replace("16:45", "12:45"), now))
        days = [date(2026, 11, 27), date(2026, 11, 30)] + [date(2026, 12, d) for d in range(1, 5)]
        bars = {day: [3500 + i] * 4 for i, day in enumerate(days)}
        self.assertEqual("down", market.make_forecast(bars, days[-1], now, signals)["direction"])

    def test_event_study_separates_after_close_release_from_next_session(self):
        now = datetime(2026, 12, 10, 9, 7, tzinfo=market.SHANGHAI)
        dates = [date(2026, 12, d) for d in (1, 2, 3, 4, 7, 8, 9, 10)]
        bars = {day: [price] * 4 for day, price in zip(dates, (100, 101, 95, 99, 100, 95, 96, 200))}
        def event(day, hour):
            return calendar.release("美国 CPI", datetime(2026, 12, day, hour, tzinfo=market.SHANGHAI), "official")
        history = [event(4, 21), event(4, 22), event(8, 21), event(9, 21), event(10, 21)]
        before = market.study_events([event(10, 21)], history, bars, dates[-2], now)[0]
        after = market.study_events([event(9, 21)], history, bars, dates[-2], now)[0]
        self.assertEqual(("before", 3, 2), (before["window"], before["samples"], before["up"]))
        self.assertEqual(("after", 2, 2), (after["window"], after["samples"], after["up"]))
        self.assertFalse(after["used"])

    def test_indexes_a_manual_outlook_alongside_scheduled_outlooks(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            market.write_data(root, "weeks", "2026-12-07", {"rolling": False})
            market.write_data(root, "weeks", "2026-12-07T183000", {"rolling": True})
            index = json.loads((root / "index.json").read_text())
            self.assertEqual([True, False], [week["rolling"] for week in index["weeks"]])

    def test_manual_outlook_starts_at_next_unopened_session(self):
        with patch.object(market, "holidays", return_value={date(2026, 12, 9)}):
            before = datetime(2026, 12, 7, 9, 29, tzinfo=market.SHANGHAI)
            after = before.replace(minute=30)
            delayed = market.rolling_sessions(max(before, after))
            self.assertEqual(date(2026, 12, 7), market.rolling_sessions(before)[0])
            self.assertEqual([date(2026, 12, d) for d in (8, 10, 11, 14, 15)], delayed)

    def test_weekly_preview_crosses_year_and_skips_holidays(self):
        now = datetime(2027, 1, 3, 18, 40, tzinfo=market.SHANGHAI)
        monday = market.preview_monday(now)
        self.assertEqual(date(2027, 1, 4), monday)
        self.assertIsNone(market.preview_monday(now.replace(day=4, hour=9, minute=30)))
        self.assertEqual(monday, market.preview_monday(now.replace(day=4, hour=8, minute=47)))
        days = [date(2026, 12, d) for d in (24, 25, 28, 29, 30, 31)]
        bars = {day: [3500 + i] * 4 for i, day in enumerate(days)}
        bars[monday] = [1000] * 4
        sessions = [date(2027, 1, d) for d in (4, 6, 7, 8)]
        signal = {"name": "标普500", "market": "US", "changePct": 1, "asOf": "2027-01-02T05:00:00+08:00"}
        result = market.make_week(bars, days[-1], now, sessions, [signal], [], [], [])
        self.assertEqual("up", result["direction"])
        self.assertEqual("2026-12-31", result["basedOn"])
        self.assertEqual("2027-01-08", result["end"])
        self.assertEqual([d.isoformat() for d in sessions], [d["date"] for d in result["days"]])
        self.assertEqual([], result["days"][0]["eventStudies"])

    def test_session_and_intraday_validation(self):
        day = date(2026, 12, 4)
        self.assertFalse(market.is_trading_day(date(2026, 12, 5), set()))
        self.assertFalse(market.is_trading_day(day, {day}))
        bars = {date(2026, 12, 3): [100]*4, day: [101, 98, 101, 97]}
        close = market.make_close(bars, day, date(2026, 12, 3), [["09:30",101], ["15:00",98]])
        self.assertEqual("高开 → 单边下行", close["trend"])
        self.assertAlmostEqual(-2.0, close["changePct"])
        fallback = market.make_close(bars, day, date(2026, 12, 3), [["09:30",101], ["14:59",98]])
        self.assertEqual([], fallback["minutes"])


class MarketMailTest(unittest.TestCase):
    def test_only_published_predictions_are_sent_and_recorded(self):
        now = datetime(2026, 12, 7, 9, 12, tzinfo=market.SHANGHAI)
        daily = {"date": "2026-12-07", "forecast": {"direction": "down", "asOf": now.isoformat()},
                 "events": [{"title": "美国 CPI", "beijing": "2026-12-07T21:30:00+08:00"}]}
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            market.write_data(root, "days", daily["date"], {"date": daily["date"]})
            delivered = []
            self.assertFalse(market_mail.notify(root, "forecast", now, lambda subject, body: delivered.append(body)))
            market.write_data(root, "days", daily["date"], daily)
            def failed(subject, body):
                raise OSError("SMTP offline")
            with self.assertRaises(OSError):
                market_mail.notify(root, "forecast", now, failed)
            self.assertTrue(market_mail.notify(root, "forecast", now, lambda subject, body: delivered.append(body)))
            self.assertFalse(market_mail.notify(root, "forecast", now, lambda subject, body: delivered.append(body)))
            self.assertEqual(1, len(delivered))
            self.assertIn("预跌", delivered[0])
            self.assertIn("2026-12-07 21:30 美国 CPI", delivered[0])

    def test_uses_existing_email_sender_and_recipients(self):
        module = ModuleType("src.notification_sender.email_sender")
        module.EmailSender = Mock()
        sender = module.EmailSender.return_value
        sender.send_to_email.return_value = True
        env = {"EMAIL_SENDER": "sender@example.invalid", "EMAIL_PASSWORD": "fixture-credential",
               "EMAIL_RECEIVERS": "first@example.invalid, second@example.invalid"}
        with patch.dict(sys.modules, {module.__name__: module}), patch.dict(os.environ, env):
            market_mail.smtp_send("FuStock 一周展望", "测试内容")
        config = module.EmailSender.call_args.args[0]
        self.assertEqual(["first@example.invalid", "second@example.invalid"], config.email_receivers)
        sender.send_to_email.assert_called_once_with("测试内容", subject="FuStock 一周展望", timeout_seconds=15)

    def test_published_weekly_forecast_can_be_sent_after_the_cutoff(self):
        now = datetime(2026, 12, 7, 9, 31, tzinfo=market.SHANGHAI)
        week = {"direction": "up", "asOf": "2026-12-07T09:29:00+08:00",
                "days": [{"date": "2026-12-07", "direction": "up"}]}
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            market.write_data(root, "weeks", "2026-12-07", week)
            sent = []
            self.assertIsNone(market.preview_monday(now))
            self.assertTrue(market_mail.notify(root, "weekly", now, lambda subject, body: sent.append(subject)))
            self.assertIn("一周展望", sent[0])


class UsCalendarTest(unittest.TestCase):
    def test_bls_daylight_saving_conversion(self):
        stamp = "BEGIN:VCALENDAR\nBEGIN:VEVENT\nDTSTART;TZID=America/New_York:20260714T083000\nSUMMARY:Consumer Price Index for June 2026\nEND:VEVENT\nEND:VCALENDAR"
        events = calendar.read_bls(stamp, date(2026,7,14))
        self.assertEqual("2026-07-14T20:30:00+08:00", events[0]["beijing"])

    def test_fed_release_after_midnight_is_attached_to_us_date(self):
        text = """<h4>FOMC Meetings</h4><div class="col-xs-2"><p>2:00 p.m.</p></div>
          <div class="col-xs-7"><p>FOMC Meeting</p></div><div class="col-xs-3"><p>9</p></div><h4>Statistical Releases</h4>"""
        events = calendar.read_fed(text, date(2026,12,9), "https://www.federalreserve.gov/calendar")
        self.assertEqual("美联储利率决议", events[0]["title"])
        self.assertEqual("2026-12-10T03:00:00+08:00", events[0]["beijing"])
        self.assertTrue(calendar.on_review_day(events[0], date(2026,12,9)))

    def test_bls_official_snapshot_is_used_when_direct_access_fails(self):
        def blocked(_):
            raise OSError("source unavailable")
        events, sources = calendar.load_events(date(2026, 12, 7), blocked, date(2026, 12, 4))
        self.assertEqual(["美国非农就业"], [item["title"] for item in events])
        self.assertEqual("2026-12-04T21:30:00+08:00", events[0]["beijing"])
        self.assertIn("BLS（官方日历快照）", sources)

    def test_bea_distinguishes_national_pce_from_state_series(self):
        text = """<th>Year 2026</th><tr><td>December 23 8:30 AM</td><td class="release-title">Personal Income and Outlays</td></tr>
          <tr><td>December 23 8:30 AM</td><td class="release-title">Real Personal Consumption Expenditures by State</td></tr>"""
        events = calendar.read_bea(text, date(2026,12,23), "https://www.bea.gov/news/schedule")
        self.assertEqual(["美国 PCE（个人收入与支出）"], [event["title"] for event in events])
        self.assertEqual("2026-12-23T21:30:00+08:00", events[0]["beijing"])


if __name__ == "__main__":
    unittest.main()
