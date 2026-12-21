"""Turso client: retry semantics, envelope handling, argument encoding."""
import unittest
from unittest.mock import patch

from tfex_common import turso


class _Resp:
    def __init__(self, status_code=200, body=None, headers=None, text=""):
        self.status_code = status_code
        self._body = body or {}
        self.headers = headers or {}
        self.text = text

    def json(self):
        return self._body


OK_BODY = {
    "results": [{
        "type": "ok",
        "response": {"result": {
            "cols": [{"name": "x"}, {"name": "y"}],
            "rows": [[{"type": "integer", "value": "7"},
                      {"type": "text", "value": "hello"}]],
        }},
    }]
}


class TestUrlAndEncoding(unittest.TestCase):

    def test_normalize_libsql(self):
        self.assertEqual(turso.normalize_url("libsql://db.turso.io"),
                         "https://db.turso.io/v2/pipeline")
        self.assertEqual(turso.normalize_url("https://db.turso.io/"),
                         "https://db.turso.io/v2/pipeline")
        self.assertEqual(turso.normalize_url("https://db.turso.io/v2/pipeline"),
                         "https://db.turso.io/v2/pipeline")

    def test_to_arg_types(self):
        self.assertEqual(turso.to_arg(None), {"type": "null"})
        self.assertEqual(turso.to_arg(True), {"type": "integer", "value": "1"})
        self.assertEqual(turso.to_arg(5), {"type": "integer", "value": "5"})
        self.assertEqual(turso.to_arg(1.5), {"type": "float", "value": 1.5})
        self.assertEqual(turso.to_arg("x"), {"type": "text", "value": "x"})
        self.assertEqual(turso.to_arg(float("nan")), {"type": "null"})
        self.assertEqual(turso.to_arg(float("inf")), {"type": "null"})

    def test_to_arg_numpy_like_and_numbers_scalars(self):
        class _FakeNumpyScalar:
            __module__ = "numpy"

            def __init__(self, v):
                self._v = v

            def item(self):
                return self._v

        self.assertEqual(turso.to_arg(_FakeNumpyScalar(True)), {"type": "integer", "value": "1"})
        self.assertEqual(turso.to_arg(_FakeNumpyScalar(42)), {"type": "integer", "value": "42"})
        self.assertEqual(turso.to_arg(_FakeNumpyScalar(3.25)), {"type": "float", "value": 3.25})
        self.assertEqual(turso.to_arg(_FakeNumpyScalar(float("nan"))), {"type": "null"})


class TestExecute(unittest.TestCase):

    def test_success(self):
        with patch.object(turso.requests, "post", return_value=_Resp(body=OK_BODY)):
            cols, rows = turso.execute_sql("http://x", "t", "SELECT 1")
        self.assertEqual(cols, ["x", "y"])
        self.assertEqual(rows, [[7, "hello"]])

    def test_empty_envelope_raises_clear_error(self):
        with patch.object(turso.requests, "post", return_value=_Resp(body={"foo": 1})):
            with self.assertRaises(RuntimeError) as ctx:
                turso.execute_sql("http://x", "t", "SELECT 1")
        self.assertIn("no results envelope", str(ctx.exception))

    def test_retries_transient_5xx_then_succeeds(self):
        seq = [_Resp(503, text="unavailable"), _Resp(502, text="bad gateway"),
               _Resp(body=OK_BODY)]
        with patch.object(turso.requests, "post", side_effect=seq), \
             patch.object(turso.time, "sleep", lambda *_: None):
            cols, rows = turso.execute_sql("http://x", "t", "SELECT 1")
        self.assertEqual(rows, [[7, "hello"]])

    def test_gives_up_after_max_attempts(self):
        with patch.object(turso.requests, "post", return_value=_Resp(500, text="boom")), \
             patch.object(turso.time, "sleep", lambda *_: None):
            with self.assertRaises(RuntimeError):
                turso.execute_sql("http://x", "t", "SELECT 1", max_attempts=2)

    def test_sql_error_is_not_retried(self):
        calls = {"n": 0}
        err = _Resp(body={"results": [{"type": "error", "error": "no such table"}]})

        def fake_post(*a, **k):
            calls["n"] += 1
            return err

        with patch.object(turso.requests, "post", side_effect=fake_post):
            with self.assertRaises(RuntimeError):
                turso.execute_sql("http://x", "t", "SELECT 1")
        self.assertEqual(calls["n"], 1)

    def test_4xx_is_not_retried(self):
        calls = {"n": 0}

        def fake_post(*a, **k):
            calls["n"] += 1
            return _Resp(400, text="bad request")

        with patch.object(turso.requests, "post", side_effect=fake_post):
            with self.assertRaises(RuntimeError):
                turso.execute_sql("http://x", "t", "SELECT 1")
        self.assertEqual(calls["n"], 1)

    def test_retry_after_is_honoured(self):
        delays = []
        seq = [_Resp(429, headers={"Retry-After": "7"}, text="slow down"), _Resp(body=OK_BODY)]
        with patch.object(turso.requests, "post", side_effect=seq), \
             patch.object(turso.time, "sleep", lambda d: delays.append(d)):
            turso.execute_sql("http://x", "t", "SELECT 1")
        self.assertEqual(delays, [7.0])

    def test_network_error_retried(self):
        seq = [turso.requests.ConnectionError("boom"), _Resp(body=OK_BODY)]
        with patch.object(turso.requests, "post", side_effect=seq), \
             patch.object(turso.time, "sleep", lambda *_: None):
            cols, rows = turso.execute_sql("http://x", "t", "SELECT 1")
        self.assertEqual(cols, ["x", "y"])

    def test_token_is_redacted_in_execute_sql(self):
        import contextlib
        import io

        secret = "SECRET_TURSO_TOKEN_XYZ"
        # 5xx retry log + final exception
        seq = [_Resp(500, text=f"bad {secret}"), _Resp(400, text=f"reject {secret}")]
        buf = io.StringIO()
        with patch.object(turso.requests, "post", side_effect=seq), \
             patch.object(turso.time, "sleep", lambda *_: None), \
             contextlib.redirect_stdout(buf):
            with self.assertRaises(RuntimeError) as ctx:
                turso.execute_sql("http://x", secret, "SELECT 1", max_attempts=2)
        self.assertNotIn(secret, str(ctx.exception))
        self.assertNotIn(secret, buf.getvalue())
        self.assertIn("***", str(ctx.exception))

        # SQL error
        err = _Resp(body={"results": [{"type": "error", "error": f"err {secret}"}]})
        with patch.object(turso.requests, "post", return_value=err):
            with self.assertRaises(RuntimeError) as ctx2:
                turso.execute_sql("http://x", secret, "SELECT 1")
        self.assertNotIn(secret, str(ctx2.exception))
        self.assertIn("***", str(ctx2.exception))

    def test_invalid_json_200_and_non_dict_payload(self):
        class _BadJsonResp(_Resp):
            def json(self):
                raise ValueError("Expecting value")

        secret = "SECRET_JSON_TOKEN"
        with patch.object(turso.requests, "post", return_value=_BadJsonResp(200, text=f"<html>{secret}</html>")), \
             patch.object(turso.time, "sleep", lambda *_: None):
            with self.assertRaises(RuntimeError) as ctx:
                turso.execute_sql("http://x", secret, "SELECT 1", max_attempts=2)
        self.assertNotIn(secret, str(ctx.exception))
        self.assertIn("invalid JSON", str(ctx.exception))

        with patch.object(turso.requests, "post", return_value=_Resp(200, body=["not", "a", "dict"])):
            with self.assertRaises(RuntimeError) as ctx2:
                turso.execute_sql("http://x", secret, "SELECT 1")
        self.assertIn("unexpected JSON payload type", str(ctx2.exception))

        with patch.object(turso.requests, "post", return_value=_BadJsonResp(200, text=f"<html>{secret}</html>")), \
             patch.object(turso.time, "sleep", lambda *_: None):
            with self.assertRaises(RuntimeError) as ctx3:
                turso.execute_pipeline("http://x", secret, requests_list=[{"type": "close"}], max_attempts=2)
        self.assertNotIn(secret, str(ctx3.exception))
        self.assertIn("invalid JSON", str(ctx3.exception))

    def test_empty_sql_rejected(self):
        with self.assertRaises(ValueError):
            turso.execute_sql("http://x", "t", "   ")

    def test_empty_auth_token_rejected(self):
        with self.assertRaises(ValueError):
            turso.execute_sql("http://x", "   ", "SELECT 1")
        with self.assertRaises(ValueError):
            turso.execute_pipeline("http://x", "", requests_list=[{"type": "close"}])

    def test_normalize_url_rejects_insecure_http_and_bad_urls(self):
        with self.assertRaises(ValueError):
            turso.normalize_url("http://db.turso.io")
        with self.assertRaises(ValueError):
            turso.normalize_url("   ")
        with self.assertRaises(ValueError):
            turso.normalize_url("https://db.turso.io?foo=1")
        self.assertEqual(
            turso.normalize_url("http://db.turso.io", allow_insecure_http=True),
            "http://db.turso.io/v2/pipeline",
        )

    def test_to_arg_blob_and_decimal_and_parse_blob(self):
        import base64
        from decimal import Decimal

        self.assertEqual(
            turso.to_arg(b"hi"),
            {"type": "blob", "base64": base64.b64encode(b"hi").decode("ascii")},
        )
        self.assertEqual(turso.to_arg(Decimal("12.5")), {"type": "float", "value": 12.5})
        self.assertEqual(turso.to_arg(Decimal("NaN")), {"type": "null"})
        _, rows = turso.parse_result({
            "response": {"result": {
                "cols": [{"name": "b"}],
                "rows": [[{"type": "blob", "base64": base64.b64encode(b"ok").decode("ascii")}]],
            }}
        })
        self.assertEqual(rows, [[b"ok"]])

    def test_execute_sql_retry_on_read_timeout_false_and_host_redaction(self):
        calls = {"n": 0}

        def timeout_post(*a, **k):
            calls["n"] += 1
            raise turso.requests.ReadTimeout("timed out connecting to secret-db.turso.io")

        with patch.object(turso.requests, "post", side_effect=timeout_post):
            with self.assertRaises(turso.requests.ReadTimeout):
                turso.execute_sql("https://secret-db.turso.io/v2/pipeline", "tok", "SELECT 1",
                                  max_attempts=3, retry_on_read_timeout=False)
        self.assertEqual(calls["n"], 1)
        redacted = turso.redact("err https://secret-db.turso.io/v2/pipeline secret-db.turso.io", "tok",
                                extra_url="https://secret-db.turso.io/v2/pipeline")
        self.assertNotIn("secret-db.turso.io", redacted)

    def test_retry_delay_handles_unicode_and_negative_values(self):
        self.assertEqual(turso._retry_delay(2, "²"), 2.0)
        self.assertEqual(turso._retry_delay(1, "-5"), 0.0)
        self.assertEqual(turso._retry_delay(2, "nan"), 2.0)

    def test_thread_local_sessions_have_independent_adapters(self):
        import threading

        adapters = []

        def worker():
            s = turso._get_turso_session()
            adapters.append(s.get_adapter("https://example.com"))
            turso.close_turso_session()

        t1 = threading.Thread(target=worker)
        t2 = threading.Thread(target=worker)
        t1.start()
        t1.join()
        t2.start()
        t2.join()
        self.assertEqual(len(adapters), 2)
        self.assertIsNot(adapters[0], adapters[1])


class TestNormalizeBareHost(unittest.TestCase):
    def test_bare_host_gets_https(self):
        self.assertEqual(turso.normalize_url("db.turso.io"), "https://db.turso.io/v2/pipeline")

    def test_http_url_is_left_alone(self):
        self.assertEqual(turso.normalize_url("http://localhost:8080"),
                         "http://localhost:8080/v2/pipeline")


class TestExecutePipeline(unittest.TestCase):
    """Multi-statement batches (the CDC writer in tfex-intraday-collector)."""

    REQS = [{"type": "execute", "stmt": {"sql": "INSERT 1"}},
            {"type": "execute", "stmt": {"sql": "INSERT 2"}},
            {"type": "close"}]

    OK_BATCH = {"results": [{"type": "ok", "response": {"result": {"cols": [], "rows": []}}},
                            {"type": "ok", "response": {"result": {"cols": [], "rows": []}}}]}

    def test_accepts_requests_list(self):
        with patch.object(turso.requests, "post", return_value=_Resp(body=self.OK_BATCH)) as post:
            results = turso.execute_pipeline("http://x", "tok", requests_list=self.REQS)
        self.assertEqual(len(results), 2)
        self.assertEqual(post.call_args.kwargs["json"], {"requests": self.REQS})

    def test_accepts_payload_dict(self):
        payload = {"requests": self.REQS}
        with patch.object(turso.requests, "post", return_value=_Resp(body=self.OK_BATCH)) as post:
            turso.execute_pipeline("http://x", "tok", payload=payload)
        self.assertEqual(post.call_args.kwargs["json"], payload)

    def test_statement_error_raises_and_is_not_retried(self):
        calls = {"n": 0}
        body = {"results": [{"type": "error", "error": {"message": "UNIQUE constraint failed"}}]}

        def fake_post(*a, **k):
            calls["n"] += 1
            return _Resp(body=body)

        with patch.object(turso.requests, "post", side_effect=fake_post):
            with self.assertRaises(RuntimeError) as ctx:
                turso.execute_pipeline("http://x", "tok", requests_list=self.REQS)
        self.assertIn("UNIQUE constraint failed", str(ctx.exception))
        self.assertEqual(calls["n"], 1)

    def test_retries_5xx_then_succeeds(self):
        seq = [_Resp(503, text="unavailable"), _Resp(body=self.OK_BATCH)]
        with patch.object(turso.requests, "post", side_effect=seq), \
             patch.object(turso.time, "sleep", lambda *_: None):
            results = turso.execute_pipeline("http://x", "tok", requests_list=self.REQS)
        self.assertEqual(len(results), 2)

    def test_token_is_redacted_from_error_text(self):
        token = "secret-token-123"
        leaky = _Resp(400, text=f"bad request with Authorization: Bearer {token}")
        with patch.object(turso.requests, "post", return_value=leaky):
            with self.assertRaises(RuntimeError) as ctx:
                turso.execute_pipeline("http://x", token, requests_list=self.REQS)
        self.assertNotIn(token, str(ctx.exception))
        self.assertIn("***", str(ctx.exception))

    def test_missing_payload_is_rejected(self):
        with self.assertRaises(ValueError):
            turso.execute_pipeline("http://x", "tok")
        with self.assertRaises(ValueError):
            turso.execute_pipeline("http://x", "tok", requests_list=[])

    def test_empty_results_envelope_raises(self):
        with patch.object(turso.requests, "post", return_value=_Resp(body={"foo": 1})):
            with self.assertRaises(RuntimeError):
                turso.execute_pipeline("http://x", "tok", requests_list=self.REQS)

    def test_redact_helper(self):
        self.assertEqual(turso.redact("Bearer abc", "abc"), "Bearer ***")
        self.assertEqual(turso.redact("", "abc"), "")
        self.assertEqual(turso.redact("plain", None), "plain")

    def test_http_date_retry_after_and_invalid_max_attempts(self):
        import datetime
        from email.utils import format_datetime

        future = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=12)
        delay = turso._retry_delay(1, format_datetime(future, usegmt=True))
        self.assertGreater(delay, 9.0)
        self.assertLessEqual(delay, 12.5)

        past = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=10)
        self.assertEqual(turso._retry_delay(1, format_datetime(past, usegmt=True)), 0.0)

        # Invalid Retry-After falls back to exponential backoff
        self.assertEqual(turso._retry_delay(2, "not-a-date"), 2.0)

        for bad_attempts in (0, -1):
            with self.assertRaises(ValueError):
                turso.execute_sql("http://x", "t", "SELECT 1", max_attempts=bad_attempts)
            with self.assertRaises(ValueError):
                turso.execute_pipeline("http://x", "t", requests_list=self.REQS,
                                       max_attempts=bad_attempts)


if __name__ == "__main__":
    unittest.main()
