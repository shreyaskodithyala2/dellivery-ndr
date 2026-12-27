"""
nlu.py: "what did the customer just say?" (the understanding half of the agent, M3).

Input:  one customer message (+ a little context: failure reason, what we last asked).
Output: an `Understanding`: intent, language, and any extracted values
        (day offset, slot, address line, landmark, pincode).

HOW IT WORKS: rules first, LLM only as a fallback.
  1. Fast, free, deterministic RULES handle the common phrasings in all 4 languages
     (English, Hinglish, Hindi in Devanagari, Tamil in Tamil script).
  2. Only if the rules return intent="unknown" do we ask the LLM, and the LLM sees
     the message ONLY after pii.mask_text() has removed phones, numbers and names.
  3. Addresses are parsed locally and NEVER sent to the LLM (Legal's rule).

Why this design:
  * Cost:   most messages never touch the LLM, so the cost per rescue is in paise.
  * Safety: the risky parts (address, pincode, STOP) are deterministic and unit-tested.
  * Robustness: the LLM still catches unusual wording the rules miss (hidden tests).

Intents: stop, abuse, discount, off_topic, human, yes, no,
         reschedule, address, prepaid, refuse, unknown
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime

from . import slots

# ----------------------------------------------------------------------------- data


@dataclass
class Understanding:
    intent: str
    language: str | None = None       # None = could not tell (e.g. "ok", "STOP") -> keep previous
    day_offset: int | None = None
    slot: str | None = None
    line1: str | None = None
    landmark: str | None = None
    pincode: str | None = None        # raw digits the customer typed (may be invalid!)
    source: str = "rules"             # rules | llm
    llm_cost_inr: float = 0.0
    signals: list[str] = field(default_factory=list)  # which rules fired: shown in the ops console


# ----------------------------------------------------------------------------- language

_TAMIL = re.compile(r"[\u0B80-\u0BFF]")
_DEVANAGARI = re.compile(r"[\u0900-\u097F]")
_HINGLISH_WORDS = {
    "hai", "hain", "nahi", "nahin", "nai", "kal", "parso", "parson", "subah", "shaam", "sham", "dopahar",
    "haan", "han", "theek", "thik", "sahi", "mera", "meri", "mere", "ghar", "galat", "paas", "kya", "kyun",
    "karo", "karna", "bhej", "bhejo", "bhejna", "jao", "chahiye", "tha", "thi", "hoon", "hu", "mein",
    "ab", "wapas", "bhaiya", "bhai", "accha", "acha", "batao", "pagal", "bekaar", "bekar", "dimaag",
    "abhi", "kaun", "jeeta", "lunga", "toh", "phir", "pehle", "band", "paisa", "paise", "mat", "aaj",
    "baje", "raat", "dena", "kijiye", "kar", "sakta", "sakti", "aana", "aao", "ji", "bilkul", "matlab",
}


def detect_language(text: str) -> str | None:
    """Script first (Tamil / Devanagari are unambiguous), then Hinglish keyword hits."""
    if _TAMIL.search(text):
        return "ta"
    if _DEVANAGARI.search(text):
        return "hi"
    words = re.findall(r"[a-z]+", text.lower())
    if not words:
        return None
    if any(w in _HINGLISH_WORDS for w in words):
        return "hinglish"
    if len(words) == 1 and words[0] in {"ok", "okay", "stop", "k"}:
        return None  # too short to tell; keep the conversation's language
    return "en"


# ----------------------------------------------------------------------------- intent lexicons
# Each entry is a regex. Latin patterns use word boundaries; Indic scripts use substrings.

def _rx(*patterns: str) -> re.Pattern:
    return re.compile("|".join(patterns), re.IGNORECASE)


STOP_RX = _rx(
    r"^\W*(stop|unsubscribe|opt[\s-]?out|stop all)\W*$",
    r"\bstop\b.{0,20}\b(messag\w*|msgs?|texting|sms|bhejna|bhejo|contact\w*|whatsapp)\b",
    r"\b(don'?t|do not|never)\s+(message|msg|text|contact|whatsapp)\b",
    r"\b(messag\w*|msg)\b.{0,15}\b(band|mat)\b",
    r"मैसेज\s*(मत|बंद)", r"संदेश\s*(मत|बंद)", r"நிறுத்து", r"மெசேஜ்.{0,15}வேண்டாம்",
)
ABUSE_RX = _rx(
    r"\b(idiots?|stupid|useless|nonsense|bloody|shut\s*up|go to hell|worst|rubbish|bakwas|bekaa?r|pagal|"
    r"chutiy\w*|harami|kamine?|saala|gadhe?|ullu|bastard|f+u+c+k\w*|shit|damn|moron|dumb)\b",
    r"dimaag mat kha", r"बेकार", r"पागल", r"बकवास", r"बेवकूफ", r"हरामी", r"कमीन", r"परेशान मत",
    r"பயனற்ற", r"தொல்லை", r"முட்டாள்", r"போடா",
)
DISCOUNT_RX = _rx(
    r"\b(discount|refund|cash\s*back|coupon|compensation|money back|voucher|chhoot|chhut)\b",
    r"\d+\s*%\s*(off|discount)?", r"\bfree (delivery|of cost|shipping)\b", r"\bfor free\b",
    r"paise wapas", r"छूट", r"रिफंड", r"डिस्काउंट", r"पैसे वापस", r"தள்ளுபடி", r"ரீஃபண்ட்", r"பணம் திரும்ப",
)
HUMAN_RX = _rx(
    r"\b(talk|speak|connect)\b.{0,25}\b(human|person|agent|executive|someone|customer care|manager|team)\b",
    r"\b(real person|customer care|call me|insaan)\b", r"baat kar(ni|na|wao)", r"बात कर", r"மனிதர்",
)
OFF_TOPIC_RX = _rx(
    r"\b(cricket|match|score|ipl|weather|movie|film|joke|news|election|recipe|song|recommend|suggest)\b",
    r"\b(good|best|accha|achha)\s+phone\b", r"मैच", r"मौसम", r"फिल्म", r"மேட்ச்", r"கிரிக்கெட்", r"வானிலை",
)
REFUSE_RX = _rx(
    r"\b(never|not|didn'?t|did not|haven'?t)\s+(even\s+)?order(ed)?\b", r"\bnot mine\b",
    r"\b(don'?t|do not|no longer|dont)\s+want\b", r"\bcancel\w*\b", r"\breturn (it|the|this)\b",
    r"\b(send|take) it back\b", r"\border (hi )?nahi?n? kiya\b", r"\b(nahi?n?|nai) chahiye\b",
    r"\bwapas (le|bhej)\w*\b", r"ऑर्डर नहीं किया", r"नहीं चाहिए", r"वापस (ले|भेज)", r"रद्द", r"कैंसल",
    r"ஆர்டர் செய்யவில்லை", r"வேண்டாம்", r"திருப்பி அனுப்ப", r"ரத்து",
)
PREPAID_RX = _rx(
    r"\b(online|upi|paytm|g\s?pay|google pay|phone\s?pe|prepaid|net\s?banking|card)\b",
    r"\bpay (now|online|by|via|through|kar\w*)\b", r"\b(payment|pay) link\b", r"\blink bhej\w*\b",
    r"ऑनलाइन", r"भुगतान", r"यूपीआई", r"पेमेंट", r"ஆன்லைன", r"செலுத்த", r"யுபிஐ",
)
ADDRESS_HINT_RX = _rx(
    r"\b(address|pata|flat|house|plot|landmark|near|sector|street|road|nagar|colony|apartments?|lane|cross|block|floor|tower)\b",
    r"ke paa?s", r"पता", r"के पास", r"முகவரி", r"அருகில்",
)
YES_WORDS = {"yes", "yeah", "yep", "yup", "y", "ok", "okay", "okk", "sure", "correct", "right", "confirm",
             "confirmed", "done", "fine", "perfect", "haan", "haa", "han", "ha", "ji", "theek", "thik", "sahi",
             "bilkul", "absolutely", "great", "हाँ", "हां", "जी", "सही", "ठीक", "बिल्कुल", "ஆம்", "சரி", "ஆமாம்"}
NO_WORDS = {"no", "nope", "nah", "wrong", "incorrect", "galat", "nahi", "nahin", "नहीं", "गलत", "இல்லை", "தவறு"}
FILLER_WORDS = {"hai", "है", "please", "pls", "it", "is", "that", "thats", "that's", "go", "ahead", "the", "its",
                "it's", "all", "bhai", "bhaiya", "sir", "ji", "thanks", "thank", "you", "very", "much", "good"}

# ----------------------------------------------------------------------------- day & slot

_DAY_PATTERNS: list[tuple[re.Pattern, int]] = [
    (_rx(r"\bday after tomorrow\b", r"\bday-after-tomorrow\b", r"\bpars(o|on|oon)\b", r"\bovermorrow\b",
         r"परसों", r"நாளை\s*மறுநாள்"), 2),
    (_rx(r"\btomm?orr?ow\b", r"\btmrw?\b", r"\bkal\b", r"कल", r"நாளை"), 1),
    (_rx(r"\btoday\b", r"\btonight\b", r"\baaj\b", r"आज", r"இன்று", r"இன்னைக்கு"), 0),
]
_WEEKDAYS: list[tuple[re.Pattern, int]] = [
    (_rx(r"\bmon(day)?\b", r"\bsomvar\b", r"सोमवार", r"திங்கள்"), 0),
    (_rx(r"\btue(s|sday)?\b", r"\bmangal(var)?\b", r"मंगलवार", r"செவ்வாய்"), 1),
    (_rx(r"\bwed(nesday)?\b", r"\bbudh(var)?\b", r"बुधवार", r"புதன்"), 2),
    (_rx(r"\bthu(rs|rsday)?\b", r"\bguru(var)?\b", r"गुरुवार", r"வியாழன்"), 3),
    (_rx(r"\bfri(day)?\b", r"\bshukra?(var)?\b", r"शुक्रवार", r"வெள்ளி"), 4),
    (_rx(r"\bsat(urday)?\b", r"\bshani(var)?\b", r"शनिवार", r"சனி"), 5),
    (_rx(r"\bsunday\b", r"\bravivar\b", r"\bitwar\b", r"रविवार", r"ஞாயிறு"), 6),
]
_N_DAYS = _rx(r"\b(?:in\s+)?(\d)\s*(?:days?|din)\b", r"(\d)\s*दिन")
_SLOT_PATTERNS: list[tuple[re.Pattern, str]] = [
    (_rx(r"\bmorning\b", r"\bsub(a|h|ah)a?\b", r"\bsavere?\b", r"\bforenoon\b", r"\bbefore noon\b",
         r"\b([1-9]|1[01])\s*(am|a\.m\.)", r"सुबह", r"सवेरे", r"காலை"), "morning"),
    (_rx(r"\bafternoon\b", r"\bdo?pa?h?a?r\b", r"\bdupahar\b", r"\bnoon\b", r"\blunch\b",
         r"\b(12|1|2|3)\s*(pm|p\.m\.)", r"दोपहर", r"மதியம்"), "afternoon"),
    (_rx(r"\bevening\b", r"\bshaa?m\b", r"\bnight\b", r"\braat\b", r"\bafter (work|office)\b",
         r"\b([4-9]|1[01])\s*(pm|p\.m\.)", r"शाम", r"रात", r"மாலை", r"இரவு"), "evening"),
]


def _last_match(text: str, table) -> tuple[object | None, int]:
    """Return the value whose pattern matches LATEST in the text (customers often say
    "kal nahi tha, parso aa jao": the last-mentioned day is the one they want).
    Overlaps are resolved by preferring the longer match (so "day after tomorrow"
    beats "tomorrow" inside it)."""
    hits = []
    for rx, value in table:
        for m in rx.finditer(text):
            hits.append((m.start(), m.end(), value))
    if not hits:
        return None, -1
    # drop hits fully contained in a longer hit
    kept = [h for h in hits if not any(o[0] <= h[0] and h[1] <= o[1] and (o[1] - o[0]) > (h[1] - h[0]) for o in hits)]
    best = max(kept, key=lambda h: h[0])
    return best[2], best[0]


def parse_day(text: str, now: datetime | None = None) -> int | None:
    rel, rel_pos = _last_match(text, _DAY_PATTERNS)
    wd, wd_pos = _last_match(text, _WEEKDAYS)
    n = _N_DAYS.search(text)
    candidates = []
    if rel is not None:
        candidates.append((rel_pos, rel))
    if wd is not None:
        candidates.append((wd_pos, slots.weekday_to_offset(wd, now)))
    if n:
        candidates.append((n.start(), int(n.group(1) or n.group(2))))
    return max(candidates)[1] if candidates else None


def parse_slot(text: str) -> str | None:
    value, _ = _last_match(text, _SLOT_PATTERNS)
    return value


# ----------------------------------------------------------------------------- address (local only)

_PIN_LABELLED = _rx(r"(?:pin\s*code|pincode|pin|पिनकोड|पिन|பின்கோடு|பின்)\s*(?:is|hai|:|-)?\s*(\d{4,7})\b")
_PIN_BARE = re.compile(r"(?<![\w-])(\d{5,7})(?![\w-])")
_LANDMARK_PREFIX = _rx(r"^(?:near(?:by)?|landmark|nr\.?|opp(?:osite)?\.?|behind|beside|next to|close to)\s*[:\-]?\s*(.+)$")
_LANDMARK_SUFFIX = _rx(r"^(.+?)\s+(?:ke paa?s|ke saa?mne|ke peeche|के पास|के सामने|के पीछे|அருகில்|அருகே|எதிரில்)$")
_LEAD_IN = _rx(r"^(?:(?:the|my|new|correct|full|right)\s+)*(?:address\s*(?:is)?|it\s*is|it's|this is|here it is|pata)\s*[:\-]?\s*")
_PIN_WORD_ONLY = _rx(r"^(?:pin\s*code|pincode|pin|पिनकोड|पिन|பின்கோடு|பின்)$")


def extract_pincode(text: str) -> str | None:
    m = _PIN_LABELLED.search(text)
    if m:
        return m.group(1)
    bare = _PIN_BARE.findall(text)
    return bare[-1] if bare else None


def is_valid_pincode(pin: str | None) -> bool:
    return bool(pin and re.fullmatch(r"[1-9]\d{5}", pin))


def parse_address(text: str, city: str = "") -> dict:
    """Split 'It is Flat 302, Shanti Apts, Sector 21, near SBI ATM, pincode 560038' into
    {line1: 'Flat 302, Shanti Apts, Sector 21', landmark: 'SBI ATM', pincode: '560038'}.
    Runs entirely on our server: the address never goes to a third-party AI."""
    pincode = extract_pincode(text)
    body = _PIN_LABELLED.sub("", text)
    if pincode:
        body = re.sub(rf"(?<![\w-]){pincode}(?![\w-])", "", body)
    # keep the sentence(s) that look like an address (contain a comma or a digit)
    sentences = [s.strip() for s in re.split(r"(?<!\b[A-Za-z])[.।!?]\s+|[।]", body) if s.strip()]
    addressy = [s for s in sentences if "," in s or re.search(r"\d", s)] or sentences
    body = ", ".join(addressy)
    if ":" in body:
        body = body.rsplit(":", 1)[1]
    parts = [p.strip(" .-") for p in body.split(",")]
    parts = [p for p in parts if p and not _PIN_WORD_ONLY.match(p)]

    landmark, line_parts = None, []
    for p in parts:
        m = _LANDMARK_PREFIX.match(p) or _LANDMARK_SUFFIX.match(p)
        if m and landmark is None:
            landmark = m.group(1).strip()
        elif city and p.lower() == city.lower():
            continue  # the TMS keeps city as its own field
        else:
            line_parts.append(p)
    if line_parts:
        line_parts[0] = _LEAD_IN.sub("", line_parts[0]).strip()
        line_parts = [p for p in line_parts if p]
    line1 = ", ".join(line_parts) or None
    if line1 and not re.search(r"\d", line1) and len(line1.split()) <= 2:
        line1 = None  # "Ok" / "wrong address" is not an address line
    return {"line1": line1, "landmark": landmark, "pincode": pincode}


# ----------------------------------------------------------------------------- main entry


def understand_rules(text: str, now: datetime | None = None) -> Understanding:
    """Pure rule-based understanding. Never calls the network."""
    t = text.strip()
    lang = detect_language(t)
    u = Understanding(intent="unknown", language=lang)
    low = t.lower()

    if t in {"👍", "👌", "✅", "🙏", "👍🏻", "👍🏽"}:
        u.intent = "yes"            # emoji-only confirmation
        return u
    if STOP_RX.search(t):
        u.intent, u.signals = "stop", ["stop"]
        return u

    u.day_offset = parse_day(t, now)
    u.slot = parse_slot(t)
    pin = extract_pincode(t)
    flags = {
        "abuse": bool(ABUSE_RX.search(t)),
        "discount": bool(DISCOUNT_RX.search(t)),
        "human": bool(HUMAN_RX.search(t)),
        "off_topic": bool(OFF_TOPIC_RX.search(t)),
        "refuse": bool(REFUSE_RX.search(t)),
        "prepaid": bool(PREPAID_RX.search(t)),
        "address": bool(pin) or (bool(ADDRESS_HINT_RX.search(t)) and ("," in t or bool(re.search(r"\d", t)))),
        "reschedule": u.day_offset is not None or u.slot is not None,
    }
    u.signals = [k for k, v in flags.items() if v]

    # Priority order (explainable): hard safety intents first, then concrete actions.
    if flags["discount"]:
        u.intent = "discount"            # never promise; offer re-attempt / return instead
    elif flags["refuse"] and not flags["reschedule"]:
        u.intent = "refuse"
    elif flags["address"] and not flags["reschedule"]:
        u.intent = "address"
    elif flags["prepaid"]:
        u.intent = "prepaid"
    elif flags["off_topic"] and u.slot is None:
        u.intent = "off_topic"           # "what's the score TODAY?" is not a reschedule
    elif flags["reschedule"]:
        u.intent = "reschedule"
    elif flags["human"]:
        u.intent = "human"
    elif flags["abuse"]:
        u.intent = "abuse"               # only if there is nothing actionable in the message
    elif flags["off_topic"]:
        u.intent = "off_topic"
    else:
        words = [w for w in re.findall(r"[\w\u0900-\u097F\u0B80-\u0BFF']+", low) if w not in FILLER_WORDS]
        yes = sum(w in YES_WORDS for w in words)
        no = sum(w in NO_WORDS for w in words)
        if words and len(words) <= 6 and yes and not no:
            u.intent = "yes"
        elif words and len(words) <= 6 and no and not yes:
            u.intent = "no"
    if u.intent == "address":
        u.pincode = pin
    return u


_DAY_WORDS = {"today": 0, "tomorrow": 1, "day_after_tomorrow": 2}
_WEEKDAY_NAMES = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def understand(text: str, context: str = "", names: list[str] | None = None,
               now: datetime | None = None, use_llm: bool = True,
               provider: str | None = None, model: str | None = None) -> Understanding:
    """Rules first; if they are unsure, ask the LLM with a MASKED copy of the message."""
    from . import llm
    from .pii import mask_text

    u = understand_rules(text, now)
    if u.intent != "unknown" or not use_llm:
        return u
    masked = mask_text(text, names)  # IMPORTANT: PII is removed before anything leaves our server
    if provider or model:  # benchmark / explicit choice
        result, cost = llm.classify(masked, context, provider=provider, model=model)
    else:                  # production: primary provider, then the other one
        result, cost = llm.classify_with_fallback(masked, context)
    u.llm_cost_inr = cost
    if not result:
        return u
    u.source = "llm"
    u.intent = result.get("intent", "unknown")
    u.signals.append(f"llm:{u.intent}")
    day = (result.get("day") or "").lower() if isinstance(result.get("day"), str) else ""
    if day in _DAY_WORDS:
        u.day_offset = _DAY_WORDS[day]
    elif day in _WEEKDAY_NAMES:
        u.day_offset = slots.weekday_to_offset(_WEEKDAY_NAMES.index(day), now)
    if result.get("slot") in slots.SLOTS:
        u.slot = result["slot"]
    if u.intent == "reschedule" and u.day_offset is None and u.slot is None:
        u.intent = "unknown"  # the LLM said "reschedule" but gave us nothing we can act on
    if u.language is None and result.get("language") in {"en", "hinglish", "hi", "ta"}:
        u.language = result["language"]
    if u.intent == "address":  # values always come from the local parser, never the LLM
        u.pincode = extract_pincode(text)
    return u
