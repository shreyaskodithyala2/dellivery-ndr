"""
db.py: database connection and every table the app uses.

Input:  settings.database_url (SQLite file locally, Neon Postgres in production).
Output: `SessionLocal` (a session factory) and the ORM models below.

Tables (5, kept deliberately small):
  conversations  one row per NDR we are rescuing: status, outcome, agent state
  messages       every chat message (agent, customer, human ops)
  timeline       per-shipment audit log of EVERY event (M4)
  tms_writes     the idempotency ledger: one row per write we ever sent to the TMS (M2)
  opt_outs       hashed opt-out keys (shipment or phone) that said STOP; checked before any message (M6)

Why Postgres and not Kafka/Redis: Vercel functions are stateless and short-lived,
so they cannot run a Kafka consumer. At pilot scale (~2,000 NDRs/day, about
1.4 per minute) a single Postgres with row locks gives us durability, ordering
and dedupe with one moving part. Neon also gives point-in-time restore (backups).
"""
from __future__ import annotations

import os
import uuid
from datetime import datetime, timezone

from sqlalchemy import (JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text,
                        UniqueConstraint, create_engine)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker
from sqlalchemy.pool import NullPool

from .config import settings


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


def _make_engine(url: str):
    url = url.strip().strip("\"'")  # tolerate quoted values copied from .env files
    if url.startswith("postgres://"):
        url = url.replace("postgres://", "postgresql://", 1)
    if url.startswith("postgresql://"):
        url = url.replace("postgresql://", "postgresql+psycopg://", 1)
    if url.startswith("sqlite"):
        return create_engine(url, connect_args={"check_same_thread": False})
    # IMPORTANT: Neon's pooled endpoint is PgBouncer in transaction mode, which breaks
    # server-side prepared statements -> prepare_threshold=None turns them off.
    # NullPool on serverless: every invocation borrows a connection from PgBouncer
    # instead of holding stale ones across frozen Lambda instances.
    kwargs = {"connect_args": {"prepare_threshold": None}, "pool_pre_ping": True}
    if os.getenv("VERCEL"):
        kwargs["poolclass"] = NullPool
    return create_engine(url, **kwargs)


engine = _make_engine(settings.database_url)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


class Conversation(Base):
    __tablename__ = "conversations"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("conv"))
    source: Mapped[str] = mapped_column(String(16), default="intake")  # intake | webhook | eval | demo
    chat_token: Mapped[str] = mapped_column(String(40), default=lambda: uuid.uuid4().hex)  # customer chat link secret
    tms_api_key: Mapped[str] = mapped_column(String(80), default="")  # which TMS tenant this NDR lives in

    # snapshot of the NDR event we read from the TMS
    ndr_id: Mapped[str] = mapped_column(String(40), index=True)
    awb: Mapped[str] = mapped_column(String(40), index=True)
    brand: Mapped[str] = mapped_column(String(60), default="")
    reason_code: Mapped[str] = mapped_column(String(40), index=True)
    courier_remark: Mapped[str] = mapped_column(String(200), default="")
    attempt_no: Mapped[int] = mapped_column(Integer, default=1)
    attempted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cod_amount: Mapped[float] = mapped_column(Float, default=0)
    item_name: Mapped[str] = mapped_column(String(120), default="")
    customer_name: Mapped[str] = mapped_column(String(120), default="")   # PII: never sent to the LLM
    customer_phone: Mapped[str] = mapped_column(String(20), default="")   # PII: never sent to the LLM / logs
    address: Mapped[dict] = mapped_column(JSON, default=dict)             # PII: never sent to the LLM / logs

    # conversation state
    language: Mapped[str] = mapped_column(String(10), default="en")       # en | hinglish | hi | ta
    status: Mapped[str] = mapped_column(String(20), default="awaiting_reply", index=True)
    # awaiting_reply -> awaiting_confirm -> resolved | closed | escalated ; human = ops took over
    state: Mapped[dict] = mapped_column(JSON, default=dict)               # agent scratchpad: draft slot/address, pending action
    outcome: Mapped[str | None] = mapped_column(String(30), nullable=True, index=True)
    outcome_detail: Mapped[dict] = mapped_column(JSON, default=dict)
    human_takeover: Mapped[bool] = mapped_column(Boolean, default=False)
    reminders_sent: Mapped[int] = mapped_column(Integer, default=0)
    llm_calls: Mapped[int] = mapped_column(Integer, default=0)
    llm_cost_inr: Mapped[float] = mapped_column(Float, default=0.0)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_agent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_customer_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    conversation_id: Mapped[str] = mapped_column(ForeignKey("conversations.id"), index=True)
    sender: Mapped[str] = mapped_column(String(10))  # agent | customer | human
    text: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class TimelineEvent(Base):
    __tablename__ = "timeline"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    awb: Mapped[str] = mapped_column(String(40), index=True)
    conversation_id: Mapped[str | None] = mapped_column(String(40), index=True, nullable=True)
    event: Mapped[str] = mapped_column(String(40))
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class TmsWrite(Base):
    """The idempotency ledger. One row per (NDR, action), keyed by the Idempotency-Key we send."""

    __tablename__ = "tms_writes"
    __table_args__ = (UniqueConstraint("idempotency_key", name="uq_tms_writes_key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    idempotency_key: Mapped[str] = mapped_column(String(120))
    awb: Mapped[str] = mapped_column(String(40), index=True)
    action: Mapped[str] = mapped_column(String(20))
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(16), default="pending")  # pending | succeeded | rejected | unknown
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    response: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class OptOut(Base):
    __tablename__ = "opt_outs"

    # sha256 of the opt-out subject (the AWB, or the phone with OPT_OUT_SCOPE=phone); never the raw number
    phone_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class KV(Base):
    """Tiny key/value store for job bookkeeping (e.g. the poller's page cursor)."""

    __tablename__ = "kv"

    key: Mapped[str] = mapped_column(String(60), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")


def init_db() -> None:
    """Create tables if missing. Safe to call on every cold start (checkfirst)."""
    Base.metadata.create_all(engine)
