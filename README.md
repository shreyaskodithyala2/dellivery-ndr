# Dellivery NDR Rescue

An AI agent that rescues failed cash-on-delivery shipments over a WhatsApp-style chat:
- It reads NDRs (failed deliveries) from Dellivery's TMS.
- It talks to the customer in **English, Hinglish, Hindi (Devanagari) or Tamil (Tamil script)**.
- It collects a fix (new slot, corrected address, prepaid switch, or return) and confirms it back.
- It writes the outcome to the TMS **exactly once**, even when the TMS loses responses.
- An ops console lets the NDR desk watch everything, take over any chat and see the metrics.

**Live:** https://ndr-rescue-teal-eight.vercel.app (ops console) · health: `/health`

```
TMS NDR feed (poll + webhook) → orchestrator (rules-first NLU → state machine) → web chat
        → exactly-once TMS write-back → per-shipment timeline → ops console
```

Read [`ARCHITECTURE.md`](ARCHITECTURE.md) for the design and trade-offs, and [`docs/discovery.md`](docs/discovery.md) for the discovery note (M1).

## Requirements → where they live

| Req | What | Where |
|---|---|---|
| M1 | Discovery note | `docs/discovery.md` |
| M2 | TMS client: retries + backoff, rate limit, pagination, idempotent writes | `app/tms_client.py`, `app/writeback.py` |
| M3 | Right opener per failure reason, customer's language, structured outcome, confirm-back, one reminder, polite close | `app/agent.py`, `app/nlu.py`, `app/templates.py`, `service.run_reminders` |
| M4 | TMS write-back + per-shipment timeline of every event | `app/writeback.py`, `timeline` table, console "Shipment timeline" |
| M5 | Ops console: live list, filters, conversation view, human takeover, metrics | `static/console.html`, `/api/ops/*` |
| M6 | PII masked in LLM prompts and logs; no refunds/discounts; STOP opt-out | `app/pii.py`, `app/logging_setup.py`, `templates.no_promise`, `agent.decide` (stop) |
| G1 | Eval harness on 300 conversations + ₹ cost per rescue | `eval/run_eval.py` → `eval/results.md` |
| G2 | Per-brand tone, allowed actions, languages | `app/data/brands.json`, `app/brands.py` |
| Bonus | Pincode serviceability check (before every address write); replies in Tamil and Hindi script | `agent._handle_address`, `templates.py` |

## Results

- **Eval:** 300/300 sample conversations correct.
  - The fake TMS **loses the first response of every write**, as the graders' TMS does.
  - 0 promise words in replies, 0 wrong-script replies.
  - ₹0.00 LLM cost: the rules handled every sample message.
  - See `eval/results.md`.
- **Tests:** 46 passing (`pytest`). They cover:
  - retries, 429 handling, pagination, the same key on retry
  - lost response → applied once; read-back verify
  - STOP → silence forever for that shipment (phone-wide scope is a config flag)
  - human takeover silences the bot
  - Hindi, Tamil and Hinglish parsing
- **LLM choice:** Gemini Flash Lite (100% on answered calls, 1/80 failed calls, 1.6s, Rs 3.97 per 1k calls) beat Groq gpt-oss-20b and Qwen 27B, which were equally accurate but rate-limited on 25-40/80 calls and ~3x slower. See `eval/llm_benchmark.md`. The LLM is a fallback only.

## The grader hooks (keep exactly)

Enabled when `EVAL_HOOKS_ENABLED=true` (it is on the live deployment).

```bash
# start: reads the NDR from the TMS sandbox with YOUR key, returns the opening message
curl -X POST $APP/api/eval/conversations -H 'content-type: application/json' \
     -d '{"awb":"DLV...","tms_api_key":"tms_..."}'
# -> {"conversation_id":"conv_...","messages":[{"text":"Hi Priya, this is Dellivery ..."}]}

# one customer message -> agent replies, returned AFTER any TMS write-back finished
curl -X POST $APP/api/eval/conversations/conv_.../messages -H 'content-type: application/json' \
     -d '{"text":"kal shaam ko bhej do"}'
# -> {"messages":[{"text":"Confirm karne ke liye: hum Mon 28 Dec ko shaam deliver karenge ..."}]}
```

## How a message is handled (the 5 steps)

1. **Lock** the conversation row, so two messages from one customer can't race (`service.handle_customer_message`).
2. **Understand** it (`nlu.understand`):
   - Rules detect the language and script, the intent, and the day/slot/address/pincode.
   - Only if the rules say "unknown" does the LLM see a **masked** copy.
3. **Decide** (`agent.decide`) using a small state machine: `awaiting_reply → awaiting_confirm → resolved`. It also handles `opted_out`, `closed` and `escalated`. It returns template replies plus at most **one** TMS action, and the action happens only after the customer says YES.
4. **Write** (`writeback.execute`): ledger check, then the Idempotency-Key (derived from the NDR, reused on retry), then retries, then read-back verify.
5. **Record** every step in the timeline and commit.

## Run locally

```bash
uv venv .venv && uv pip install -r requirements-dev.txt     # or: python -m venv .venv && pip install -r requirements-dev.txt
cp .env.example .env                                        # fill TMS_API_KEY (POST /v1/sandbox/tenants), LLM keys
.venv/bin/uvicorn app.main:app --reload                     # http://localhost:8000/console
.venv/bin/python -m pytest -q                               # tests (offline, uses a fake TMS)
.venv/bin/python -m eval.run_eval                           # eval on the 300 sample conversations  (expects the pilot pack folder next to the repo: ../1797841775583-dellivery_pack_v1.1)
.venv/bin/python -m eval.benchmark_llm                      # compare free LLMs (needs keys)
docker compose up                                           # Postgres + app, production-like
```

With no `DATABASE_URL` the app uses a local SQLite file. In production it uses Neon Postgres.

## Deploy (Vercel + Neon)

1. Install the CLI and log in: `npm i -g vercel && vercel login`. Run `vercel link`.
2. Create a Neon Postgres database (Vercel → Storage → Neon, or neon.tech). Use the **pooled** connection string.
3. Set the environment variables: `DATABASE_URL`, `TMS_API_KEY`, `EVAL_HOOKS_ENABLED=true`, `LLM_PROVIDER=gemini`, `LLM_MODEL=gemini-flash-lite-latest`, `GROQ_API_KEY`, `GEMINI_API_KEY`, `CRON_SECRET`. Optionally `OPS_TOKEN`.
4. `vercel deploy --prod`. Vercel detects FastAPI and serves `app/main.py:app`. Tables are created on the first request.
5. Background jobs: `.github/workflows/tick.yml` calls `/api/jobs/tick` every 10 min. Add the repo secrets `APP_URL` and `CRON_SECRET`. Vercel's daily cron in `vercel.json` is a backup.

## Test logins

None needed. The ops console and the demo are open, so graders can use them directly:
- **Ops console:** https://ndr-rescue-teal-eight.vercel.app/console. No login. Setting `OPS_TOKEN` would lock it, and it is deliberately unset for evaluation.
- **Customer chat:** click **+ Demo NDR** in the console. It creates a fresh NDR in the TMS sandbox and opens that customer's chat link.
- **Grader hooks:** `/api/eval/*`, enabled. They use the `tms_api_key` you send in the request body.

## Feature status

| Feature | Status |
|---|---|
| M1 Discovery note | Done: `docs/discovery.md` |
| M2 TMS client (retries/backoff, 30/min limit, 429 Retry-After, pagination, idempotent writes) | Done, tested (lost-response and read-back tests) |
| M3 Agent: opener per reason, 4 languages/scripts, structured outcome, confirm-back, one reminder, polite close | Done. Reminders run via `/api/jobs/tick` (GitHub Action every 10 min, Vercel daily cron, or "Run jobs now") |
| M4 Write-back + per-shipment timeline | Done |
| M5 Ops console: live list, filters, conversation view, takeover, metrics | Done |
| M6 PII masking (LLM + logs), no promises, STOP opt-out | Done. STOP is per shipment by default (see ARCHITECTURE.md) |
| G1 Eval harness + Rs per rescue | Done: 300/300, `eval/results.md` |
| G2 Per-brand config | Done: `app/data/brands.json` |
| Bonus: pincode serviceability check | Done (checked before every address write) |
| Bonus: replies in Tamil / Hindi script | Done |
| Bonus: outbound voice call | Not done (scoped out) |
| Real WhatsApp (Twilio / Business API) | Not done. The brief allows a WhatsApp-style web chat. The channel can be swapped through `service.handle_customer_message()` |

## AI usage log

This project was built with an AI coding assistant, in a compressed timeframe. The commit history reflects that, not a 5-day schedule.

| Step | Human | AI |
|---|---|---|
| Understanding the brief, transcript and data | Led the discovery: problem breakdown, actors, rules list (`notes` kept privately) | Explained jargon, profiled the 2,000 NDRs and 300 conversations |
| TMS exploration | Directed it | Probed the sandbox: dedupe on Idempotency-Key, 422 on Sunday and unserviceable pincodes, a new key double-books |
| Design choices (rules-first NLU, templates, confirm-before-write, Postgres over Kafka) | Reviewed and approved | Proposed them, with trade-offs (ARCHITECTURE.md) |
| Code, tests, eval harness | Reviewed and tested live | Wrote them |
| LLM selection | Provided the Groq/Gemini keys | Benchmarked 5 models, picked Gemini Flash Lite (`eval/llm_benchmark.md`) |
| Deployment | Created the Neon and Vercel accounts, approved the logins | Ran the CLI setup and the deploys |
| Bugs found in live testing | Ran the final checks | Fixed them: quoted DATABASE_URL; the sandbox reuses one phone, so STOP is per shipment |

The LLM is also part of the product, used narrowly: it classifies masked customer messages only when the rules can't, and it never writes customer-facing text.

## Configuration

All settings live in `app/config.py`. The important ones:

| Variable | Default | Meaning |
|---|---|---|
| `EVAL_HOOKS_ENABLED` | false | exposes `/api/eval/*` |
| `LLM_PROVIDER` / `LLM_MODEL` | gemini / gemini-flash-lite-latest | fallback classifier (Groq is tried second) |
| `REMINDER_AFTER_MIN` / `ESCALATE_AFTER_MIN` | 30 / 60 | one reminder, then hand to the desk |
| `INTAKE_MAX_NEW_PER_TICK` | 25 | how many new NDRs one poll tick may start |
| `OPS_TOKEN` | empty | if set, the console asks for it |

## Project layout

```
app/        config, db (5 tables), tms_client, writeback, nlu, llm, agent, templates, service, main, pii, brands
static/     chat.html (customer), console.html (ops desk)
tests/      fake_tms.py (flaky, lossy in-memory TMS) + 46 tests
eval/       run_eval.py (300 conversations), benchmark_llm.py (model choice), results
docs/       discovery.md (M1)
ARCHITECTURE.md  diagram, data model, trade-offs
```
