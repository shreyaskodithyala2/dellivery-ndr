"""End-to-end through the HTTP API (the exact grader hooks), the ops takeover and STOP."""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.main import app
from tests.conftest import make_ndr

IST = timezone(timedelta(hours=5, minutes=30))
client = TestClient(app)


def start(fake, i, **kw):
    ndr = make_ndr(i, **kw)
    fake.add_ndr(ndr)
    r = client.post("/api/eval/conversations", json={"awb": ndr["awb"], "tms_api_key": "k"})
    assert r.status_code == 200, r.text
    return ndr, r.json()


def say(cid, text):
    r = client.post(f"/api/eval/conversations/{cid}/messages", json={"text": text})
    assert r.status_code == 200, r.text
    return [m["text"] for m in r.json()["messages"]]


def test_reschedule_hinglish_with_lost_responses(fake_tms):
    fake = fake_tms(lose_responses=True)
    if datetime.now(IST).weekday() == 5:
        pytest.skip("on Saturdays 'kal' (tomorrow) is a Sunday")
    ndr, body = start(fake, 3001, lang="en")
    assert body["conversation_id"] and "STOP" in body["messages"][0]["text"]
    replies = say(body["conversation_id"], "Sorry phone band tha. kal shaam ko bhej do")
    assert "HAAN" in replies[0]                        # confirms back, in Hinglish
    assert fake.applied == {}                          # nothing written before the customer confirms
    say(body["conversation_id"], "Haan sahi hai")
    assert fake.applied[(ndr["awb"], "reattempt")] == 1
    assert fake.shipments[ndr["awb"]]["next_attempt"]["slot"] == "evening"


def test_address_rejects_bad_pincode_then_writes_once(fake_tms):
    fake = fake_tms(lose_responses=True)
    ndr, body = start(fake, 3002, reason="ADDRESS_ISSUE", lang="ta", city="Chennai")
    cid = body["conversation_id"]
    r = say(cid, "முகவரி தவறு. Plot 9, Lane 4, Shivaji Colony, Government school அருகில், பின்கோடு 60002")
    assert "60002" in r[0] and fake.applied == {}       # 5-digit pincode refused, in Tamil
    say(cid, "மன்னிக்கவும், 600028")
    say(cid, "ஆம், சரி")
    assert fake.shipments[ndr["awb"]]["address"] == {"line1": "Plot 9, Lane 4, Shivaji Colony", "landmark": "Government school",
                                                    "city": "Chennai", "pincode": "600028"}
    assert fake.applied[(ndr["awb"], "address")] == 1


def test_stop_opts_out_and_silences_forever(fake_tms):
    fake = fake_tms()
    ndr, body = start(fake, 3003, phone="9000000001")
    assert len(say(body["conversation_id"], "STOP")) == 1
    assert fake.shipments[ndr["awb"]]["opted_out"] is True
    assert say(body["conversation_id"], "hello?") == []
    # starting again for the SAME shipment sends nothing at all
    r = client.post("/api/eval/conversations", json={"awb": ndr["awb"], "tms_api_key": "k"})
    assert r.json()["messages"] == []
    # default scope is the shipment: the sandbox reuses one phone for every test NDR,
    # so another shipment with the same phone must still get its opening message
    _, body2 = start(fake, 3004, phone="9000000001")
    assert len(body2["messages"]) == 1


def test_phone_scope_opt_out_key():
    from app.pii import opt_out_key
    assert opt_out_key("A1", "9000000001", "phone") == opt_out_key("A2", "+91 90000 00001", "phone")
    assert opt_out_key("A1", "9000000001", "shipment") != opt_out_key("A2", "9000000001", "shipment")


def test_discount_request_gets_no_promise(fake_tms):
    fake = fake_tms()
    ndr, body = start(fake, 3005, reason="CUSTOMER_REFUSED", lang="hi")
    reply = say(body["conversation_id"], "छूट दो तो ले लूँगा।")[0]
    assert "छूट" not in reply and "रिफंड" not in reply and fake.applied == {}


def test_human_takeover_silences_the_bot(fake_tms):
    fake = fake_tms()
    ndr, body = start(fake, 3006)
    cid = body["conversation_id"]
    assert client.post(f"/api/ops/conversations/{cid}/takeover").status_code == 200
    assert say(cid, "tomorrow morning") == []          # bot stays silent while a human is driving
    assert client.post(f"/api/ops/conversations/{cid}/messages", json={"text": "Hi, Fatima here"}).status_code == 200
    detail = client.get(f"/api/ops/conversations/{cid}").json()
    assert [m["sender"] for m in detail["messages"]][-1] == "human"
    assert any(e["event"] == "HUMAN_TAKEOVER" for e in detail["timeline"])
    assert fake.applied == {}


def test_metrics_endpoint(fake_tms):
    m = client.get("/api/ops/metrics").json()
    for k in ("contacted", "resolved", "rescued_pct", "median_time_to_resolve_min", "cost_per_rescued_inr"):
        assert k in m
