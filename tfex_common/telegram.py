"""Telegram dispatch with token-safe logging.

The bot token lives in the request URL, and `requests` embeds the full URL in
ConnectionError/Timeout messages. Logging `{e}` — which all four repositories did —
therefore writes the token into CI logs, and two of those repositories are public.

Rules enforced here:
  * never log a raw exception message from requests;
  * never log the request URL;
  * return False instead of raising, so a Telegram outage does not abort a job that
    has already written its results to the database.
"""
import re
import time
from typing import Optional

import requests

from .turso import redact

DEFAULT_TIMEOUT = 25
TELEGRAM_MAX_CHARS = 4096

_TAG_PATTERN = r"</?(?:b|i|code|pre|a)(?:\s+[^>]+)?>"


def _truncate_html(text: str, limit: int = TELEGRAM_MAX_CHARS) -> str:
    if len(text) <= limit:
        return text
    cut = text[: max(0, limit - 1)]
    cut = re.sub(r"<[^>]*$", "", cut)
    open_tags = []
    for m in re.finditer(r"<(/?)(b|i|code|pre|a)(?:\s+[^>]*)?>", cut, re.IGNORECASE):
        is_close, tag = m.group(1), m.group(2).lower()
        if not is_close:
            open_tags.append(tag)
        elif open_tags and open_tags[-1] == tag:
            open_tags.pop()
    closing = "".join(f"</{t}>" for t in reversed(open_tags))
    if len(cut) + len(closing) + 1 <= limit:
        return cut + "…" + closing
    plain = re.sub(r"<[^>]+>", "", cut)
    return plain[: max(0, limit - 1)] + "…"


def escape_html(text: str) -> str:
    """
    Escape text for Telegram's HTML parse mode while keeping the supported tags.

    Supported tags are tokenised first, then stray &, < and > are escaped, then the
    tokens are restored — so `<code>a < b</code>` still renders as code with `a < b`.
    """
    if text is None:
        return ""
    placeholder = {}

    def _keep(match):
        token = f"___TG_TAG_{len(placeholder)}___"
        placeholder[token] = match.group(0)
        return token

    tokenized = re.sub(_TAG_PATTERN, _keep, str(text), flags=re.IGNORECASE)
    tokenized = re.sub(r"&(?!amp;|lt;|gt;|quot;|apos;)", "&amp;", tokenized)
    tokenized = tokenized.replace("<", "&lt;").replace(">", "&gt;")
    for token, original in placeholder.items():
        tokenized = tokenized.replace(token, original)
    return tokenized


def _api(bot_token: str, method: str) -> str:
    return f"https://api.telegram.org/bot{bot_token}/{method}"


def send_alert(bot_token: str, chat_id: str, message_html: str,
               timeout: int = DEFAULT_TIMEOUT,
               escape: bool = False,
               max_attempts: int = 2) -> bool:
    """
    Send an HTML message. Returns True on success, False on any failure.

    `escape=True` runs the text through escape_html() first; leave it False when the
    caller already produced trusted HTML (all current callers do).
    """
    if not bot_token or not chat_id:
        print("[TELEGRAM] Missing bot token or chat id — dispatch skipped.")
        return False

    text = escape_html(message_html) if escape else str(message_html)
    text = _truncate_html(text, TELEGRAM_MAX_CHARS)
    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    attempts = max(1, max_attempts)
    for attempt in range(1, attempts + 1):
        try:
            resp = requests.post(_api(bot_token, "sendMessage"), json=payload, timeout=timeout)
        except Exception as exc:  # never log the raw message: it contains the URL + token
            print(f"[TELEGRAM] sendMessage raised {type(exc).__name__} (URL/token redacted)")
            return False

        if resp.status_code == 200:
            print("[TELEGRAM] Message delivered successfully.")
            return True
        if (resp.status_code == 429 or resp.status_code >= 500) and attempt < attempts:
            retry_after = getattr(resp, "headers", {}).get("Retry-After") if hasattr(resp, "headers") else None
            delay = 1.0
            if retry_after and str(retry_after).strip().replace(".", "", 1).isdigit():
                delay = min(float(str(retry_after).strip()), 5.0)
            time.sleep(delay)
            continue

        print(f"[TELEGRAM] sendMessage failed ({resp.status_code}): "
              f"{redact(resp.text, bot_token)[:200]}")
        return False
    return False


def send_document(bot_token: str, chat_id: str, file_bytes: bytes, filename: str,
                  caption: Optional[str] = None,
                  content_type: str = "application/vnd.openxmlformats-officedocument."
                                      "spreadsheetml.sheet",
                  timeout: int = DEFAULT_TIMEOUT) -> bool:
    """Send a file attachment (e.g. the Settrade multiple-order .xlsx)."""
    if not bot_token or not chat_id:
        print("[TELEGRAM] Missing bot token or chat id — document skipped.")
        return False

    data = {"chat_id": chat_id}
    if caption:
        data["caption"] = caption
        data["parse_mode"] = "HTML"
    files = {"document": (filename, file_bytes, content_type)}
    try:
        resp = requests.post(_api(bot_token, "sendDocument"), data=data, files=files,
                             timeout=timeout)
    except Exception as exc:
        print(f"[TELEGRAM] sendDocument raised {type(exc).__name__} (URL/token redacted)")
        return False

    if resp.status_code != 200:
        print(f"[TELEGRAM] sendDocument failed ({resp.status_code}): "
              f"{redact(resp.text, bot_token)[:200]}")
        return False
    print(f"[TELEGRAM] Document '{filename}' delivered successfully.")
    return True
