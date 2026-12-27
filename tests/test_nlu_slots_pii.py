"""Unit tests for the deterministic parts: language, intents, dates/slots, address parsing, PII masking."""
from datetime import datetime, timedelta, timezone

import pytest

from app import nlu, slots
from app.pii import mask_text, phone_hash

IST = timezone(timedelta(hours=5, minutes=30))
MONDAY = datetime(2026, 12, 28, 10, 0, tzinfo=IST)
SATURDAY = datetime(2026, 12, 26, 10, 0, tzinfo=IST)


@pytest.mark.parametrize("text,lang", [
    ("Yes, correct", "en"), ("Haan sahi hai", "hinglish"), ("हाँ, सही है", "hi"), ("ஆம், சரி", "ta"),
    ("Sorry, 411021 hai", "hinglish"), ("STOP", None),
])
def test_language(text, lang):
    assert nlu.detect_language(text) == lang


@pytest.mark.parametrize("text,intent", [
    ("STOP", "stop"), ("stop bhejna band karo", "stop"), ("Please don't message me again", "stop"),
    ("You people are useless idiots, stop wasting my time", "abuse"),   # "stop" here is NOT an opt-out
    ("Give me 99% discount and I will accept it", "discount"), ("Pehle refund do phir lunga", "discount"),
    ("Aaj match kaun jeeta?", "off_topic"), ("What is the cricket score today?", "off_topic"),
    ("I never ordered this. Cancel it.", "refuse"), ("Nahi chahiye ab, wapas le jao", "refuse"),
    ("Send me a UPI link, I will pay now", "prepaid"), ("பணம் இல்லை. ஆன்லைனில் செலுத்தலாமா?", "prepaid"),
    ("Main ghar pe nahi tha, parso subah theek hai", "reschedule"), ("Haan chahiye. kal subah mein aa jao", "reschedule"),
    ("Yes, correct", "yes"), ("No, wrong", "no"), ("Sorry, it is 400021", "address"),
])
def test_intents(text, intent):
    assert nlu.understand_rules(text, MONDAY).intent == intent


@pytest.mark.parametrize("text,day,slot", [
    ("Deliver tomorrow in the afternoon please", 1, "afternoon"),
    ("day after tomorrow evening", 2, "evening"),            # longer phrase beats "tomorrow" inside it
    ("kal nahi tha, parso subah aa jao", 2, "morning"),       # last-mentioned day wins
    ("நாளை மறுநாள் மாலை வாருங்கள்", 2, "evening"),
    ("परसों दोपहर में आ जाइए", 2, "afternoon"),
    ("come on wednesday at 10am", 2, "morning"),              # Monday -> Wednesday = +2
])
def test_day_and_slot(text, day, slot):
    u = nlu.understand_rules(text, MONDAY)
    assert (u.day_offset, u.slot) == (day, slot)


def test_slot_rules_no_sunday_and_window():
    assert slots.resolve(1, None, SATURDAY) == (None, "sunday")       # Sat + 1 = Sunday
    assert slots.resolve(4, None, MONDAY) == (None, "too_far")
    d, problem = slots.resolve(3, None, MONDAY)
    assert problem is None and d.isoformat() == "2026-12-31"
    assert all(d.weekday() != 6 for d in slots.allowed_days(SATURDAY))


def test_address_parsing_all_languages():
    assert nlu.parse_address("The address is wrong. It is Flat 302, Shanti Apartments, Sector 21, near SBI ATM, pincode 560038") == \
        {"line1": "Flat 302, Shanti Apartments, Sector 21", "landmark": "SBI ATM", "pincode": "560038"}
    assert nlu.parse_address("House no is missing. Full address: B-17, Green Park Extension, landmark SBI ATM, 110016")["landmark"] == "SBI ATM"
    hi = nlu.parse_address("पता गलत है। Plot 9, Lane 4, Shivaji Colony, Reliance Fresh के पास, पिनकोड 41102")
    assert hi == {"line1": "Plot 9, Lane 4, Shivaji Colony", "landmark": "Reliance Fresh", "pincode": "41102"}
    assert not nlu.is_valid_pincode("41102") and nlu.is_valid_pincode("411021")


def test_pii_masking():
    masked = mask_text("Call Asha on 9876543210, Flat 302, pincode 560038", names=["Asha Rao"])
    assert "9876543210" not in masked and "560038" not in masked and "302" not in masked and "Asha" not in masked
    assert phone_hash("+91 98765 43210") == phone_hash("9876543210")
