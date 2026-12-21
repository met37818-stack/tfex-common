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
import secrets
import time
from typing import Optional

import requests

from .turso import redact

DEFAULT_TIMEOUT = 25
TELEGRAM_MAX_CHARS = 4096

# Strict non-backtracking pattern for Telegram-supported HTML tags only.
# Avoids quadratic ReDoS from overlapping `\s+[^>]+` and prevents matching prose like `a < b and c > d`.
_TAG_PATTERN = re.compile(
    r"</(?:b|i|code|pre|a)>|<(?:b|i|code|pre)>|<a\s+href=\"https?://[^\"<>]+\">|<a\s+href='https?://[^'<>]+'>",
    re.IGNORECASE,
)
_TAG_NAME_RE = re.compile(
    r"<(/?)(b|i|code|pre|a)(?:\s+href=(?:\"https?://[^\"<>]+\"|'https?://[^'<>]+'))?>",
    re.IGNORECASE,
)
_INVALID_TOKEN_CHARS = re.compile(r"[\s/?#]")


def _sanitize_truncated_html(text: str, max_len: int) -> str:
    """Drop dangling tags/entities and close open Telegram HTML tags within max_len."""
    if max_len <= 0:
        return ""
    cut = text[:max_len]
    cut = re.sub(r"<[^>]*$", "", cut)
    cut = re.sub(r"&[a-zA-Z0-9#]{0,12}$", "", cut)
    open_tags = []
    for m in _TAG_NAME_RE.finditer(cut):
        is_close, tag = m.group(1), m.group(2).lower()
        if not is_close:
            open_tags.append(tag)
        elif open_tags and open_tags[-1] == tag:
            open_tags.pop()
    closing = "".join(f"</{t}>" for t in reversed(open_tags))
    if len(cut) + len(closing) <= max_len:
        return cut + closing
    # Trim further so closing tags fit cleanly without stripping valid text.
    trim = max(0, max_len - len(closing))
    if trim > 0:
        sub_cut = re.sub(r"<[^>]*$", "", cut[:trim])
        sub_cut = re.sub(r"&[a-zA-Z0-9#]{0,12}$", "", sub_cut)
        open_tags = []
        for m in _TAG_NAME_RE.finditer(sub_cut):
            is_close, tag = m.group(1), m.group(2).lower()
            if not is_close:
                open_tags.append(tag)
            elif open_tags and open_tags[-1] == tag:
                open_tags.pop()
        sub_closing = "".join(f"</{t}>" for t in reversed(open_tags))
        if len(sub_cut) + len(sub_closing) <= max_len:
            return sub_cut + sub_closing
    plain = re.sub(r"</?(?:b|i|code|pre|a)(?:\s+href=(?:\"[^\"]*\"|'[^']*'))?>", "", cut, flags=re.IGNORECASE)
    return plain[:max_len]


def _truncate_html(text: str, limit: int = TELEGRAM_MAX_CHARS) -> str:
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    if limit == 1:
        return "…"
    cut = _sanitize_truncated_html(text, limit - 1)
    return cut + "…"


def _parse_retry_after(value, cap: float = 5.0) -> Optional[float]:
    if value is None:
        return None
    cleaned = str(value).strip()
    try:
        delay = float(cleaned)
    except ValueError:
        return None
    if delay != delay or delay < 0 or delay == float("inf"):
        return None
    return min(delay, cap)


def escape_html(text: str) -> str:
    """
    Escape text for Telegram's HTML parse mode while keeping the supported tags.

    Supported tags are tokenised first using a collision-free nonce, then stray &, < and >
    are escaped, then the tokens are restored — so `<code>a < b</code>` still renders as code.
    """
    if text is None:
        return ""
    nonce = secrets.token_hex(8)
    placeholder = {}

    def _keep(match):
        token = f"__TG_{nonce}_{len(placeholder)}__"
        placeholder[token] = match.group(0)
        return token

    tokenized = _TAG_PATTERN.sub(_keep, str(text))
    tokenized = re.sub(r"&(?!amp;|lt;|gt;|quot;|apos;)", "&amp;", tokenized)
    tokenized = tokenized.replace("<", "&lt;").replace(">", "&gt;")
    for token, original in placeholder.items():
        tokenized = tokenized.replace(token, original)
    return tokenized


def _api(bot_token: str, method: str) -> str:
    token = str(bot_token or "").strip()
    if not token or _INVALID_TOKEN_CHARS.search(token):
        raise ValueError("Invalid Telegram bot token format")
    return f"https://api.telegram.org/bot{token}/{method}"


def send_alert(bot_token: str, chat_id: str, message_html: str,
               timeout: int = DEFAULT_TIMEOUT,
               escape: bool = False,
               max_attempts: int = 2) -> bool:
    """
    Send an HTML message. Returns True on success, False on any failure.

    `escape=True` runs the text through escape_html() first; leave it False when the
    caller already produced trusted HTML (all current callers do).
    """
    token = str(bot_token or "").strip()
    chat = str(chat_id or "").strip()
    if not token or not chat:
        print("[TELEGRAM] Missing bot token or chat id — dispatch skipped.")
        return False
    try:
        endpoint = _api(token, "sendMessage")
    except ValueError:
        print("[TELEGRAM] Invalid bot token format — dispatch skipped.")
        return False

    text = escape_html(message_html) if escape else str(message_html)
    text = _truncate_html(text, TELEGRAM_MAX_CHARS)
    payload = {
        "chat_id": chat,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    attempts = max(1, max_attempts)
    for attempt in range(1, attempts + 1):
        try:
            resp = requests.post(endpoint, json=payload, timeout=timeout)
        except Exception as exc:  # never log the raw message: it contains the URL + token
            print(f"[TELEGRAM] sendMessage raised {type(exc).__name__} (URL/token redacted)")
            if attempt < attempts:
                time.sleep(min(2.0 ** (attempt - 1), 5.0))
                continue
            return False

        if resp.status_code == 200:
            print("[TELEGRAM] Message delivered successfully.")
            return True
        if (resp.status_code == 429 or resp.status_code >= 500) and attempt < attempts:
            retry_after = getattr(resp, "headers", {}).get("Retry-After") if hasattr(resp, "headers") else None
            delay = _parse_retry_after(retry_after, cap=5.0)
            time.sleep(delay if delay is not None else 1.0)
            continue

        print(f"[TELEGRAM] sendMessage failed ({resp.status_code}): "
              f"{redact(resp.text, token)[:200]}")
        return False
    return False


TELEGRAM_CAPTION_LIMIT = 1024


def send_document(bot_token: str, chat_id: str, file_bytes: bytes, filename: str,
                  caption: Optional[str] = None,
                  content_type: str = "application/vnd.openxmlformats-officedocument."
                                      "spreadsheetml.sheet",
                  timeout: int = DEFAULT_TIMEOUT,
                  escape: bool = False,
                  max_attempts: int = 2) -> bool:
    """Send a file attachment (e.g. the Settrade multiple-order .xlsx)."""
    token = str(bot_token or "").strip()
    chat = str(chat_id or "").strip()
    if not token or not chat:
        print("[TELEGRAM] Missing bot token or chat id — document skipped.")
        return False
    try:
        endpoint = _api(token, "sendDocument")
    except ValueError:
        print("[TELEGRAM] Invalid bot token format — document skipped.")
        return False

    data = {"chat_id": chat}
    if caption:
        cap = escape_html(caption) if escape else str(caption)
        data["caption"] = _truncate_html(cap, TELEGRAM_CAPTION_LIMIT)
        data["parse_mode"] = "HTML"
    files = {"document": (filename, file_bytes, content_type)}
    attempts = max(1, max_attempts)
    for attempt in range(1, attempts + 1):
        try:
            resp = requests.post(endpoint, data=data, files=files, timeout=timeout)
        except Exception as exc:
            print(f"[TELEGRAM] sendDocument raised {type(exc).__name__} (URL/token redacted)")
            if attempt < attempts:
                time.sleep(min(2.0 ** (attempt - 1), 5.0))
                continue
            return False

        if resp.status_code == 200:
            print(f"[TELEGRAM] Document '{filename}' delivered successfully.")
            return True
        if (resp.status_code == 429 or resp.status_code >= 500) and attempt < attempts:
            retry_after = getattr(resp, "headers", {}).get("Retry-After") if hasattr(resp, "headers") else None
            delay = _parse_retry_after(retry_after, cap=5.0)
            time.sleep(delay if delay is not None else 1.0)
            continue

        print(f"[TELEGRAM] sendDocument failed ({resp.status_code}): "
              f"{redact(resp.text, token)[:200]}")
        return False
    return False
