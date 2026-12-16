import io
import os
import unittest
from email.mime.multipart import MIMEMultipart
from unittest.mock import patch

from src.notification_sender import flow_calendar as flow


@patch.dict(os.environ, {"FUSTOCK_FLOW_CALENDAR": "1"})
class CalendarTest(unittest.TestCase):
    def test_per_stock(self):
        for kind in ("alternative", "related"):
            msg = MIMEMultipart(kind)
            msg["Subject"], msg["From"], msg["To"] = "report", "a@example.org", "b@example.org"
            with patch.object(flow, "urlopen", side_effect=lambda *a, **k: io.BytesIO(b"[]")), \
                    patch.object(flow, "render", return_value=b"png"):
                mail = flow.attach(msg, ["000158", "sz000158", "600519.SH", "AAPL"])
            body, first, second = mail.get_payload()
            self.assertEqual(body.get_content_subtype(), kind)
            self.assertEqual(mail["To"], msg["To"])
            self.assertTrue(first.get_filename().startswith("sz000158-flow-"))
            self.assertTrue(second.get_filename().startswith("sh600519-flow-"))
            self.assertEqual(first.get_payload(decode=True), b"png")

    def test_timeout_preserves_report(self):
        msg = MIMEMultipart()
        with patch.object(flow, "urlopen", side_effect=TimeoutError):
            self.assertIs(flow.attach(msg, ["000158"]), msg)
