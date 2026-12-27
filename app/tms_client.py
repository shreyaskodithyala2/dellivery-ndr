"""
tms_client.py: the ONLY code that talks to Dellivery's TMS (requirement M2).

Input:  a TMS API key + the base URL.
Output: plain Python dicts from the TMS, or a TMSError.

The TMS is slow, flaky (random 500s), rate-limited (30 req/min/key) and paginated.
This client handles all four so no other file has to think about it:

  1. Rate limiting  - a token bucket per API key keeps us under 30 req/min.
                      If the TMS still answers 429, we sleep for its Retry-After.
  2. Retries        - 5xx, timeouts and connection errors are retried with
                      exponential backoff + jitter (0.5s, 1s, 2s, 4s ... capped).
  3. Pagination     - iter_ndrs() follows next_page until it is null.
  4. Idempotency    - every write carries an Idempotency-Key header, and the SAME key
                      is reused on every retry. The TMS dedupes on it, so a write whose
                      response got lost can be retried safely (no double re-attempt).
                      The key itself is chosen by writeback.py (one key per NDR+action).

4xx errors (e.g. 422 "No deliveries on Sunday") are NOT retried: they are answers.
"""
from __future__ import annotations

import logging
import random
import threading
import time
from typing import Any, Iterator

import httpx

from .config import settings

log = logging.getLogger("tms")


class TMSError(Exception):
    """Raised when the TMS gives a definite error (4xx) or we ran out of retries.

    `retryable=True` means "we never got a definite answer" (5xx/timeout exhausted):
    the write MAY have succeeded on the TMS side. writeback.py then verifies by reading.
    """

    def __init__(self, status: int, code: str, message: str, retryable: bool = False):
        super().__init__(f"{status} {code}: {message}")
        self.status, self.code, self.message, self.retryable = status, code, message, retryable


class TokenBucket:
    """Classic token bucket: `rate` tokens per minute, refilled continuously.

    One bucket per API key, shared by all requests in this process. (Across several
    serverless instances the TMS's own 429 + Retry-After is the final safety net.)
    """

    def __init__(self, rate_per_min: int):
        self.capacity = float(rate_per_min)
        self.tokens = float(rate_per_min)
        self.refill_per_sec = rate_per_min / 60.0
        self.updated = time.monotonic()
        self.lock = threading.Lock()

    def acquire(self) -> None:
        while True:
            with self.lock:
                now = time.monotonic()
                self.tokens = min(self.capacity, self.tokens + (now - self.updated) * self.refill_per_sec)
                self.updated = now
                if self.tokens >= 1:
                    self.tokens -= 1
                    return
                wait = (1 - self.tokens) / self.refill_per_sec
            time.sleep(wait)


# Test hooks: tests/eval point every client at an in-memory fake TMS and skip real sleeps.
_default_transport: httpx.BaseTransport | None = None
_default_sleep = None

_buckets: dict[str, TokenBucket] = {}
_buckets_lock = threading.Lock()


def _bucket_for(api_key: str) -> TokenBucket:
    with _buckets_lock:
        if api_key not in _buckets:
            _buckets[api_key] = TokenBucket(settings.tms_rate_limit_per_min)
        return _buckets[api_key]


class TMSClient:
    def __init__(self, api_key: str, base_url: str | None = None, max_retries: int | None = None,
                 transport: httpx.BaseTransport | None = None, sleep=time.sleep):
        self.api_key = api_key
        self.base_url = (base_url or settings.tms_base_url).rstrip("/")
        self.max_retries = settings.tms_max_retries if max_retries is None else max_retries
        self.sleep = _default_sleep or sleep  # injectable so tests run instantly
        self.http = httpx.Client(base_url=self.base_url, timeout=httpx.Timeout(10.0, connect=5.0),
                                 transport=transport or _default_transport,
                                 headers={"Authorization": f"Bearer {api_key}"})
        self.bucket = _bucket_for(api_key) if not (transport or _default_transport) else TokenBucket(10_000)

    # ------------------------------------------------------------------ core
    def _request(self, method: str, path: str, *, params=None, json=None,
                 idempotency_key: str | None = None) -> dict[str, Any]:
        """Send one logical request, retrying transient failures. Returns parsed JSON."""
        headers = {"Idempotency-Key": idempotency_key} if idempotency_key else {}
        last_error = "no attempt"
        for attempt in range(self.max_retries + 1):
            self.bucket.acquire()
            try:
                resp = self.http.request(method, path, params=params, json=json, headers=headers)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_error = f"network: {type(exc).__name__}"
                self._backoff(attempt, None)
                continue

            if resp.status_code == 429:  # rate limited: wait exactly as long as the TMS asks
                last_error = "429 rate limited"
                self._backoff(attempt, resp.headers.get("Retry-After"))
                continue
            if resp.status_code >= 500:  # flaky upstream: retry with the SAME idempotency key
                last_error = f"{resp.status_code} {resp.text[:80]}"
                log.info("tms %s %s -> %s (attempt %d)", method, path, resp.status_code, attempt + 1)
                self._backoff(attempt, None)
                continue
            if resp.status_code >= 400:  # a definite "no": do not retry
                err = _error_body(resp)
                raise TMSError(resp.status_code, err.get("code", "ERROR"), err.get("message", resp.text[:200]))
            return resp.json()

        raise TMSError(599, "RETRIES_EXHAUSTED", last_error, retryable=True)

    def _backoff(self, attempt: int, retry_after: str | None) -> None:
        if attempt >= self.max_retries:
            return
        if retry_after:
            try:
                delay = min(float(retry_after), 20.0)
            except ValueError:
                delay = 2.0
        else:
            delay = min(0.5 * (2 ** attempt), 4.0) + random.uniform(0, 0.25)  # exp backoff + jitter
        self.sleep(delay)

    # ------------------------------------------------------------------ reads
    def list_ndrs(self, status: str = "open", page: int = 1, per_page: int = 50) -> dict:
        return self._request("GET", "/v1/ndr", params={"status": status, "page": page, "per_page": per_page})

    def iter_ndrs(self, status: str = "open", start_page: int = 1, max_pages: int | None = None) -> Iterator[tuple[int, list[dict], int | None]]:
        """Yield (page_no, items, next_page) following next_page until it is null."""
        page, seen = start_page, 0
        while page:
            data = self.list_ndrs(status=status, page=page)
            yield page, data.get("data", []), data.get("next_page")
            page = data.get("next_page")
            seen += 1
            if max_pages and seen >= max_pages:
                return

    def get_ndr_by_awb(self, awb: str) -> dict | None:
        data = self._request("GET", "/v1/ndr", params={"awb": awb})
        items = data.get("data", [])
        return items[0] if items else None

    def get_shipment(self, awb: str) -> dict:
        return self._request("GET", f"/v1/shipments/{awb}")

    def check_pincode(self, pincode: str) -> dict:
        """-> {"pincode", "valid", "serviceable"}"""
        return self._request("GET", f"/v1/pincodes/{pincode}")

    # ------------------------------------------------------------------ writes (always idempotent)
    def reattempt(self, awb: str, date: str, slot: str, note: str, key: str) -> dict:
        return self._request("POST", f"/v1/shipments/{awb}/reattempt",
                             json={"date": date, "slot": slot, "note": note}, idempotency_key=key)

    def update_address(self, awb: str, line1: str, landmark: str, city: str, pincode: str, key: str) -> dict:
        return self._request("POST", f"/v1/shipments/{awb}/address",
                             json={"line1": line1, "landmark": landmark, "city": city, "pincode": pincode},
                             idempotency_key=key)

    def switch_to_prepaid(self, awb: str, key: str) -> dict:
        return self._request("POST", f"/v1/shipments/{awb}/payment-mode", json={"mode": "prepaid"}, idempotency_key=key)

    def confirm_rto(self, awb: str, reason: str, key: str) -> dict:
        return self._request("POST", f"/v1/shipments/{awb}/rto", json={"reason": reason}, idempotency_key=key)

    def opt_out(self, awb: str, key: str) -> dict:
        return self._request("POST", f"/v1/shipments/{awb}/opt-out", json={}, idempotency_key=key)

    # ------------------------------------------------------------------ sandbox helpers
    def create_test_ndr(self, reason_code: str, language: str, customer_name: str) -> dict:
        return self._request("POST", "/v1/sandbox/ndr",
                             json={"reason_code": reason_code, "language": language, "customer_name": customer_name})

    def register_webhook(self, url: str) -> dict:
        return self._request("POST", "/v1/webhooks", json={"url": url})


def _error_body(resp: httpx.Response) -> dict:
    try:
        return resp.json().get("error", {}) or {}
    except Exception:
        return {}
