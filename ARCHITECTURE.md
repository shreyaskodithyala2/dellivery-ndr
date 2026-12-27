# ARCHITECTURE: diagram, data model, trade-offs

This doc is the "why". Read it before the walkthrough; every section maps to a file you can open.

## The pipeline

```
           poll every few min (source of truth)          webhook (bonus, may drop events)
TMS  ──── GET /v1/ndr?status=open&page=N ─────┐   ┌──── POST /api/webhooks/tms
                                              ▼   ▼
                                  service.start_conversation()        ← dedupe by ndr_id
                                              │  opening message (template, customer's language)
                                              ▼
 customer ◄──── web chat /chat/{id} ────►  service.handle_customer_message()
 (or graders via /api/eval/*)                  │  1. lock conversation row
                                               │  2. nlu.understand()   rules → (masked) LLM fallback
                                               │  3. agent.decide()     state machine → replies + ≤1 Action
                                               │  4. writeback.execute() exactly-once TMS write
                                               │  5. timeline + messages saved, commit
                                               ▼
                                 TMS POST /v1/shipments/{awb}/reattempt | address | payment-mode | rto | opt-out
                                               │
 ops desk ◄──── /console (live list, chat, timeline, takeover, metrics)
 cron (GitHub Actions / Vercel cron) ──► /api/jobs/tick: poll intake, reminders, retry "unknown" writes
```

## Data model (`app/db.py`)

```
conversations (1 row per NDR being rescued)              messages (every chat line)
  id PK, source (intake|webhook|eval|demo)          ┌──── id PK, conversation_id FK, sender (agent|customer|human),
  chat_token (secret for the customer link)         │     text, created_at
  tms_api_key (which TMS tenant)                    │
  ndr_id, awb, brand, reason_code, courier_remark ──┘
  attempt_no, attempted_at, cod_amount, item_name   timeline (audit log of EVERY event, per shipment)
  customer_name, customer_phone, address  (PII)        id PK, awb, conversation_id, event, detail JSON, created_at
  language (en|hinglish|hi|ta)                         e.g. NDR_RECEIVED, CONVERSATION_STARTED, UNDERSTOOD,
  status (awaiting_reply|awaiting_confirm|resolved|         CUSTOMER_CONFIRMED, TMS_WRITE_SENT/SUCCEEDED/REJECTED/
          opted_out|closed|escalated)                       NO_RESPONSE/VERIFIED/UNKNOWN, REMINDER_SENT, HUMAN_TAKEOVER,
  state JSON (draft slot/address, pending action)           ESCALATED_TO_OPS, OPT_OUT_REQUESTED ...
  outcome, outcome_detail JSON, human_takeover
  reminders_sent, llm_calls, llm_cost_inr          tms_writes (idempotency ledger)
  created_at, last_agent_at, last_customer_at,        id PK, idempotency_key UNIQUE, awb, action, payload JSON,
  resolved_at                                         status (pending|succeeded|rejected|unknown), attempts, response JSON

opt_outs                                            kv
  phone_hash PK (sha256 of AWB, or phone with         key PK, value   (e.g. the poller's page cursor)
  OPT_OUT_SCOPE=phone), created_at
```

Relationships are deliberately loose (by `awb` / `conversation_id`), so the timeline and ledger survive even if a
conversation is re-created for the same shipment.

## File map (read in this order)

| File | One-line purpose |
|---|---|
| `app/config.py` | Every env setting in one place |
| `app/tms_client.py` | Retries + backoff, token-bucket rate limit, 429 Retry-After, pagination, Idempotency-Key |
| `app/writeback.py` | Exactly-once writes: ledger → idempotent send → read-back verify |
| `app/nlu.py` | Understand a message: language, intent, day/slot, address. Rules first, LLM fallback |
| `app/llm.py` | One tiny OpenAI-compatible client for Groq / Gemini. Classifies, never writes replies |
| `app/agent.py` | The state machine. Pure logic, no I/O |
| `app/templates.py` | Every sentence the bot can say, in 4 languages |
| `app/service.py` | Orchestrator: glues DB + TMS + NLU + agent, reminders, intake, metrics |
| `app/main.py` | All HTTP routes |
| `app/db.py` | 5 tables + 1 key/value table |
| `app/pii.py`, `app/logging_setup.py` | PII masking for LLM prompts and logs |
| `app/brands.py`, `app/data/brands.json` | Per-brand tone / allowed actions / languages |

## Key decisions (and the trade-off behind each)

### 1. Rules first, LLM only as a fallback
- **Why:** the brief has three hard constraints an LLM-first design fights against:
  - no PII to third-party AI
  - no false promises
  - about ₹10 or less per rescue
- Deterministic rules in four languages handle 300/300 sample conversations, with zero LLM calls.
- The LLM (Gemini Flash Lite with Groq `gpt-oss-20b` as backup, chosen by `eval/benchmark_llm.py`) is called only when the rules return `unknown`, and only with masked text.
- **Trade-off:** rules need maintenance when customers phrase things in new ways. Mitigations: the LLM fallback; every unknown message is logged as an `UNDERSTOOD` timeline event with `source=llm`, so we can grow the rules from real traffic; and three misses in a row hand the chat to a human.

### 2. Templates, not LLM-generated replies
- A template can never promise a refund or invent a delivery time.
- Hindi is in Devanagari, Tamil in Tamil script, Hinglish in Roman letters, all reviewed once.
- Zero tokens per reply.
- **Trade-off:** less "chatty". For a courier that's fine; customers want the fix, not a conversation.

### 3. Confirm before every write
- The agent proposes ("Mon 28 Dec, evening, correct? Reply YES") and writes only after YES.
- This is the main defense against a **wrong reschedule**, which is the walkthrough role-play.
- Exception: **STOP** is honored immediately. Legal said so, and asking "are you sure?" would itself be a message.

### 4. Exactly-once write-back (three layers)
1. **Deterministic key:** `ndr-rescue:{ndr_id}:{awb}:{action}`. A retry, a duplicate HTTP request or a second serverless instance all send the same key, so the TMS dedupes.
2. **Ledger** (`tms_writes`): once a write succeeded, we don't even call the TMS again. The row is saved as `pending` *before* the call, so a crash mid-call is visible.
3. **Read-back verify:** if all retries fail (the "lost response" the graders simulate), we `GET /v1/shipments/{awb}` and check whether the change is there.

- A new key is minted **only** after a definite 4xx rejection, because then we know nothing was applied.
- "Unknown" writes are retried by the cron job **with the same key**.
- Changing a booking after it is written goes to a human, on purpose.

### 5. Postgres (Neon), not Kafka
- Vercel functions are stateless and short-lived, so they can't host a Kafka consumer or keep memory between the two eval calls.
- At pilot scale (2,000 NDRs/day ≈ 1.4/min) one Postgres gives durability, row locks (`SELECT … FOR UPDATE` serializes two messages from the same customer) and dedupe (unique idempotency key), with one moving part.
- Neon has point-in-time restore, which covers **backups** on the free tier.
- **When to add a queue:** beyond ~50 NDRs/second, or when we add slow channels (voice). The `service.*` functions are already the queue consumers' bodies.

### 6. Polling is the source of truth; the webhook is an accelerator
- Karan said the webhook drops events.
- The poller keeps a page cursor in the `kv` table and starts at most `INTAKE_MAX_NEW_PER_TICK` conversations per tick, so one tick stays within the 60s function limit and the 30 req/min budget.
- Both paths dedupe on `ndr_id`.

### 7. Rate limiting across instances
- Each process has a token bucket (30/min per API key).
- Several serverless instances could exceed the limit together. The TMS's own 429 + `Retry-After` is the shared backstop, and the client obeys it.
- A Postgres-backed shared bucket is a one-day change if we ever need it.

## Scaling and production notes
- **Throughput:** every request does a small, constant amount of work (≤ 1 LLM call, ≤ 3 TMS calls), so horizontal scaling on Vercel is linear. The DB uses Neon's PgBouncer pooled endpoint with `NullPool` on serverless, and prepared statements off, as transaction pooling requires.
- **Backups:** Neon point-in-time restore. All TMS writes are also in `tms_writes`, so they can be replayed and audited.
- **Security:**
  - Chat links carry a random token.
  - The console can be locked with `OPS_TOKEN`.
  - The cron endpoint is locked with `CRON_SECRET`.
  - Opt-outs are stored as SHA-256 hashes (of the AWB by default, or of the phone with `OPT_OUT_SCOPE=phone`). The default is per shipment because the TMS opt-out endpoint is per shipment, and because the sandbox gives every generated NDR the same phone number, so phone-wide blocking would silence unrelated test customers.
- **Observability:** logs (PII-masked) go to stdout, and Vercel collects them. The timeline table is the business audit log.

## Role-play prep: "explain a wrong reschedule to the ops head"
1. **Own it, with facts.** Open the shipment in the console and show the timeline: customer message → `UNDERSTOOD` (intent, source rules or LLM) → our confirmation text → customer's YES → `TMS_WRITE_SENT` with the idempotency key → `TMS_WRITE_SUCCEEDED`.
2. **Classify it:**
   - Did we *misunderstand* (NLU)?
   - Did the customer confirm the wrong thing (confirmation wording)?
   - Did the TMS apply something different (integration)?
   
   The timeline answers this in a minute.
3. **Fix the shipment now.** A human takes over, corrects it in the TMS, and the customer gets a message from the desk.
4. **Fix the class of bug.** Add the phrase to the rules plus a unit test, add the conversation to the eval set, and re-run `python -m eval.run_eval`.
5. **Report the blast radius.** Query `timeline` for the same pattern over the last N days.
