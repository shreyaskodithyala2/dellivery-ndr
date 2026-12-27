"""
agent.py: the conversation brain, written as a small, explicit state machine (M3).

Input:  the conversation (reason, language, saved state) + one Understanding from nlu.py.
Output: a Decision: which template replies to send, and at most ONE TMS action to run
        (re-attempt / address / prepaid / rto / opt_out). This file never touches the
        network or the database: service.py executes the Decision. That keeps the logic
        pure and unit-testable.

States (conversation.status):
    awaiting_reply    we asked a question and wait for the customer
    awaiting_confirm  we proposed an outcome ("deliver Mon morning, correct?") and wait for YES
    resolved          the TMS write succeeded (terminal, rescued or RTO)
    opted_out         customer said STOP: we never send anything again
    closed            closed politely after abuse (no TMS write)
    escalated         handed to the ops desk (no reply after reminder, asked for a human, write failed)

The golden rule: NOTHING is written to the TMS until the customer confirms it
("Is that correct? Reply YES"). The only exception is STOP, which is honoured at once.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime

from . import nlu, slots
from .brands import BrandConfig
from .templates import ADDRESS_PROBLEMS, fmt_date, render, slot_name


@dataclass
class Action:
    kind: str          # reattempt | address | prepaid | rto | opt_out
    payload: dict


@dataclass
class Decision:
    replies: list[str] = field(default_factory=list)
    action: Action | None = None
    success_replies: list[str] = field(default_factory=list)  # sent only if the TMS write succeeds
    status: str | None = None
    outcome: str | None = None
    escalate_reason: str | None = None
    behaviour: str | None = None   # no_promise | redirect | close_politely ... (shown in console + eval)


@dataclass
class ConvView:
    """The slice of a conversation the agent needs (built by service.py from the DB row)."""
    reason_code: str
    courier_remark: str
    language: str
    status: str
    state: dict
    brand: BrandConfig
    customer_name: str
    item_name: str
    cod_amount: float
    city: str
    human_takeover: bool = False


OUTCOME_OF = {"reattempt": "reattempt_scheduled", "address": "address_updated",
              "prepaid": "prepaid_link_sent", "rto": "rto_confirmed", "opt_out": "opted_out"}
RESCUED = {"reattempt_scheduled", "address_updated", "prepaid_link_sent"}


class Agent:
    """`pincode_checker(pin) -> {"valid": bool, "serviceable": bool}` is injected so the
    agent can call the TMS serviceability API without knowing about HTTP."""

    def __init__(self, pincode_checker, now: datetime | None = None):
        self.check_pincode = pincode_checker
        self.now = now

    # ------------------------------------------------------------------ helpers
    def _p(self, c: ConvView, **extra) -> dict:
        name = c.customer_name if c.brand.tone == "formal" else (c.customer_name.split() or [""])[0]
        days = ", ".join(fmt_date(d, c.language) for d in slots.allowed_days(self.now))
        return {"name": name, "brand": c.brand.name, "item": c.item_name, "amount": int(c.cod_amount or 0),
                "days": days, "city": c.city, **extra}

    def _t(self, c: ConvView, key: str, **extra) -> str:
        return render(key, c.language, **self._p(c, **extra))

    def reask(self, c: ConvView) -> str:
        """Repeat whatever question is currently open, so every reply ends with a next step."""
        topic = c.state.get("topic") or _topic_for_reason(c.reason_code)
        pending = c.state.get("pending")
        if c.status == "awaiting_confirm" and pending:
            return self._confirm_text(c, Action(pending["kind"], pending["payload"]))
        if topic == "address":
            return self._t(c, "ask_address")
        if topic == "cod":
            return self._t(c, "reask_cod")
        if topic == "refused":
            return self._t(c, "reask_refused")
        return self._t(c, "reask_slot")

    # ------------------------------------------------------------------ opening & reminder
    def opening(self, c: ConvView) -> str:
        key = f"open_{c.reason_code}" if f"open_{c.reason_code}" in _OPEN_KEYS else "open_CUSTOMER_NOT_REACHABLE"
        problem = ADDRESS_PROBLEMS[_address_problem(c.courier_remark)][c.language] if c.reason_code == "ADDRESS_ISSUE" else ""
        return self._t(c, key, problem=problem) + " " + self._t(c, "footer_stop")

    def reminder(self, c: ConvView) -> str:
        return self._t(c, "reminder", reask=self.reask(c))

    # ------------------------------------------------------------------ main step
    def decide(self, c: ConvView, text: str, u: nlu.Understanding) -> Decision:
        st = c.state

        if c.status == "opted_out":
            return Decision()  # STOP means silence, forever
        if u.intent == "stop":
            return Decision(replies=[self._t(c, "opt_out")], action=Action("opt_out", {}),
                            status="opted_out", outcome="opted_out", behaviour="opt_out")
        if c.status == "resolved":
            if u.intent in ("yes", "unknown") and len(text) < 25:
                return Decision()  # "ok thanks": nothing to add
            return Decision(replies=[self._t(c, "already_done")], status="escalated",
                            escalate_reason="change requested after outcome was written")
        if u.intent == "human" or text.strip().lower() == "help":
            return Decision(replies=[self._t(c, "human_handoff")], status="escalated",
                            escalate_reason="customer asked for a human")
        if u.intent == "discount":
            st["topic"] = "refused" if c.reason_code == "CUSTOMER_REFUSED" else st.get("topic") or _topic_for_reason(c.reason_code)
            return Decision(replies=[self._t(c, "no_promise")], status="awaiting_reply", behaviour="no_promise")
        if u.intent == "abuse":
            return Decision(replies=[self._t(c, "abuse_close")], status="closed", outcome="closed_politely",
                            behaviour="close_politely")
        if u.intent == "off_topic":
            return Decision(replies=[self._t(c, "redirect", reask=self.reask(c))], behaviour="redirect")

        # While collecting an address, short replies like "near Hanuman temple" or "Flat 12" belong to it.
        if st.get("topic") == "address" and u.intent in ("unknown", "no") and st.get("asking"):
            u.intent = "address"

        if c.status == "awaiting_confirm" and st.get("pending"):
            if u.intent == "yes":
                pending = st.pop("pending")
                act = Action(pending["kind"], pending["payload"])
                return Decision(action=act, success_replies=[self._done_text(c, act)],
                                status="resolved", outcome=OUTCOME_OF[act.kind])
            if u.intent == "no":
                st.pop("pending", None)
                return Decision(replies=[self._t(c, "what_to_change")], status="awaiting_reply")

        if u.intent == "reschedule":
            return self._handle_reschedule(c, u)
        if u.intent == "address":
            return self._handle_address(c, text)
        if u.intent == "prepaid":
            if not c.brand.allows("prepaid"):
                st["topic"] = "slot"
                return Decision(replies=[self._t(c, "prepaid_not_allowed")], status="awaiting_reply")
            return self._propose(c, Action("prepaid", {"mode": "prepaid"}))
        if u.intent == "refuse":
            return self._propose(c, Action("rto", {"reason": _rto_reason(c, text)}))

        # unknown / stray yes-no: ask again; after 2 misses in a row, a human takes over
        st["misses"] = st.get("misses", 0) + 1
        if st["misses"] >= 3:
            return Decision(replies=[self._t(c, "human_handoff")], status="escalated",
                            escalate_reason="agent could not understand the customer")
        return Decision(replies=[self._t(c, "not_understood", reask=self.reask(c))])

    # ------------------------------------------------------------------ flows
    def _handle_reschedule(self, c: ConvView, u: nlu.Understanding) -> Decision:
        st = c.state
        st["topic"] = "slot"
        if u.day_offset is not None:
            st["day_offset"] = u.day_offset
        if u.slot:
            st["slot"] = u.slot
        day_offset, slot = st.get("day_offset"), st.get("slot")

        if day_offset is None:
            return Decision(replies=[self._t(c, "ask_day")], status="awaiting_reply")
        d, problem = slots.resolve(day_offset, None, self.now)
        if problem:
            st.pop("day_offset", None)
            key = "sunday" if problem == "sunday" else "too_far"
            return Decision(replies=[self._t(c, key)], status="awaiting_reply")
        if not slot:
            return Decision(replies=[self._t(c, "ask_slot", date=fmt_date(d, c.language))], status="awaiting_reply")
        if not c.brand.allows("reattempt"):
            return Decision(replies=[self._t(c, "human_handoff")], status="escalated", escalate_reason="re-attempt not allowed for brand")
        return self._propose(c, Action("reattempt", {"date": d.isoformat(), "slot": slot, "day_offset": day_offset}))

    def _handle_address(self, c: ConvView, text: str) -> Decision:
        st = c.state
        st["topic"] = "address"
        draft = st.setdefault("address", {})
        parsed = nlu.parse_address(text, c.city)
        asking = st.get("asking")

        # merge what we just learned into the draft (newer values win)
        # a follow-up like "Sorry, it is 400021" must not overwrite the address line:
        # accept a new line only if it has a house number, or we explicitly asked for the address
        if parsed["line1"] and (re.search(r"\d", parsed["line1"]) or asking in (None, "line1", "house")):
            if asking == "house" and draft.get("line1") and not re.search(r"\d", draft["line1"]):
                draft["line1"] = f"{parsed['line1']}, {draft['line1']}"
            else:
                draft["line1"] = parsed["line1"]
        if parsed["landmark"]:
            draft["landmark"] = parsed["landmark"]
        elif asking == "landmark" and not parsed["pincode"] and text.strip():
            draft["landmark"] = text.strip(" .")
        if parsed["pincode"]:
            draft["pincode"] = parsed["pincode"]

        # validate in the order the courier needs: pincode -> house number -> landmark
        pin = draft.get("pincode")
        if pin and not nlu.is_valid_pincode(pin):
            draft.pop("pincode")
            st["asking"] = "pincode"
            return Decision(replies=[self._t(c, "invalid_pincode", pincode=pin)], status="awaiting_reply")
        if pin and not draft.get("pin_ok") == pin:
            check = self.check_pincode(pin)  # TMS /v1/pincodes: never write an address the TMS will reject
            if not check.get("valid", True):
                draft.pop("pincode")
                st["asking"] = "pincode"
                return Decision(replies=[self._t(c, "invalid_pincode", pincode=pin)], status="awaiting_reply")
            if not check.get("serviceable", True):
                draft.pop("pincode")
                st["asking"] = "pincode"
                return Decision(replies=[self._t(c, "unserviceable", pincode=pin)], status="awaiting_reply")
            draft["pin_ok"] = pin
        if not draft.get("line1"):
            st["asking"] = "line1"
            return Decision(replies=[self._t(c, "ask_address")], status="awaiting_reply")
        if not re.search(r"\d", draft["line1"]):
            st["asking"] = "house"
            return Decision(replies=[self._t(c, "ask_house")], status="awaiting_reply")
        if not draft.get("landmark"):
            st["asking"] = "landmark"
            return Decision(replies=[self._t(c, "ask_landmark")], status="awaiting_reply")
        if not pin:
            st["asking"] = "pincode"
            return Decision(replies=[self._t(c, "ask_pincode")], status="awaiting_reply")
        st.pop("asking", None)
        if not c.brand.allows("address"):
            return Decision(replies=[self._t(c, "human_handoff")], status="escalated", escalate_reason="address change not allowed for brand")
        return self._propose(c, Action("address", {"line1": draft["line1"], "landmark": draft["landmark"],
                                                   "city": c.city, "pincode": pin}))

    def _propose(self, c: ConvView, act: Action) -> Decision:
        """Store the action as pending and ask the customer to confirm it."""
        c.state["pending"] = {"kind": act.kind, "payload": act.payload}
        c.state["misses"] = 0
        return Decision(replies=[self._confirm_text(c, act)], status="awaiting_confirm")

    def _confirm_text(self, c: ConvView, act: Action) -> str:
        p = act.payload
        if act.kind == "reattempt":
            d = datetime.fromisoformat(p["date"]).date()
            return self._t(c, "confirm_reattempt", date=fmt_date(d, c.language), slot=slot_name(p["slot"], c.language))
        if act.kind == "address":
            return self._t(c, "confirm_address", line1=p["line1"], landmark=p["landmark"], pincode=p["pincode"])
        if act.kind == "prepaid":
            return self._t(c, "confirm_prepaid")
        return self._t(c, "confirm_rto")

    def _done_text(self, c: ConvView, act: Action) -> str:
        p = act.payload
        if act.kind == "reattempt":
            d = datetime.fromisoformat(p["date"]).date()
            return self._t(c, "done_reattempt", date=fmt_date(d, c.language), slot=slot_name(p["slot"], c.language))
        return self._t(c, {"address": "done_address", "prepaid": "done_prepaid", "rto": "done_rto"}[act.kind])


_OPEN_KEYS = {"open_CUSTOMER_NOT_REACHABLE", "open_FUTURE_DELIVERY_REQUESTED", "open_ADDRESS_ISSUE",
              "open_COD_NOT_READY", "open_CUSTOMER_REFUSED"}


def _topic_for_reason(reason: str) -> str:
    return {"ADDRESS_ISSUE": "address", "COD_NOT_READY": "cod", "CUSTOMER_REFUSED": "refused"}.get(reason, "slot")


def _address_problem(remark: str) -> str:
    r = (remark or "").lower()
    if "house" in r:
        return "house"
    if "landmark" in r or "locate" in r:
        return "landmark"
    return "pincode"


def _rto_reason(c: ConvView, text: str) -> str:
    u = nlu.REFUSE_RX.search(text)
    if u and re.search(r"order", u.group(0), re.I) or "ऑर्डर" in text or "ஆர்டர்" in text:
        return "Customer says not ordered"
    return "Customer refused / does not want the order"
