"""
fake_tms.py: an in-memory TMS that behaves like the sandbox, including its worst habits.

Used by the unit tests and the eval harness so they run offline, fast and repeatably.
It implements the same endpoints as the real sandbox and can:
  * fail_rate      - return random 500s (before doing anything)
  * lose_responses - APPLY a write, then return 500 anyway (the graders' "lost response")
  * rate_limit     - return 429 + Retry-After every N-th request
It dedupes writes by Idempotency-Key exactly like the real TMS, and counts how many times
each change was really applied, so tests can assert "exactly one re-attempt".
"""
from __future__ import annotations

import json
import random
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs

import httpx

IST = timezone(timedelta(hours=5, minutes=30))


class FakeTMS:
    def __init__(self, today=None, fail_rate=0.0, lose_responses=False, rate_limit_every=0, seed=7):
        self.ndrs: dict[str, dict] = {}
        self.shipments: dict[str, dict] = {}
        self.idem: dict[str, tuple[int, dict]] = {}
        self.applied = defaultdict(int)  # (awb, action) -> times really applied
        self.today = today or datetime.now(IST).date()
        self.fail_rate, self.lose_responses, self.rate_limit_every = fail_rate, lose_responses, rate_limit_every
        self.lost_once: set[str] = set()
        self.rng = random.Random(seed)
        self.requests = 0
        self.transport = httpx.MockTransport(self.handle)

    # ------------------------------------------------------------------ setup
    def add_ndr(self, ndr: dict) -> None:
        self.ndrs[ndr["awb"]] = {**ndr, "status": "open"}
        self.shipments[ndr["awb"]] = {"awb": ndr["awb"], "brand": ndr.get("brand"), "status": "NDR",
                                      "payment_mode": "COD", "address": dict(ndr.get("address", {})),
                                      "next_attempt": None, "opted_out": False, "payment_link": None,
                                      "timeline": [{"event": "DELIVERY_FAILED", "detail": ndr.get("reason_code")}]}

    # ------------------------------------------------------------------ http
    def handle(self, req: httpx.Request) -> httpx.Response:
        self.requests += 1
        if self.rate_limit_every and self.requests % self.rate_limit_every == 0:
            return httpx.Response(429, headers={"Retry-After": "1"}, json={"error": {"code": "RATE_LIMITED"}})
        if self.fail_rate and self.rng.random() < self.fail_rate:
            return httpx.Response(500, json={"error": {"code": "INTERNAL", "message": "Upstream timeout"}})
        path, method = req.url.path, req.method
        q = {k: v[0] for k, v in parse_qs(req.url.query.decode()).items()}

        if method == "GET" and path == "/v1/ndr":
            if "awb" in q:
                items = [self.ndrs[q["awb"]]] if q["awb"] in self.ndrs else []
                return httpx.Response(200, json={"data": items, "page": 1, "per_page": 50, "total": len(items), "next_page": None})
            items = [n for n in self.ndrs.values() if n["status"] == q.get("status", "open")]
            page, per = int(q.get("page", 1)), int(q.get("per_page", 50))
            chunk = items[(page - 1) * per: page * per]
            nxt = page + 1 if page * per < len(items) else None
            return httpx.Response(200, json={"data": chunk, "page": page, "per_page": per, "total": len(items), "next_page": nxt})
        if method == "GET" and path.startswith("/v1/pincodes/"):
            pin = path.rsplit("/", 1)[1]
            valid = len(pin) == 6 and pin.isdigit() and pin[0] != "0"
            return httpx.Response(200, json={"pincode": pin, "valid": valid, "serviceable": valid and not pin.startswith("9")})
        if path.startswith("/v1/shipments/"):
            parts = path.split("/")
            awb = parts[3]
            if awb not in self.shipments:
                return httpx.Response(404, json={"error": {"code": "NOT_FOUND", "message": "no shipment"}})
            if method == "GET" and len(parts) == 4:
                return httpx.Response(200, json=self.shipments[awb])
            if method == "POST":
                return self._write(req, awb, parts[4])
        return httpx.Response(404, json={"error": {"code": "NOT_FOUND", "message": path}})

    def _write(self, req: httpx.Request, awb: str, action: str) -> httpx.Response:
        key = req.headers.get("Idempotency-Key")
        if key and key in self.idem:  # dedupe: same key -> same answer, nothing applied twice
            code, body = self.idem[key]
            return httpx.Response(code, json=body)
        body = json.loads(req.content or b"{}")
        s = self.shipments[awb]
        code, out = 200, None
        if action == "reattempt":
            d = datetime.fromisoformat(body["date"]).date()
            if d.weekday() == 6:
                code, out = 422, {"error": {"code": "SUNDAY", "message": "No deliveries on Sunday"}}
            elif not (0 <= (d - self.today).days <= 3):
                code, out = 422, {"error": {"code": "OUT_OF_WINDOW", "message": "Date out of window"}}
            else:
                s["status"], s["next_attempt"] = "REATTEMPT_SCHEDULED", {"date": body["date"], "slot": body["slot"]}
                s["timeline"].append({"event": "REATTEMPT_SCHEDULED", "detail": f"{body['date']} {body['slot']}"})
        elif action == "address":
            pin = body.get("pincode", "")
            if not (len(pin) == 6 and pin.isdigit()) or pin.startswith("9"):
                code, out = 422, {"error": {"code": "NOT_SERVICEABLE", "message": "We do not deliver to this pincode"}}
            else:
                s["address"] = body
                s["timeline"].append({"event": "ADDRESS_UPDATED", "detail": pin})
        elif action == "payment-mode":
            s["payment_mode"], s["payment_link"] = "PREPAID_PENDING", f"https://pay.example/{awb}"
            s["timeline"].append({"event": "PAYMENT_LINK_SENT"})
        elif action == "rto":
            s["status"] = "RTO_INITIATED"
            s["timeline"].append({"event": "RTO_CONFIRMED", "detail": body.get("reason")})
        elif action == "opt-out":
            s["opted_out"] = True
            s["timeline"].append({"event": "OPTED_OUT"})
        if code == 200:
            self.applied[(awb, action)] += 1
            out = {k: v for k, v in s.items() if k != "timeline"}
        if key:
            self.idem[key] = (code, out)
        if code == 200 and self.lose_responses and key and key not in self.lost_once:
            self.lost_once.add(key)  # applied, but the caller never hears about it
            return httpx.Response(500, json={"error": {"code": "INTERNAL", "message": "Upstream timeout"}})
        return httpx.Response(code, json=out)
