"""TMS client reliability (retries, 429, pagination, idempotency) and exactly-once write-back."""
import httpx
import pytest

from app.agent import Action
from app.db import Conversation, SessionLocal, TmsWrite
from app.tms_client import TMSClient, TMSError
from app.writeback import execute
from sqlalchemy import select
from tests.conftest import make_ndr


def scripted(responses, seen):
    """A transport that replays a list of (status, body) and records request headers."""
    it = iter(responses)

    def handler(req):
        seen.append(req)
        status, body = next(it)
        return httpx.Response(status, json=body, headers={"Retry-After": "1"} if status == 429 else {})
    return httpx.MockTransport(handler)


def test_retries_5xx_with_same_idempotency_key():
    seen = []
    c = TMSClient("k", transport=scripted([(500, {}), (502, {}), (200, {"status": "REATTEMPT_SCHEDULED"})], seen), sleep=lambda s: None)
    assert c.reattempt("A1", "2026-12-29", "morning", "n", key="ndr-1:reattempt")["status"] == "REATTEMPT_SCHEDULED"
    assert len(seen) == 3 and {r.headers["Idempotency-Key"] for r in seen} == {"ndr-1:reattempt"}


def test_429_waits_for_retry_after():
    seen, slept = [], []
    c = TMSClient("k", transport=scripted([(429, {}), (200, {"ok": 1})], seen), sleep=slept.append)
    assert c.get_shipment("A1") == {"ok": 1} and slept == [1.0]


def test_4xx_is_not_retried():
    seen = []
    c = TMSClient("k", transport=scripted([(422, {"error": {"code": "SUNDAY", "message": "No deliveries on Sunday"}})], seen), sleep=lambda s: None)
    with pytest.raises(TMSError) as e:
        c.reattempt("A1", "2026-12-27", "morning", "n", key="k1")
    assert e.value.code == "SUNDAY" and not e.value.retryable and len(seen) == 1


def test_exhausted_retries_are_marked_retryable():
    c = TMSClient("k", max_retries=2, transport=scripted([(500, {})] * 3, []), sleep=lambda s: None)
    with pytest.raises(TMSError) as e:
        c.get_shipment("A1")
    assert e.value.retryable


def test_pagination_follows_next_page(fake_tms):
    fake = fake_tms()
    for i in range(120):
        fake.add_ndr(make_ndr(1000 + i))
    pages = list(TMSClient("k").iter_ndrs())
    assert [p[0] for p in pages] == [1, 2, 3] and sum(len(p[1]) for p in pages) == 120


def _conv(session, ndr):
    conv = Conversation(ndr_id=ndr["ndr_id"], awb=ndr["awb"], reason_code=ndr["reason_code"], tms_api_key="k", state={}, address={})
    session.add(conv)
    session.flush()
    return conv


def test_lost_response_is_applied_exactly_once(fake_tms):
    """The graders' TMS applies a write but loses the response. We must not double-book."""
    fake = fake_tms(lose_responses=True)
    ndr = make_ndr(2001)
    fake.add_ndr(ndr)
    with SessionLocal() as s:
        conv = _conv(s, ndr)
        from datetime import timedelta
        day = fake.today + timedelta(days=1 if fake.today.weekday() == 6 else 0)  # never a Sunday
        act = Action("reattempt", {"date": day.isoformat(), "slot": "evening"})
        r1 = execute(s, TMSClient("k"), conv, act)
        r2 = execute(s, TMSClient("k"), conv, act)   # e.g. a duplicate request from the chat
        assert r1.status == r2.status == "succeeded"
        assert fake.applied[(ndr["awb"], "reattempt")] == 1
        keys = s.scalars(select(TmsWrite.idempotency_key).where(TmsWrite.awb == ndr["awb"])).all()
        assert len(keys) == 1


def test_unknown_result_is_verified_by_reading_back(fake_tms):
    """Every retry fails, but the write landed: the read-back check must report success."""
    fake = fake_tms()
    ndr = make_ndr(2002)
    fake.add_ndr(ndr)
    real = fake.handle

    def flaky(req):  # apply prepaid writes, then always answer 500
        resp = real(req)
        return httpx.Response(500, json={}) if req.method == "POST" else resp
    fake.transport = httpx.MockTransport(flaky)
    from app import tms_client
    tms_client._default_transport = fake.transport
    with SessionLocal() as s:
        conv = _conv(s, ndr)
        res = execute(s, TMSClient("k", max_retries=2), conv, Action("prepaid", {"mode": "prepaid"}))
        assert res.status == "succeeded" and res.data.get("verified_by_read")
        assert fake.applied[(ndr["awb"], "payment-mode")] == 1
