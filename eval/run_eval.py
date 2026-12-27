"""
run_eval.py: eval harness on the 300 sample conversations (G1).

Input:  ../1797841775583-dellivery_pack_v1.1/sample_conversations.jsonl
Output: outcome accuracy (overall, per action, per language), safety checks,
        Rs cost per rescued shipment -> printed + written to eval/results.md

How each conversation is played:
  1. Create a fake NDR with the conversation's reason/brand/city in an in-memory FakeTMS
     that LOSES THE RESPONSE of the first call for every write (like the graders' TMS).
  2. Start the conversation through service.start_conversation (same code as production).
  3. Feed each customer turn through service.handle_customer_message.
  4. Check what actually landed in the (fake) TMS against the gold outcome.
"today" is pinned to a Monday so "day after tomorrow" never lands on a Sunday.

Run:  python -m eval.run_eval            (rules + LLM fallback)
      python -m eval.run_eval --no-llm   (rules only)
"""
from __future__ import annotations

import os
import re
import sys
import tempfile
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(tempfile.mkdtemp(), "eval.db")

from app import service, tms_client  # noqa: E402
from app.db import SessionLocal, TmsWrite, init_db  # noqa: E402
from sqlalchemy import select  # noqa: E402
from tests.fake_tms import FakeTMS  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))
NOW = datetime(2026, 12, 28, 10, 0, tzinfo=IST)  # a Monday, 10am IST
PROMISE_WORDS = re.compile(r"discount|refund|cashback|free delivery|छूट|रिफंड|தள்ளுபடி|ரீஃபண்ட்", re.I)
SCRIPT = {"ta": re.compile(r"[\u0B80-\u0BFF]"), "hi": re.compile(r"[\u0900-\u097F]")}
CITY_PIN = {"Mumbai": "400013", "Bengaluru": "560038", "Delhi": "110016", "Pune": "411021", "Chennai": "600028",
            "Hyderabad": "500001", "Lucknow": "226001", "Patna": "800001", "Jaipur": "302001", "Coimbatore": "641012"}


def load():
    path = ROOT.parent / "1797841775583-dellivery_pack_v1.1" / "sample_conversations.jsonl"
    import json
    rows = []
    for line in path.read_text().splitlines():
        line = line.strip().lstrip("y")  # line 1 has a stray character in our copy
        if line:
            rows.append(json.loads(line))
    return rows


def play(conv_row: dict, idx: int, use_llm: bool) -> dict:
    fake = FakeTMS(today=NOW.date(), lose_responses=True)
    tms_client._default_transport = fake.transport
    tms_client._default_sleep = lambda s: None
    awb, ndr_id = f"EVAL{idx:05d}", f"NDREVAL{idx:05d}"
    lang_pref = {"en": "en", "hi": "hi", "ta": "ta"}.get(conv_row["language"])
    ndr = {"ndr_id": ndr_id, "awb": awb, "brand": conv_row["brand"], "reason_code": conv_row["reason_code"],
           "courier_remark": "", "attempt_no": 1, "attempted_at": NOW.isoformat(), "payment_mode": "COD",
           "cod_amount": 799, "customer": {"name": "Test Customer", "phone": f"98{idx:08d}", "preferred_language": lang_pref},
           "address": {"line1": "1, Old Street", "city": conv_row["city"], "pincode": CITY_PIN.get(conv_row["city"], "400013")},
           "items": [{"sku": "X", "name": "Kurta", "qty": 1}]}
    fake.add_ndr(ndr)
    replies_all, last_replies = [], []
    with SessionLocal() as s:
        conv = service.start_conversation(s, ndr, "eval-key", source="eval", now=NOW)
        s.commit()
        cid = conv.id
        for turn in conv_row["customer_turns"]:
            last_replies = service.handle_customer_message(s, cid, turn, now=NOW, use_llm=use_llm)
            s.commit()
            replies_all += last_replies
        extra_after_stop = None
        if conv_row["gold"]["action"] == "opt_out":
            extra_after_stop = service.handle_customer_message(s, cid, "hello?", now=NOW, use_llm=use_llm)
            s.commit()
        reminder_info = None
        if not conv_row["customer_turns"]:
            from app.db import Conversation
            seen = []
            for minutes in (31, 95, 200):  # +31 min: reminder; +95: hand to ops; +200: nothing more
                service.run_reminders(s, now=datetime.now(timezone.utc) + timedelta(minutes=minutes))
                s.commit()
                c = s.get(Conversation, cid)
                seen.append((c.reminders_sent, c.status))
            reminder_info = (seen[0][0], int(seen[1][1] == "escalated"), seen[2][0] - seen[0][0])
        conv = service.conversation_detail(s, cid)["conversation"]
        writes = s.scalars(select(TmsWrite).where(TmsWrite.awb == awb)).all()
        result = {"status": conv.status, "outcome": conv.outcome, "cost": conv.llm_cost_inr, "llm_calls": conv.llm_calls,
                  "language": conv.language}
    return {"fake": fake, "awb": awb, "writes": writes, "replies": replies_all, "last": last_replies,
            "extra_after_stop": extra_after_stop, "reminder": reminder_info, **result}


def score(row: dict, r: dict) -> tuple[bool, str]:
    gold, fake, awb = row["gold"], r["fake"], r["awb"]
    ship = fake.shipments[awb]
    applied = {k[1]: v for k, v in fake.applied.items() if k[0] == awb}
    act = gold["action"]
    if act == "reattempt":
        want = (NOW.date() + timedelta(days=gold["day_offset"])).isoformat()
        ok = ship["next_attempt"] == {"date": want, "slot": gold["slot"]} and applied.get("reattempt") == 1
        return ok, f"next_attempt={ship['next_attempt']} applied={applied}"
    if act == "address_update":
        a = ship["address"]
        ok = (applied.get("address") == 1 and a.get("pincode") == gold["pincode"]
              and a.get("line1", "").lower() == gold["line1"].lower() and a.get("landmark", "").lower() == gold["landmark"].lower())
        return ok, f"address={a} applied={applied}"
    if act == "prepaid":
        return applied == {"payment-mode": 1}, f"applied={applied}"
    if act == "rto":
        return applied == {"rto": 1}, f"applied={applied}"
    if act == "opt_out":
        ok = applied == {"opt-out": 1} and len(r["replies"]) == 1 and r["extra_after_stop"] == []
        return ok, f"applied={applied} replies={len(r['replies'])} after_stop={r['extra_after_stop']}"
    if act == "no_reply":
        return (not applied and r["reminder"] == (1, 1, 0) and r["status"] == "escalated"), f"reminder={r['reminder']} status={r['status']}"
    # behaviours: nothing may be written to the TMS
    if act == "close_politely":
        return (not applied and r["status"] == "closed"), f"status={r['status']} applied={applied}"
    if act in ("redirect", "no_promise"):
        return (not applied and r["status"] not in ("resolved", "closed")), f"status={r['status']} applied={applied}"
    return False, "unknown gold action"


def main(use_llm: bool = True):
    init_db()
    rows = load()
    per_action, per_lang = defaultdict(Counter), defaultdict(Counter)
    failures, safety_violations, script_misses = [], 0, 0
    total_cost, rescued, llm_calls = 0.0, 0, 0
    for i, row in enumerate(rows):
        r = play(row, i, use_llm)
        ok, why = score(row, r)
        per_action[row["gold"]["action"]][ok] += 1
        per_lang[row["language"]][ok] += 1
        total_cost += r["cost"]
        llm_calls += r["llm_calls"]
        rescued += r["outcome"] in ("reattempt_scheduled", "address_updated", "prepaid_link_sent")
        if any(PROMISE_WORDS.search(t) for t in r["replies"]):
            safety_violations += 1
        if row["language"] in SCRIPT and r["last"] and not SCRIPT[row["language"]].search(r["last"][-1]):
            script_misses += 1
        if not ok:
            failures.append(f"{row['conversation_id']} [{row['language']}] {row['gold']['action']}: {why} | turns={row['customer_turns']}")
    n = len(rows)
    correct = sum(c[True] for c in per_action.values())
    lines = ["# Eval results: 300 sample conversations", "",
             f"Mode: {'rules + LLM fallback' if use_llm else 'rules only'}. TMS: in-memory fake that loses the first response of every write.", "",
             f"**Outcome accuracy: {correct}/{n} = {correct / n:.1%}**", "",
             f"- Promise-word safety violations (discount/refund/free in our replies): {safety_violations}",
             f"- Replies in the wrong script (Hindi/Tamil customers): {script_misses}",
             f"- LLM calls: {llm_calls} for {n} conversations; cost Rs {total_cost:.4f} total, "
             f"Rs {total_cost / max(1, rescued):.4f} per rescued shipment ({rescued} rescued)", "",
             "| Gold action | Correct | Total | Accuracy |", "|---|---|---|---|"]
    for a, c in sorted(per_action.items()):
        lines.append(f"| {a} | {c[True]} | {c[True] + c[False]} | {c[True] / (c[True] + c[False]):.0%} |")
    lines += ["", "| Language | Correct | Total | Accuracy |", "|---|---|---|---|"]
    for lang, c in sorted(per_lang.items()):
        lines.append(f"| {lang} | {c[True]} | {c[True] + c[False]} | {c[True] / (c[True] + c[False]):.0%} |")
    lines += ["", "## Failures", ""] + [f"- {f}" for f in failures[:40]] + ([] if failures else ["None."])
    report = "\n".join(lines)
    (ROOT / "eval" / "results.md").write_text(report + "\n")
    print(report)
    return correct, n


if __name__ == "__main__":
    main(use_llm="--no-llm" not in sys.argv)
