"""
Generic HTTP SMS gateway adapter, configured entirely by environment variables, so most
Tunisian operators/aggregators can be plugged in without code. Uses only the standard library.

The phone number and text are sent in the request BODY (never in the URL, which ends up in logs).

Environment variables (see .env.example):
  SMS_HTTP_URL            https://... endpoint (HTTPS required outside DEBUG)
  SMS_HTTP_FORMAT         json (default) or form
  SMS_HTTP_AUTH_HEADER    header name, e.g. Authorization            (optional)
  SMS_HTTP_AUTH_VALUE     header value, e.g. "Bearer <token>"        (optional, secret)
  SMS_HTTP_FIELD_TO       body field for the number     (default "to")
  SMS_HTTP_FIELD_TEXT     body field for the text       (default "text")
  SMS_HTTP_FIELD_SENDER   body field for the sender id  (default "from"; empty = not sent)
  SMS_SENDER_ID           sender name/number approved by the operator
  SMS_HTTP_FIELD_REF      body field for our idempotency key (default "reference"; empty = not sent)
  SMS_HTTP_TO_FORMAT      e164 (+21622123456, default), intl (21622123456) or national (22123456)
  SMS_HTTP_RESPONSE_ID    dotted path of the message id in a JSON response (default "message_id")
  SMS_HTTP_TIMEOUT        seconds (default 15)
"""

from __future__ import annotations

import json
import socket
import urllib.error
import urllib.parse
import urllib.request

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from messaging.channels.base import BaseChannel, Outcome, SendResult


def _format_number(e164: str, style: str) -> str:
    if style == "intl":
        return e164.lstrip("+")
    if style == "national":
        return e164[4:]
    return e164


def _dig(data, path: str) -> str:
    for part in path.split(".") if path else []:
        if not isinstance(data, dict) or part not in data:
            return ""
        data = data[part]
    return "" if isinstance(data, (dict, list)) or data is None else str(data)


class HttpSmsChannel(BaseChannel):
    name = "http"

    def __init__(self):
        cfg = settings.SMS_HTTP
        self.url = cfg["URL"]
        if not self.url:
            raise ImproperlyConfigured("SMS_HTTP_URL is not set.")
        if not self.url.startswith("https://") and not settings.DEBUG:
            raise ImproperlyConfigured("SMS_HTTP_URL must use https://")
        self.cfg = cfg

    def _request(self, to_e164: str, text: str, idempotency_key: str) -> urllib.request.Request:
        cfg = self.cfg
        body = {cfg["FIELD_TO"]: _format_number(to_e164, cfg["TO_FORMAT"]), cfg["FIELD_TEXT"]: text}
        if cfg["FIELD_SENDER"] and cfg["SENDER_ID"]:
            body[cfg["FIELD_SENDER"]] = cfg["SENDER_ID"]
        if cfg["FIELD_REF"]:
            body[cfg["FIELD_REF"]] = idempotency_key
        headers = {"User-Agent": "clinic-booking/1.0", "Idempotency-Key": idempotency_key}
        if cfg["FORMAT"] == "form":
            data = urllib.parse.urlencode(body).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        else:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        if cfg["AUTH_HEADER"] and cfg["AUTH_VALUE"]:
            headers[cfg["AUTH_HEADER"]] = cfg["AUTH_VALUE"]
        return urllib.request.Request(self.url, data=data, headers=headers, method="POST")

    def send(self, *, to_e164: str, text: str, idempotency_key: str) -> SendResult:
        request = self._request(to_e164, text, idempotency_key)
        try:
            with urllib.request.urlopen(request, timeout=self.cfg["TIMEOUT"]) as response:
                raw = response.read(65536)
        except urllib.error.HTTPError as exc:
            if exc.code == 429 or exc.code >= 500:
                return SendResult(Outcome.RETRY, error=f"HTTP {exc.code}")
            return SendResult(Outcome.FAILED, error=f"HTTP {exc.code}")
        except urllib.error.URLError as exc:
            reason = exc.reason
            if isinstance(reason, (TimeoutError, socket.timeout)):
                return SendResult(Outcome.UNKNOWN, error="timeout")
            # DNS failure, connection refused/reset before sending: the gateway never got it.
            return SendResult(Outcome.RETRY, error=f"network: {type(reason).__name__}")
        except (TimeoutError, socket.timeout):
            # Timed out while waiting for the answer: the gateway may already have sent it.
            return SendResult(Outcome.UNKNOWN, error="timeout waiting for gateway")
        message_id = ""
        try:
            message_id = _dig(json.loads(raw.decode() or "{}"), self.cfg["RESPONSE_ID"])
        except (ValueError, UnicodeDecodeError):
            pass
        return SendResult(Outcome.SENT, provider_message_id=message_id[:100])
