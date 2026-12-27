"""
writeback.py: executes ONE agent action against the TMS, exactly once (M2 + M4).

Input:  a DB session, a TMSClient, the conversation, and an agent Action.
Output: WriteResult(status, data) where status is one of
        succeeded  the TMS applied it (or had already applied it)
        rejected   the TMS gave a definite "no" (422 Sunday, pincode not serviceable ...)
        unknown    we never got an answer, even after retries and a read-back check

How "no double re-attempts" is guaranteed: three layers.
  1. Our ledger (tms_writes): if this NDR+action already succeeded, we do NOT call the TMS again.
  2. Idempotency-Key: the key is derived from the NDR, not random, so a retry, a duplicate
     request, or a second server instance all send the SAME key, and the TMS dedupes.
  3. Read-back verify: if every retry failed (e.g. the TMS applied the write but the response
     was lost), we GET the shipment and check whether the change is already there.

When do we mint a NEW key? Only after a definite rejection (4xx), because then we know the
TMS did not apply anything. If the result is unknown we keep the old key forever.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from .agent import Action
from .db import Conversation, TimelineEvent, TmsWrite, utcnow
from .tms_client import TMSClient, TMSError

log = logging.getLogger("writeback")


@dataclass
class WriteResult:
    status: str               # succeeded | rejected | unknown
    data: dict
    error_code: str | None = None


def timeline(session: Session, conv: Conversation, event: str, **detail) -> None:
    session.add(TimelineEvent(awb=conv.awb, conversation_id=conv.id, event=event, detail=detail))


def _key_for(session: Session, conv: Conversation, kind: str) -> tuple[str, TmsWrite | None]:
    """Pick the Idempotency-Key for this NDR+action (see module docstring)."""
    base = f"ndr-rescue:{conv.ndr_id}:{conv.awb}:{kind}"
    rows = session.scalars(select(TmsWrite).where(TmsWrite.idempotency_key.like(base + "%"))
                           .order_by(TmsWrite.id)).all()
    for r in rows:
        if r.status in ("succeeded", "pending", "unknown"):
            return r.idempotency_key, r      # reuse: it may already be applied on the TMS side
    return (base if not rows else f"{base}:v{len(rows) + 1}"), None


def _send(client: TMSClient, conv: Conversation, act: Action, key: str) -> dict:
    p = act.payload
    if act.kind == "reattempt":
        return client.reattempt(conv.awb, p["date"], p["slot"], note="Rescheduled by customer on chat", key=key)
    if act.kind == "address":
        return client.update_address(conv.awb, p["line1"], p["landmark"], p["city"], p["pincode"], key=key)
    if act.kind == "prepaid":
        return client.switch_to_prepaid(conv.awb, key=key)
    if act.kind == "rto":
        return client.confirm_rto(conv.awb, p.get("reason", "Customer refused"), key=key)
    if act.kind == "opt_out":
        return client.opt_out(conv.awb, key=key)
    raise ValueError(act.kind)


def already_applied(act: Action, shipment: dict) -> bool:
    """Does the shipment we just read already reflect this action?"""
    p = act.payload
    if act.kind == "reattempt":
        na = shipment.get("next_attempt") or {}
        return na.get("date") == p["date"] and na.get("slot") == p["slot"]
    if act.kind == "address":
        a = shipment.get("address") or {}
        return a.get("pincode") == p["pincode"] and a.get("line1") == p["line1"]
    if act.kind == "prepaid":
        return str(shipment.get("payment_mode", "")).upper().startswith("PREPAID")
    if act.kind == "rto":
        return "RTO" in str(shipment.get("status", "")).upper()
    if act.kind == "opt_out":
        return bool(shipment.get("opted_out"))
    return False


def execute(session: Session, client: TMSClient, conv: Conversation, act: Action) -> WriteResult:
    key, row = _key_for(session, conv, act.kind)
    if row and row.status == "succeeded":
        timeline(session, conv, "TMS_WRITE_SKIPPED_DUPLICATE", action=act.kind, idempotency_key=key)
        return WriteResult("succeeded", row.response)

    if row is None:
        row = TmsWrite(idempotency_key=key, awb=conv.awb, action=act.kind, payload=act.payload, attempts=0, response={})
        session.add(row)
    row.attempts += 1
    row.status, row.updated_at = "pending", utcnow()
    session.flush()  # the "pending" row exists BEFORE we call the TMS (crash-safe)
    timeline(session, conv, "TMS_WRITE_SENT", action=act.kind, payload=act.payload, idempotency_key=key)

    try:
        data = _send(client, conv, act, key)
        row.status, row.response = "succeeded", data
        timeline(session, conv, "TMS_WRITE_SUCCEEDED", action=act.kind, tms_status=data.get("status"))
        return WriteResult("succeeded", data)
    except TMSError as err:
        if not err.retryable:
            row.status, row.response = "rejected", {"code": err.code, "message": err.message}
            timeline(session, conv, "TMS_WRITE_REJECTED", action=act.kind, code=err.code, message=err.message)
            return WriteResult("rejected", row.response, err.code)
        timeline(session, conv, "TMS_WRITE_NO_RESPONSE", action=act.kind, error=err.message)

    # Every retry failed. Did the write land anyway? Read the shipment back and check.
    try:
        shipment = client.get_shipment(conv.awb)
        if already_applied(act, shipment):
            row.status, row.response = "succeeded", {"verified_by_read": True, "status": shipment.get("status")}
            timeline(session, conv, "TMS_WRITE_VERIFIED", action=act.kind)
            return WriteResult("succeeded", row.response)
    except TMSError:
        pass
    row.status = "unknown"
    timeline(session, conv, "TMS_WRITE_UNKNOWN", action=act.kind, note="will retry with the same key")
    return WriteResult("unknown", {}, "UNKNOWN")
