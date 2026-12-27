"""
service.py: the orchestrator. Glues DB + TMS + NLU + agent together.

Every entry point (eval hooks, customer web chat, ops console, cron tick, webhook)
calls one of these functions, so all channels behave identically:

  start_conversation(session, ndr, tms_key, source)  -> Conversation  (sends the opening)
  handle_customer_message(session, conv_id, text)    -> list[str]     (agent replies, after any TMS write)
  human_send / set_takeover                           -> ops actions (M5)
  run_reminders(session)                              -> one reminder, then hand to ops (M3)
  run_intake(session, client)                         -> poll the TMS NDR feed (architecture: polling)
  metrics(session)                                    -> numbers for the console (M5) and the eval (G1)

Concurrency: handle_customer_message locks the conversation row (SELECT ... FOR UPDATE),
so two messages arriving at once for the same customer are processed one after the other.
"""
from __future__ import annotations

import logging
import statistics
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import nlu
from .agent import RESCUED, Action, Agent, ConvView
from .brands import get_brand
from .config import settings
from .db import KV, Conversation, Message, OptOut, TimelineEvent, TmsWrite, utcnow
from .pii import opt_out_key
from .tms_client import TMSClient, TMSError
from .writeback import execute, timeline

log = logging.getLogger("service")

LANG_FROM_TMS = {"hi": "hi", "ta": "ta", "en": "en", "hinglish": "hinglish"}


# ----------------------------------------------------------------------------- helpers

def _aware(dt: datetime | None) -> datetime | None:
    """SQLite returns naive datetimes; treat them as UTC so arithmetic works on both DBs."""
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _view(conv: Conversation, state: dict) -> ConvView:
    return ConvView(reason_code=conv.reason_code, courier_remark=conv.courier_remark, language=conv.language,
                    status=conv.status, state=state, brand=get_brand(conv.brand), customer_name=conv.customer_name,
                    item_name=conv.item_name, cod_amount=conv.cod_amount, city=(conv.address or {}).get("city", ""),
                    human_takeover=conv.human_takeover)


def client_for(conv: Conversation) -> TMSClient:
    return TMSClient(conv.tms_api_key or settings.tms_api_key)


def _agent_for(conv: Conversation, now: datetime | None = None) -> Agent:
    client = client_for(conv)

    def checker(pin: str) -> dict:
        try:
            return client.check_pincode(pin)
        except TMSError:
            return {"valid": True, "serviceable": True}  # TMS down: the address write itself will still be validated
    return Agent(checker, now=now)


def _say(session: Session, conv: Conversation, texts: list[str], sender: str = "agent") -> None:
    now = utcnow()
    for t in texts:
        session.add(Message(conversation_id=conv.id, sender=sender, text=t, created_at=now))
    if texts:
        conv.last_agent_at = now
        timeline(session, conv, "AGENT_MESSAGE_SENT" if sender == "agent" else "HUMAN_MESSAGE_SENT", count=len(texts))


def _optout_key(awb: str, phone: str) -> str:
    return opt_out_key(awb, phone, settings.opt_out_scope)


def is_opted_out(session: Session, awb: str, phone: str) -> bool:
    return session.get(OptOut, _optout_key(awb, phone)) is not None


# ----------------------------------------------------------------------------- start

def start_conversation(session: Session, ndr: dict, tms_key: str, source: str, now: datetime | None = None) -> Conversation:
    """Create the conversation for one NDR event and send the opening message."""
    customer, address = ndr.get("customer") or {}, ndr.get("address") or {}
    brand = get_brand(ndr.get("brand", ""))
    lang = brand.pick_language(LANG_FROM_TMS.get(customer.get("preferred_language") or "", "en"))
    items = ndr.get("items") or [{}]
    conv = Conversation(
        source=source, tms_api_key=tms_key, ndr_id=ndr["ndr_id"], awb=ndr["awb"], brand=ndr.get("brand", ""),
        reason_code=ndr.get("reason_code", "CUSTOMER_NOT_REACHABLE"), courier_remark=ndr.get("courier_remark", ""),
        attempt_no=ndr.get("attempt_no", 1), attempted_at=_parse_ts(ndr.get("attempted_at")),
        cod_amount=ndr.get("cod_amount") or 0, item_name=items[0].get("name", "order"),
        customer_name=customer.get("name", ""), customer_phone=customer.get("phone", ""), address=address,
        language=lang, status="awaiting_reply", state={},
    )
    session.add(conv)
    session.flush()
    timeline(session, conv, "NDR_RECEIVED", reason=conv.reason_code, attempt_no=conv.attempt_no, source=source)

    if is_opted_out(session, conv.awb, conv.customer_phone):  # STOP is forever (see OPT_OUT_SCOPE)
        conv.status, conv.outcome = "opted_out", "opted_out"
        timeline(session, conv, "SKIPPED_OPTED_OUT")
        return conv

    _say(session, conv, [_agent_for(conv, now).opening(_view(conv, {}))])
    timeline(session, conv, "CONVERSATION_STARTED", language=lang)
    return conv


# ----------------------------------------------------------------------------- customer message

def handle_customer_message(session: Session, conv_id: str, text: str, now: datetime | None = None,
                            use_llm: bool = True) -> list[str]:
    conv = session.scalars(select(Conversation).where(Conversation.id == conv_id).with_for_update()).one()
    text = (text or "").strip()[:2000]
    session.add(Message(conversation_id=conv.id, sender="customer", text=text))
    conv.last_customer_at = utcnow()
    timeline(session, conv, "CUSTOMER_MESSAGE_RECEIVED", chars=len(text))

    if conv.status == "opted_out":
        return []
    if conv.human_takeover:  # ops is driving: the bot stays silent and writes nothing
        timeline(session, conv, "WAITING_FOR_HUMAN")
        return []

    u = nlu.understand(text, context=f"failure={conv.reason_code}; status={conv.status}",
                       names=[conv.customer_name], now=now, use_llm=use_llm)
    if u.source == "llm" or u.llm_cost_inr:
        conv.llm_calls += 1
        conv.llm_cost_inr += u.llm_cost_inr
    if u.language:
        conv.language = get_brand(conv.brand).pick_language(u.language)
    timeline(session, conv, "UNDERSTOOD", intent=u.intent, language=conv.language, source=u.source, signals=u.signals)

    state = dict(conv.state or {})
    agent = _agent_for(conv, now)
    view = _view(conv, state)
    d = agent.decide(view, text, u)
    replies = list(d.replies)

    if d.behaviour:
        timeline(session, conv, "BEHAVIOUR", behaviour=d.behaviour)
    if d.action:
        if d.action.kind == "opt_out":  # record locally FIRST: we stop messaging even if the TMS is down
            key = _optout_key(conv.awb, conv.customer_phone)
            if not session.get(OptOut, key):
                session.add(OptOut(phone_hash=key))
        timeline(session, conv, "CUSTOMER_CONFIRMED" if d.action.kind != "opt_out" else "OPT_OUT_REQUESTED",
                 action=d.action.kind)
        result = execute(session, client_for(conv), conv, d.action)
        if result.status == "succeeded" or d.action.kind == "opt_out":
            replies += d.success_replies
        elif result.status == "rejected":
            d = _on_rejected(agent, view, state, d.action, result.error_code)
            replies += d.replies
        else:
            replies.append(agent._t(view, "write_failed"))
            d.status, d.outcome, d.escalate_reason = "escalated", None, "TMS write result unknown"

    if d.status:
        conv.status = d.status
    if d.outcome:
        conv.outcome = d.outcome
        if d.action:
            conv.outcome_detail = d.action.payload
    if conv.status in ("resolved", "opted_out", "closed") and conv.resolved_at is None:
        conv.resolved_at = utcnow()
    if d.escalate_reason:
        timeline(session, conv, "ESCALATED_TO_OPS", reason=d.escalate_reason)
    conv.state = state  # reassign so SQLAlchemy notices the JSON change
    _say(session, conv, replies)
    return replies


def _on_rejected(agent: Agent, view: ConvView, state: dict, act: Action, code: str | None):
    """The TMS said a definite no. Turn it into a helpful next question."""
    from .agent import Decision
    if act.kind == "reattempt" and code in ("SUNDAY", "OUT_OF_WINDOW", "INVALID_DATE", "DATE_OUT_OF_RANGE"):
        state.pop("day_offset", None)
        return Decision(replies=[agent._t(view, "sunday" if code == "SUNDAY" else "too_far")], status="awaiting_reply")
    if act.kind == "address" and code in ("NOT_SERVICEABLE", "INVALID_PINCODE"):
        state.get("address", {}).pop("pincode", None)
        state.get("address", {}).pop("pin_ok", None)
        return Decision(replies=[agent._t(view, "unserviceable", pincode=act.payload.get("pincode"))], status="awaiting_reply")
    return Decision(replies=[agent._t(view, "write_failed")], status="escalated", escalate_reason=f"TMS rejected: {code}")


# ----------------------------------------------------------------------------- ops (human takeover)

def set_takeover(session: Session, conv_id: str, on: bool, who: str = "ops") -> Conversation:
    conv = session.scalars(select(Conversation).where(Conversation.id == conv_id).with_for_update()).one()
    conv.human_takeover = on
    if on and conv.status not in ("resolved", "opted_out"):
        conv.status = "escalated"
    elif not on and conv.status == "escalated":
        conv.status = "awaiting_reply"
    timeline(session, conv, "HUMAN_TAKEOVER" if on else "HUMAN_RELEASED", by=who)
    return conv


def human_send(session: Session, conv_id: str, text: str) -> None:
    conv = session.scalars(select(Conversation).where(Conversation.id == conv_id).with_for_update()).one()
    if conv.status == "opted_out":
        raise ValueError("customer opted out: messaging is blocked")
    if not conv.human_takeover:
        conv.human_takeover = True
        timeline(session, conv, "HUMAN_TAKEOVER", by="ops (auto on first message)")
    _say(session, conv, [text.strip()[:2000]], sender="human")


# ----------------------------------------------------------------------------- jobs

def run_reminders(session: Session, now: datetime | None = None) -> dict:
    """One reminder after REMINDER_AFTER_MIN of silence; hand to ops after ESCALATE_AFTER_MIN more."""
    now = now or utcnow()
    sent = escalated = 0
    rows = session.scalars(select(Conversation).where(
        Conversation.status.in_(["awaiting_reply", "awaiting_confirm"]),
        Conversation.human_takeover.is_(False)).limit(500)).all()
    for conv in rows:
        last_agent, last_cust = _aware(conv.last_agent_at), _aware(conv.last_customer_at)
        silent = last_agent and (last_cust is None or last_cust < last_agent)
        if not silent:
            continue
        if conv.reminders_sent == 0 and now - last_agent >= timedelta(minutes=settings.reminder_after_min):
            agent = _agent_for(conv)
            _say(session, conv, [agent.reminder(_view(conv, dict(conv.state or {})))])
            conv.reminders_sent = 1
            timeline(session, conv, "REMINDER_SENT")
            sent += 1
        elif conv.reminders_sent >= 1 and now - last_agent >= timedelta(minutes=settings.escalate_after_min):
            conv.status, conv.outcome = "escalated", "no_reply"
            timeline(session, conv, "ESCALATED_TO_OPS", reason="no reply after one reminder")
            escalated += 1
    return {"reminders_sent": sent, "escalated": escalated}


def run_intake(session: Session, client: TMSClient, max_new: int | None = None, time_budget_s: float = 40.0) -> dict:
    """Poll GET /v1/ndr page by page (cursor saved in KV) and start conversations for new NDRs.
    Polling is the source of truth because the TMS webhook drops events (kick-off call)."""
    max_new = max_new or settings.intake_max_new_per_tick
    kv = session.get(KV, "intake_page") or KV(key="intake_page", value="1")
    session.add(kv)
    page, started, pages, t0 = int(kv.value or 1), 0, 0, time.time()
    while page and started < max_new and time.time() - t0 < time_budget_s:
        data = client.list_ndrs(status="open", page=page)
        pages += 1
        for ndr in data.get("data", []):
            if started >= max_new:
                break
            exists = session.scalar(select(func.count()).select_from(Conversation)
                                    .where(Conversation.ndr_id == ndr["ndr_id"], Conversation.source != "eval"))
            if not exists:
                start_conversation(session, ndr, client.api_key, source="intake")
                started += 1
        page = data.get("next_page") if started < max_new else page
        kv.value = str(page or 1)
    return {"started": started, "pages_read": pages, "next_page": kv.value}


def retry_unknown_writes(session: Session) -> int:
    """Writes whose outcome was unknown are re-sent with the SAME Idempotency-Key (safe)."""
    fixed = 0
    for w in session.scalars(select(TmsWrite).where(TmsWrite.status == "unknown").limit(20)).all():
        conv = session.scalar(select(Conversation).where(Conversation.awb == w.awb).order_by(Conversation.created_at.desc()))
        if conv and execute(session, client_for(conv), conv, Action(w.action, w.payload)).status == "succeeded":
            fixed += 1
    return fixed


# ----------------------------------------------------------------------------- metrics (M5, G1)

def metrics(session: Session) -> dict:
    convs = session.scalars(select(Conversation).where(Conversation.source != "eval")).all() \
        if session.scalar(select(func.count()).select_from(Conversation).where(Conversation.source != "eval")) \
        else session.scalars(select(Conversation)).all()
    contacted = [c for c in convs if c.last_agent_at]
    replied = [c for c in convs if c.last_customer_at]
    resolved = [c for c in convs if c.outcome in RESCUED | {"rto_confirmed", "opted_out", "closed_politely"}]
    rescued = [c for c in convs if c.outcome in RESCUED]
    ttr = [(_aware(c.resolved_at) - _aware(c.created_at)).total_seconds() / 60 for c in resolved if c.resolved_at]
    first_touch = [(_aware(c.created_at) - _aware(c.attempted_at)).total_seconds() / 60
                   for c in contacted if c.attempted_at]
    cost = sum(c.llm_cost_inr for c in convs)
    by_outcome: dict[str, int] = {}
    for c in convs:
        by_outcome[c.outcome or c.status] = by_outcome.get(c.outcome or c.status, 0) + 1
    return {
        "total": len(convs), "contacted": len(contacted), "replied": len(replied), "resolved": len(resolved),
        "rescued": len(rescued), "rescued_pct": round(100 * len(rescued) / len(contacted), 1) if contacted else 0.0,
        "rto_confirmed": sum(c.outcome == "rto_confirmed" for c in convs),
        "escalated": sum(c.status == "escalated" for c in convs),
        "human_takeovers": sum(c.human_takeover for c in convs),
        "opted_out": sum(c.status == "opted_out" for c in convs),
        "median_time_to_resolve_min": round(statistics.median(ttr), 1) if ttr else None,
        "contacted_within_30_min_pct": round(100 * sum(m <= 30 for m in first_touch) / len(first_touch), 1) if first_touch else None,
        "llm_calls": sum(c.llm_calls for c in convs),
        "llm_cost_inr": round(cost, 4),
        "cost_per_rescued_inr": round(cost / len(rescued), 4) if rescued else None,
        "by_outcome": by_outcome,
    }


def conversation_detail(session: Session, conv_id: str) -> dict:
    conv = session.get(Conversation, conv_id)
    msgs = session.scalars(select(Message).where(Message.conversation_id == conv_id).order_by(Message.id)).all()
    events = session.scalars(select(TimelineEvent).where(TimelineEvent.awb == conv.awb).order_by(TimelineEvent.id)).all()
    writes = session.scalars(select(TmsWrite).where(TmsWrite.awb == conv.awb).order_by(TmsWrite.id)).all()
    return {"conversation": conv, "messages": msgs, "timeline": events, "writes": writes}
