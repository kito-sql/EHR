import logging

from core.phone import mask_phones_in_text


class PhoneMaskFilter(logging.Filter):
    """Rewrites every log record so phone numbers never reach log files in plaintext."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # malformed record: leave it to the handler
            return True
        record.msg = mask_phones_in_text(message)
        record.args = None
        return True
