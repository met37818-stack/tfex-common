"""Turso (libSQL) v2 HTTP pipeline client with retry/backoff.

Replaces four near-identical copies that all shared the same weaknesses:
  * `data["results"][0]` raised IndexError on an unusual envelope;
  * a single transient 5xx killed the whole job;
  * error messages were truncated nowhere (a 50 KB HTML error page in a log).

SQL errors are deterministic and are never retried; network errors and HTTP 429/5xx
are retried with exponential backoff, honouring Retry-After up to a cap.
"""
import atexit
import base64
import datetime
from decimal import Decimal
from email.utils import parsedate_to_datetime
import math
import numbers
import threading
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

import requests

DEFAULT_TIMEOUT = 25
DEFAULT_MAX_ATTEMPTS = 3
RETRY_AFTER_CAP = 30.0
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})

_turso_thread_local = threading.local()
_sessions_lock = threading.Lock()
_all_sessions: List[requests.Session] = []
_orig_requests_post = requests.post


def _get_turso_session() -> requests.Session:
    """Return a thread-local requests.Session with a dedicated HTTPAdapter."""
    session = getattr(_turso_thread_local, "session", None)
    if session is None:
        session = requests.Session()
        adapter = requests.adapters.HTTPAdapter(pool_connections=4, pool_maxsize=4)
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        _turso_thread_local.session = session
        with _sessions_lock:
            _all_sessions.append(session)
    return session


def close_turso_session() -> None:
    """Close the current thread's pooled Turso session, if any."""
    session = getattr(_turso_thread_local, "session", None)
    if session is not None:
        _turso_thread_local.session = None
        with _sessions_lock:
            if session in _all_sessions:
                _all_sessions.remove(session)
        try:
            session.close()
        except Exception:
            pass


def _close_all_turso_sessions() -> None:
    with _sessions_lock:
        sessions = list(_all_sessions)
        _all_sessions.clear()
    for s in sessions:
        try:
            s.close()
        except Exception:
            pass


atexit.register(_close_all_turso_sessions)


def _post_turso(pipeline_url: str, headers: Dict[str, str], json_body: Dict[str, Any], timeout: int):
    """POST via pooled session unless requests.post was monkeypatched in tests."""
    if requests.post is not _orig_requests_post:
        return requests.post(pipeline_url, headers=headers, json=json_body, timeout=timeout)
    return _get_turso_session().post(pipeline_url, headers=headers, json=json_body, timeout=timeout)


def normalize_url(raw_url: str, path: str = "/v2/pipeline", allow_insecure_http: bool = False) -> str:
    """Turn a libsql:// or https:// Turso URL into the HTTP pipeline endpoint."""
    if raw_url is None:
        raise ValueError("Empty Turso URL")
    url = str(raw_url).strip()
    if not url:
        raise ValueError("Empty Turso URL")
    if url.startswith("libsql://"):
        url = "https://" + url[len("libsql://"):]
    elif not url.startswith(("http://", "https://")):
        # A bare host (e.g. "db.turso.io") appears in a few callers.
        url = "https://" + url

    parts = urlsplit(url)
    if not parts.hostname:
        raise ValueError(f"Invalid Turso URL (missing host): {redact(url, None)[:80]}")
    if parts.query or parts.fragment:
        raise ValueError("Turso URL must not contain query parameters or fragments")
    if parts.scheme == "http" and not allow_insecure_http and parts.hostname not in _LOOPBACK_HOSTS:
        raise ValueError(
            "Insecure http:// Turso URL is not allowed for non-loopback hosts; use libsql:// or https://"
        )
    cleaned = url.rstrip("/")
    if cleaned.endswith(path):
        return cleaned
    return cleaned + path


def _url_host(pipeline_url: str) -> str:
    try:
        return urlsplit(str(pipeline_url)).hostname or ""
    except Exception:
        return ""


def redact(text: str, token: Optional[str], extra_url: Optional[str] = None) -> str:
    """Replace a live bearer token (and optional URL host) before text reaches a log."""
    if not text:
        return ""
    out = str(text)
    if token:
        stripped = str(token).strip()
        if stripped:
            out = out.replace(stripped, "***")
    if extra_url:
        cleaned_url = str(extra_url).strip()
        if cleaned_url:
            out = out.replace(cleaned_url, "<turso-url>")
        host = _url_host(cleaned_url)
        if host and host not in _LOOPBACK_HOSTS and len(host) >= 6:
            out = out.replace(host, "<turso-host>")
    return out


def to_arg(val) -> Dict[str, Any]:
    """Encode a Python value as a Turso argument object (NaN/inf become NULL)."""
    if val is None:
        return {"type": "null"}
    if hasattr(val, "item") and getattr(type(val), "__module__", "").startswith("numpy"):
        val = val.item()
    if isinstance(val, bool):
        return {"type": "integer", "value": str(int(val))}
    if isinstance(val, numbers.Integral):
        return {"type": "integer", "value": str(int(val))}
    if isinstance(val, (bytes, bytearray)):
        return {"type": "blob", "base64": base64.b64encode(bytes(val)).decode("ascii")}
    if isinstance(val, Decimal):
        if not val.is_finite():
            return {"type": "null"}
        return {"type": "float", "value": float(val)}
    if isinstance(val, numbers.Real):
        fval = float(val)
        if not math.isfinite(fval):
            return {"type": "null"}
        return {"type": "float", "value": fval}
    return {"type": "text", "value": str(val)}


def parse_result(result_item: Dict[str, Any]) -> Tuple[List[str], List[List[Any]]]:
    """Parse a single `results[]` entry into (columns, rows)."""
    payload = (result_item.get("response") or {}).get("result") or {}
    cols = [c.get("name") for c in payload.get("cols", [])]
    rows: List[List[Any]] = []
    for raw_row in payload.get("rows", []):
        row: List[Any] = []
        for cell in raw_row:
            ctype = cell.get("type")
            cval = cell.get("value")
            if ctype == "null":
                row.append(None)
            elif ctype == "blob":
                b64 = cell.get("base64")
                row.append(base64.b64decode(b64) if b64 is not None else None)
            elif cval is None:
                row.append(None)
            elif ctype == "integer":
                row.append(int(cval))
            elif ctype == "float":
                row.append(float(cval))
            else:
                row.append(cval)
        rows.append(row)
    return cols, rows


def _extract_error_message(item: Dict[str, Any]) -> str:
    err = item.get("error")
    if isinstance(err, dict):
        return str(err.get("message") or "Unknown statement error")
    if err:
        return str(err)
    return "Unknown statement error"


def _retry_delay(attempt: int, retry_after: Optional[str]) -> float:
    if retry_after:
        cleaned = str(retry_after).strip()
        try:
            numeric = float(cleaned)
        except ValueError:
            numeric = None
        if numeric is not None and math.isfinite(numeric):
            return max(0.0, min(numeric, RETRY_AFTER_CAP))
        try:
            dt = parsedate_to_datetime(cleaned)
        except (TypeError, ValueError, OverflowError):
            dt = None
        if dt is not None:
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=datetime.timezone.utc)
            delta = (dt - datetime.datetime.now(datetime.timezone.utc)).total_seconds()
            return max(0.0, min(delta, RETRY_AFTER_CAP))
    return min(2.0 ** (attempt - 1), 8.0)


def execute_sql(pipeline_url: str, auth_token: str, sql: str, args: Optional[List[Any]] = None,
                max_attempts: int = DEFAULT_MAX_ATTEMPTS,
                timeout: int = DEFAULT_TIMEOUT,
                retry_on_read_timeout: bool = True) -> Tuple[List[str], List[List[Any]]]:
    """
    Execute one statement through the Turso v2 pipeline.

    Returns (columns, rows). Raises RuntimeError for SQL errors and unexpected
    envelopes, and re-raises the last transport error when every attempt fails.
    """
    if max_attempts <= 0:
        raise ValueError(f"max_attempts must be positive, got {max_attempts}")
    if not pipeline_url:
        raise ValueError("Turso pipeline_url is required")
    token = str(auth_token or "").strip()
    if not token:
        raise ValueError("Turso auth_token is required")
    if not sql or not str(sql).strip():
        raise ValueError("Empty SQL statement")

    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    payload = {
        "requests": [
            {"type": "execute", "stmt": {"sql": str(sql).strip(),
                                         "args": [to_arg(a) for a in (args or [])]}},
            {"type": "close"},
        ]
    }

    last_exc: Optional[Exception] = None
    for attempt in range(1, max_attempts + 1):
        delay = min(2.0 ** (attempt - 1), 8.0)
        try:
            resp = _post_turso(pipeline_url, headers=headers, json_body=payload, timeout=timeout)
        except requests.ReadTimeout as exc:
            if not retry_on_read_timeout:
                raise
            last_exc = exc
        except requests.RequestException as exc:
            last_exc = exc
        else:
            if resp.status_code == 429 or resp.status_code >= 500:
                last_exc = RuntimeError(
                    f"Turso query failed (HTTP {resp.status_code}): "
                    f"{redact(resp.text, token, pipeline_url)[:200]}")
                delay = _retry_delay(attempt, resp.headers.get("Retry-After"))
            elif resp.status_code != 200:
                raise RuntimeError(
                    f"Turso query failed (HTTP {resp.status_code}): "
                    f"{redact(resp.text, token, pipeline_url)[:200]}")
            else:
                try:
                    data = resp.json()
                except ValueError:
                    last_exc = RuntimeError(
                        f"Turso returned invalid JSON (HTTP {resp.status_code}): "
                        f"{redact(resp.text, token, pipeline_url)[:200]}")
                else:
                    if not isinstance(data, dict):
                        raise RuntimeError(
                            f"Turso returned unexpected JSON payload type {type(data).__name__}: "
                            f"{redact(str(data), token, pipeline_url)[:200]}")
                    results = data.get("results")
                    if not isinstance(results, list) or not results:
                        raise RuntimeError(
                            "Turso returned no results envelope "
                            f"(payload keys: {sorted(data.keys())})")
                    item = results[0]
                    if not isinstance(item, dict):
                        raise RuntimeError("Turso returned malformed result entry")
                    if item.get("type") == "error":
                        raise RuntimeError(
                            f"Turso SQL execution error: "
                            f"{redact(_extract_error_message(item), token, pipeline_url)[:200]}")
                    return parse_result(item)

        if attempt >= max_attempts:
            break
        print(f"[TURSO] {type(last_exc).__name__} on attempt {attempt}/{max_attempts}: "
              f"{redact(str(last_exc), token, pipeline_url)[:120]} — retry in {delay:.0f}s")
        time.sleep(delay)

    if last_exc is not None:
        raise last_exc
    raise RuntimeError("Turso request failed without a captured error")


def execute_pipeline(pipeline_url: str, auth_token: str,
                     requests_list: Optional[List[Dict[str, Any]]] = None,
                     payload: Optional[Dict[str, Any]] = None,
                     max_attempts: int = DEFAULT_MAX_ATTEMPTS,
                     timeout: int = DEFAULT_TIMEOUT,
                     retry_on_read_timeout: bool = True) -> List[Dict[str, Any]]:
    """
    POST a v2 pipeline payload (one or more statements) and return the raw `results`.
    """
    if max_attempts <= 0:
        raise ValueError(f"max_attempts must be positive, got {max_attempts}")
    if payload is not None:
        body = dict(payload)
    elif requests_list is not None:
        body = {"requests": requests_list}
    else:
        raise ValueError("execute_pipeline() needs requests_list or payload")

    reqs = body.get("requests")
    if not isinstance(reqs, list) or not reqs:
        raise ValueError("pipeline payload needs a non-empty 'requests' list")
    if not pipeline_url:
        raise ValueError("Turso pipeline_url is required")
    token = str(auth_token or "").strip()
    if not token:
        raise ValueError("Turso auth_token is required")

    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }

    last_exc: Optional[Exception] = None
    for attempt in range(1, max_attempts + 1):
        delay = min(2.0 ** (attempt - 1), 8.0)
        try:
            resp = _post_turso(pipeline_url, headers=headers, json_body=body, timeout=timeout)
        except requests.ReadTimeout as exc:
            if not retry_on_read_timeout:
                raise
            last_exc = exc
        except requests.RequestException as exc:
            last_exc = exc
        else:
            if resp.status_code == 429 or resp.status_code >= 500:
                last_exc = RuntimeError(
                    f"Turso pipeline failed (HTTP {resp.status_code}): "
                    f"{redact(resp.text, token, pipeline_url)[:200]}")
                delay = _retry_delay(attempt, resp.headers.get("Retry-After"))
            elif resp.status_code != 200:
                raise RuntimeError(
                    f"Turso pipeline failed (HTTP {resp.status_code}): "
                    f"{redact(resp.text, token, pipeline_url)[:200]}")
            else:
                try:
                    data = resp.json()
                except ValueError:
                    last_exc = RuntimeError(
                        f"Turso pipeline returned invalid JSON (HTTP {resp.status_code}): "
                        f"{redact(resp.text, token, pipeline_url)[:200]}")
                else:
                    if not isinstance(data, dict):
                        raise RuntimeError(
                            f"Turso pipeline returned unexpected JSON payload type "
                            f"{type(data).__name__}: {redact(str(data), token, pipeline_url)[:200]}")
                    results = data.get("results")
                    if not isinstance(results, list) or not results:
                        raise RuntimeError(
                            "Turso pipeline returned no results "
                            f"(payload keys: {sorted(data.keys())})")
                    errors = [
                        _extract_error_message(item)
                        for item in results
                        if isinstance(item, dict) and item.get("type") == "error"
                    ]
                    if errors:
                        raise RuntimeError(
                            f"Turso SQL execution error ({len(errors)} statement(s)): "
                            f"{redact(errors[0], token, pipeline_url)[:200]}")
                    return results

        if attempt >= max_attempts:
            break
        print(f"[TURSO] {type(last_exc).__name__} on attempt {attempt}/{max_attempts}: "
              f"{redact(str(last_exc), token, pipeline_url)[:120]} — retry in {delay:.0f}s")
        time.sleep(delay)

    if last_exc is not None:
        raise last_exc
    raise RuntimeError("Turso pipeline request failed without a captured error")
