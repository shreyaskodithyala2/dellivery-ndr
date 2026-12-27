"""
logging_setup.py: one log format for the whole app, with PII masking on EVERY line (M6).

Input:  log records from any module.
Output: lines on stdout (Vercel captures stdout) with phones/pincodes/numbers masked.

Even if a developer accidentally logs a customer message, the filter below masks it
before it is written. Our own code logs only ids and event names.
"""
import logging

from .pii import mask_text


class PIIMaskingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = mask_text(str(record.getMessage()))
        record.args = ()
        return True


def setup_logging(level: int = logging.INFO) -> None:
    root = logging.getLogger()
    if getattr(root, "_ndr_configured", False):
        return
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    handler.addFilter(PIIMaskingFilter())
    root.handlers = [handler]
    root.setLevel(level)
    for noisy in ("httpx", "httpcore"):  # httpx logs full URLs; keep it quiet
        logging.getLogger(noisy).setLevel(logging.WARNING)
    root._ndr_configured = True
