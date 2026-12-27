"""
main.py: the FastAPI app: every HTTP route lives here.

Routes (grouped by who calls them):
  Graders   POST /api/eval/conversations                 start a conversation for an AWB   (env flag EVAL_HOOKS_ENABLED)
            POST /api/eval/conversations/{id}/messages    one customer message -> agent replies (after TMS write-back)
  Customer  GET  /chat/{id}?t=token                       WhatsApp-style web chat page
            GET/POST /api/chat/{id}/messages              chat page polls / sends
  Ops desk  GET  /console                                 ops console page (M5)
            GET  /api/ops/conversations[?filters]         live list
            GET  /api/ops/conversations/{id}              messages + per-shipment timeline + TMS writes
            POST /api/ops/conversations/{id}/takeover | release | messages
            GET  /api/ops/metrics                         contacted, resolved, rescued %, time to resolve, Rs/rescue
            POST /api/ops/demo                            create a fresh sandbox NDR and start a chat for it
  Machines  GET|POST /api/jobs/tick                       cron: poll NDR feed, reminders, retry unknown writes
            POST /api/webhooks/tms                        TMS push (ndr.created): best-effort, polling is the backup

Each request gets one DB transaction: committed on success, rolled back on error.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Iterator

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from . import service
from .config import settings
from .db import Conversation, Message, SessionLocal, init_db
from .logging_setup import setup_logging
from .pii import mask_phone_for_display
from .tms_client import TMSClient, TMSError

setup_logging()
log = logging.getLogger("api")
STATIC = Path(__file__).resolve().parent.parent / "static"

app = FastAPI(title="Dellivery NDR Rescue", version="1.0.0")
_db_ready = False


def get_db() -> Iterator[Session]:
    global _db_ready
    if not _db_ready:  # create tables on the first request of a cold start
        init_db()
        _db_ready = True
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def require_ops(x_ops_token: str | None = Header(default=None)) -> None:
    if settings.ops_token and x_ops_token != settings.ops_token:
        raise HTTPException(401, "ops token required")


@app.exception_handler(404)
def not_found(request: Request, _exc):
    return JSONResponse(status_code=404, content={"detail": "Not Found", "path": request.url.path})


@app.exception_handler(TMSError)
def tms_error_handler(_: Request, exc: TMSError):
    return JSONResponse(status_code=502, content={"error": "tms_unavailable", "detail": exc.message})


# ----------------------------------------------------------------------------- pages & health

@app.get("/", include_in_schema=False)
def root():
    return RedirectResponse("/console")


@app.get("/console", include_in_schema=False)
def console_page():
    return FileResponse(STATIC / "console.html")


@app.get("/chat/{conv_id}", include_in_schema=False)
def chat_page(conv_id: str):
    return FileResponse(STATIC / "chat.html")


@app.get("/health")
def health(db: Session = Depends(get_db)):
    db.execute(select(1))
    return {"ok": True, "eval_hooks": settings.eval_hooks_enabled, "llm": settings.llm_provider}


# ----------------------------------------------------------------------------- eval hooks (graders)

class StartIn(BaseModel):
    awb: str
    tms_api_key: str


class MessageIn(BaseModel):
    text: str = Field(max_length=2000)


def _eval_guard():
    if not settings.eval_hooks_enabled:
        raise HTTPException(404, "eval hooks disabled")


@app.post("/api/eval/conversations")
def eval_start(body: StartIn, db: Session = Depends(get_db)):
    _eval_guard()
    ndr = TMSClient(body.tms_api_key).get_ndr_by_awb(body.awb)
    if not ndr:
        raise HTTPException(404, f"no NDR for awb {body.awb}")
    conv = service.start_conversation(db, ndr, body.tms_api_key, source="eval")
    db.flush()
    texts = db.scalars(select(Message.text).where(Message.conversation_id == conv.id).order_by(Message.id)).all()
    return {"conversation_id": conv.id, "messages": [{"text": t} for t in texts]}


@app.post("/api/eval/conversations/{conv_id}/messages")
def eval_message(conv_id: str, body: MessageIn, db: Session = Depends(get_db)):
    _eval_guard()
    if not db.get(Conversation, conv_id):
        raise HTTPException(404, "conversation not found")
    replies = service.handle_customer_message(db, conv_id, body.text)
    return {"messages": [{"text": t} for t in replies]}


# ----------------------------------------------------------------------------- customer web chat

class ChatIn(BaseModel):
    token: str
    text: str = Field(min_length=1, max_length=2000)


def _chat_conv(db: Session, conv_id: str, token: str) -> Conversation:
    conv = db.get(Conversation, conv_id)
    if not conv or conv.chat_token != token:
        raise HTTPException(404, "chat not found")
    return conv


@app.get("/api/chat/{conv_id}/messages")
def chat_messages(conv_id: str, t: str = Query(...), db: Session = Depends(get_db)):
    conv = _chat_conv(db, conv_id, t)
    msgs = db.scalars(select(Message).where(Message.conversation_id == conv_id).order_by(Message.id)).all()
    return {"brand": conv.brand, "status": conv.status,
            "messages": [{"id": m.id, "sender": m.sender, "text": m.text, "at": m.created_at.isoformat()} for m in msgs]}


@app.post("/api/chat/{conv_id}/messages")
def chat_send(conv_id: str, body: ChatIn, db: Session = Depends(get_db)):
    _chat_conv(db, conv_id, body.token)
    replies = service.handle_customer_message(db, conv_id, body.text)
    return {"messages": [{"text": t} for t in replies]}


# ----------------------------------------------------------------------------- ops console API

def _conv_row(c: Conversation) -> dict:
    return {"id": c.id, "awb": c.awb, "brand": c.brand, "reason_code": c.reason_code, "language": c.language,
            "status": c.status, "outcome": c.outcome, "human_takeover": c.human_takeover, "source": c.source,
            "customer": (c.customer_name or "").split(" ")[0], "phone": mask_phone_for_display(c.customer_phone),
            "created_at": c.created_at.isoformat() if c.created_at else None,
            "resolved_at": c.resolved_at.isoformat() if c.resolved_at else None,
            "reminders_sent": c.reminders_sent, "llm_cost_inr": round(c.llm_cost_inr, 4)}


@app.get("/api/ops/conversations", dependencies=[Depends(require_ops)])
def ops_list(status: str | None = None, reason: str | None = None, brand: str | None = None,
             language: str | None = None, q: str | None = None, source: str | None = None,
             limit: int = Query(100, le=500), db: Session = Depends(get_db)):
    stmt = select(Conversation).order_by(Conversation.created_at.desc()).limit(limit)
    if status:
        stmt = stmt.where(Conversation.status == status)
    if reason:
        stmt = stmt.where(Conversation.reason_code == reason)
    if brand:
        stmt = stmt.where(Conversation.brand == brand)
    if language:
        stmt = stmt.where(Conversation.language == language)
    if source:
        stmt = stmt.where(Conversation.source == source)
    if q:
        stmt = stmt.where(or_(Conversation.awb.ilike(f"%{q}%"), Conversation.id.ilike(f"%{q}%")))
    return {"items": [_conv_row(c) for c in db.scalars(stmt).all()]}


@app.get("/api/ops/conversations/{conv_id}", dependencies=[Depends(require_ops)])
def ops_detail(conv_id: str, db: Session = Depends(get_db)):
    if not db.get(Conversation, conv_id):
        raise HTTPException(404)
    d = service.conversation_detail(db, conv_id)
    c = d["conversation"]
    return {
        "conversation": {**_conv_row(c), "courier_remark": c.courier_remark, "attempt_no": c.attempt_no,
                         "outcome_detail": c.outcome_detail, "state": c.state, "chat_url": f"/chat/{c.id}?t={c.chat_token}",
                         "city": (c.address or {}).get("city"), "cod_amount": c.cod_amount, "item": c.item_name},
        "messages": [{"sender": m.sender, "text": m.text, "at": m.created_at.isoformat()} for m in d["messages"]],
        "timeline": [{"event": e.event, "detail": e.detail, "at": e.created_at.isoformat()} for e in d["timeline"]],
        "tms_writes": [{"action": w.action, "status": w.status, "attempts": w.attempts, "idempotency_key": w.idempotency_key,
                        "payload": w.payload} for w in d["writes"]],
    }


@app.get("/api/ops/conversations/{conv_id}/tms", dependencies=[Depends(require_ops)])
def ops_tms_shipment(conv_id: str, db: Session = Depends(get_db)):
    conv = db.get(Conversation, conv_id)
    if not conv:
        raise HTTPException(404)
    return service.client_for(conv).get_shipment(conv.awb)


@app.post("/api/ops/conversations/{conv_id}/takeover", dependencies=[Depends(require_ops)])
def ops_takeover(conv_id: str, db: Session = Depends(get_db)):
    return _conv_row(service.set_takeover(db, conv_id, True))


@app.post("/api/ops/conversations/{conv_id}/release", dependencies=[Depends(require_ops)])
def ops_release(conv_id: str, db: Session = Depends(get_db)):
    return _conv_row(service.set_takeover(db, conv_id, False))


@app.post("/api/ops/conversations/{conv_id}/messages", dependencies=[Depends(require_ops)])
def ops_send(conv_id: str, body: MessageIn, db: Session = Depends(get_db)):
    try:
        service.human_send(db, conv_id, body.text)
    except ValueError as e:
        raise HTTPException(409, str(e))
    return {"ok": True}


@app.get("/api/ops/metrics", dependencies=[Depends(require_ops)])
def ops_metrics(db: Session = Depends(get_db)):
    return service.metrics(db)


class DemoIn(BaseModel):
    reason_code: str = "CUSTOMER_NOT_REACHABLE"
    language: str = "hinglish"
    customer_name: str = "Demo Customer"


@app.post("/api/ops/demo", dependencies=[Depends(require_ops)])
def ops_demo(body: DemoIn, db: Session = Depends(get_db)):
    if not settings.tms_api_key:
        raise HTTPException(400, "TMS_API_KEY not configured")
    client = TMSClient(settings.tms_api_key)
    created = client.create_test_ndr(body.reason_code, body.language, body.customer_name)
    ndr = created.get("ndr") if isinstance(created.get("ndr"), dict) else created
    if "ndr_id" not in ndr:
        ndr = client.get_ndr_by_awb(created.get("awb")) or ndr
    conv = service.start_conversation(db, ndr, settings.tms_api_key, source="demo")
    return {"conversation_id": conv.id, "chat_url": f"/chat/{conv.id}?t={conv.chat_token}"}


@app.post("/api/ops/run-jobs", dependencies=[Depends(require_ops)])
def ops_run_jobs(db: Session = Depends(get_db)):
    return _run_jobs(db)


# ----------------------------------------------------------------------------- machines: cron + webhook

def _run_jobs(db: Session) -> dict:
    out = {"reminders": service.run_reminders(db), "retried_writes": service.retry_unknown_writes(db)}
    if settings.tms_api_key:
        try:
            out["intake"] = service.run_intake(db, TMSClient(settings.tms_api_key), time_budget_s=25)
        except TMSError as e:
            out["intake"] = {"error": e.message}
    return out


@app.api_route("/api/jobs/tick", methods=["GET", "POST"])
def jobs_tick(request: Request, db: Session = Depends(get_db)):
    auth = request.headers.get("authorization", "")
    if settings.cron_secret and auth != f"Bearer {settings.cron_secret}" and request.query_params.get("secret") != settings.cron_secret:
        raise HTTPException(401)
    return _run_jobs(db)


@app.post("/api/webhooks/tms")
async def tms_webhook(request: Request, db: Session = Depends(get_db)):
    body = await request.json()
    ndr = body.get("data") or body.get("ndr") or body
    if not isinstance(ndr, dict) or "ndr_id" not in ndr:
        return {"ignored": True}
    exists = db.scalar(select(Conversation.id).where(Conversation.ndr_id == ndr["ndr_id"], Conversation.source != "eval"))
    if exists:
        return {"duplicate": True, "conversation_id": exists}  # dedupe: webhook + poller may both deliver it
    conv = service.start_conversation(db, ndr, settings.tms_api_key, source="webhook")
    return {"conversation_id": conv.id}
