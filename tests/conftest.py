"""
conftest.py: test setup. Runs before any app module is imported.

* Points the app at a throwaway SQLite file (never the real Neon DB).
* Turns the eval hooks on and the LLM off (tests must be offline and deterministic).
* `fake_tms` fixture: routes every TMSClient to the in-memory FakeTMS and skips sleeps.
"""
import os
import tempfile

os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(tempfile.mkdtemp(), "test.db")
os.environ["EVAL_HOOKS_ENABLED"] = "true"
os.environ["LLM_PROVIDER"] = "none"
os.environ["TMS_API_KEY"] = "test-key"
os.environ["OPS_TOKEN"] = ""

import pytest  # noqa: E402

from app import tms_client  # noqa: E402
from app.db import init_db  # noqa: E402
from tests.fake_tms import FakeTMS  # noqa: E402

init_db()


@pytest.fixture
def fake_tms():
    def make(**kw):
        fake = FakeTMS(**kw)
        tms_client._default_transport = fake.transport
        tms_client._default_sleep = lambda s: None
        return fake
    yield make
    tms_client._default_transport = None
    tms_client._default_sleep = None


def make_ndr(i: int, reason="CUSTOMER_NOT_REACHABLE", lang="en", city="Mumbai", phone=None):
    return {"ndr_id": f"NDRT{i:05d}", "awb": f"AWBT{i:05d}", "brand": "Plum", "reason_code": reason,
            "courier_remark": "Phone switched off", "attempt_no": 1, "attempted_at": "2026-12-28T04:00:00Z",
            "payment_mode": "COD", "cod_amount": 499,
            "customer": {"name": "Asha Rao", "phone": phone or f"98765{i:05d}", "preferred_language": lang},
            "address": {"line1": "1, Old Street", "city": city, "pincode": "400013"},
            "items": [{"sku": "S", "name": "Kurta", "qty": 1}]}
