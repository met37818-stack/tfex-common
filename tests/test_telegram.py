"""Telegram dispatch: a failure must never leak the bot token or raise."""
import io
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from tfex_common import telegram

TOKEN = "123456789:AAFakeTokenForTestingOnly_abcdefghijklm"


class TestEscapeHtml(unittest.TestCase):

    def test_keeps_supported_tags(self):
        out = telegram.escape_html("<b>bold</b> <code>x</code>")
        self.assertEqual(out, "<b>bold</b> <code>x</code>")

    def test_escapes_stray_angle_brackets(self):
        out = telegram.escape_html("a < b and c > d")
        self.assertEqual(out, "a &lt; b and c &gt; d")

    def test_escapes_ampersand_but_not_entities(self):
        self.assertEqual(telegram.escape_html("P&L"), "P&amp;L")
        self.assertEqual(telegram.escape_html("&amp;"), "&amp;")

    def test_none_is_empty(self):
        self.assertEqual(telegram.escape_html(None), "")


class TestSendAlert(unittest.TestCase):

    def test_connection_error_does_not_leak_token(self):
        buf = io.StringIO()

        def boom(*a, **k):
            raise telegram.requests.ConnectionError(
                "Max retries exceeded with url: "
                f"/bot{TOKEN}/sendMessage")

        with patch.object(telegram.requests, "post", side_effect=boom), redirect_stdout(buf):
            ok = telegram.send_alert(TOKEN, "1", "<b>hi</b>")

        out = buf.getvalue()
        self.assertFalse(ok, "ต้องคืน False ไม่ raise")
        self.assertNotIn(TOKEN, out, "token ต้องไม่หลุดลง log")
        self.assertIn("ConnectionError", out)

    def test_http_error_logs_truncated_and_redacted_body(self):
        buf = io.StringIO()

        class R:
            status_code = 400
            text = f"bad token {TOKEN} " + ("x" * 500)

        with patch.object(telegram.requests, "post", return_value=R()), redirect_stdout(buf):
            ok = telegram.send_alert(TOKEN, "1", "x")
        out = buf.getvalue()
        self.assertFalse(ok)
        self.assertLess(len(out), 400)
        self.assertNotIn(TOKEN, out)
        self.assertIn("***", out)

    def test_success(self):
        class R:
            status_code = 200
            text = '{"ok": true}'

        buf = io.StringIO()
        with patch.object(telegram.requests, "post", return_value=R()), redirect_stdout(buf):
            self.assertTrue(telegram.send_alert(TOKEN, "1", "x"))

    def test_missing_credentials_returns_false(self):
        self.assertFalse(telegram.send_alert("", "1", "x"))
        self.assertFalse(telegram.send_alert(TOKEN, "", "x"))

    def test_escape_flag_applies_escaping(self):
        captured = {}

        class R:
            status_code = 200
            text = ""

        def fake_post(url, json=None, timeout=None):
            captured.update(json)
            return R()

        with patch.object(telegram.requests, "post", side_effect=fake_post), redirect_stdout(io.StringIO()):
            telegram.send_alert(TOKEN, "1", "a < b", escape=True)
        self.assertIn("&lt;", captured["text"])

    def test_send_alert_truncates_over_4096_chars(self):
        captured = {}

        class R:
            status_code = 200
            text = ""

        def fake_post(url, json=None, timeout=None):
            captured.update(json)
            return R()

        with patch.object(telegram.requests, "post", side_effect=fake_post), redirect_stdout(io.StringIO()):
            ok = telegram.send_alert(TOKEN, "1", "<b>" + "x" * 5000 + "</b>")
        self.assertTrue(ok)
        self.assertLessEqual(len(captured["text"]), 4096)
        self.assertEqual(captured["text"].count("<b>"), captured["text"].count("</b>"))

    def test_send_alert_retries_429_and_5xx(self):
        class R:
            def __init__(self, code, headers=None):
                self.status_code = code
                self.text = "err"
                self.headers = headers or {}

        seq = [R(429, {"Retry-After": "1"}), R(200)]
        sleeps = []
        with patch.object(telegram.requests, "post", side_effect=seq), \
             patch.object(telegram.time, "sleep", lambda d: sleeps.append(d)), \
             redirect_stdout(io.StringIO()):
            ok = telegram.send_alert(TOKEN, "1", "hi")
        self.assertTrue(ok)
        self.assertEqual(sleeps, [1.0])


class TestSendDocument(unittest.TestCase):

    def test_failure_is_swallowed(self):
        def boom(*a, **k):
            raise telegram.requests.Timeout(f"url /bot{TOKEN}/sendDocument timed out")

        buf = io.StringIO()
        with patch.object(telegram.requests, "post", side_effect=boom), redirect_stdout(buf):
            ok = telegram.send_document(TOKEN, "1", b"x", "f.xlsx")
        self.assertFalse(ok)
        self.assertNotIn(TOKEN, buf.getvalue())

    def test_http_error_logs_redacted_body(self):
        class R:
            status_code = 400
            text = f"rejected {TOKEN}"

        buf = io.StringIO()
        with patch.object(telegram.requests, "post", return_value=R()), redirect_stdout(buf):
            ok = telegram.send_document(TOKEN, "1", b"x", "f.xlsx")
        out = buf.getvalue()
        self.assertFalse(ok)
        self.assertNotIn(TOKEN, out)
        self.assertIn("***", out)


if __name__ == "__main__":
    unittest.main()
