"""
pii.py: PII masking (requirement M6, and Legal's rule from the kick-off call).

Input:  any text (a customer message, a log line).
Output: the same text with phone numbers, emails, pincodes, house numbers and the
        customer's name replaced by placeholders like [PHONE] or [NUM].

Where it is used:
  * nlu.py masks every message BEFORE it can reach the LLM.
  * logging_setup.py runs every log line through mask_text().

Design choice: addresses are never sent to the LLM at all. Address parsing is done
by local rules in nlu.py, so "no addresses in third-party AI logs" holds by
construction, not by hoping the masking regex is perfect.
"""
import hashlib
import re

_PHONE = re.compile(r"(?:\+?91[\s-]?)?\b[6-9]\d{4}[\s-]?\d{5}\b")
_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.]+\b")
_PIN = re.compile(r"\b\d{6}\b")
_NUM = re.compile(r"\d{2,}")  # any other number (house/flat no, amounts, 5-digit bad pincodes)


def mask_text(text: str, names: list[str] | None = None) -> str:
    """Replace PII with placeholders. Order matters: phone before pincode before generic numbers."""
    if not text:
        return text
    out = _EMAIL.sub("[EMAIL]", text)
    out = _PHONE.sub("[PHONE]", out)
    out = _PIN.sub("[PINCODE]", out)
    out = _NUM.sub("[NUM]", out)
    for name in names or []:
        for part in {name, *name.split()}:
            if len(part) >= 3:
                out = re.sub(re.escape(part), "[NAME]", out, flags=re.IGNORECASE)
    return out


def phone_hash(phone: str) -> str:
    """Opt-outs are stored as a hash so the STOP list itself holds no phone numbers."""
    digits = re.sub(r"\D", "", phone or "")[-10:]
    return hashlib.sha256(digits.encode()).hexdigest()


def opt_out_key(awb: str, phone: str, scope: str) -> str:
    """What a STOP blocks: this shipment (scope="shipment") or this phone number (scope="phone").
    Always stored hashed, so the opt-out table holds no phone numbers."""
    if scope == "phone":
        return phone_hash(phone)
    return hashlib.sha256(f"awb:{awb}".encode()).hexdigest()


def mask_phone_for_display(phone: str) -> str:
    """Ops console shows only the last 4 digits: 98xxxxxx21 -> ******1521."""
    digits = re.sub(r"\D", "", phone or "")
    return ("*" * max(0, len(digits) - 4)) + digits[-4:] if digits else ""
