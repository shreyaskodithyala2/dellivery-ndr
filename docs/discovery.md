# Discovery note: Dellivery NDR Rescue pilot

*FDE placement, 5 days. Sources: client brief (Ritu Malhotra, Head of Last-Mile Ops), kick-off call (Ritu, Karan from TMS, Fatima from the NDR desk), 2,000 NDR events, 300 sample conversations.*

## 1. Users

| User | What they need from us |
|---|---|
| **COD customer** (English, Hinglish, Hindi script, Tamil) | A short chat in their own language that fixes the delivery: a new slot, a corrected address, or paying online. No spam, no calls at odd hours, and a STOP that works. |
| **NDR desk agent** (40 people, Gurugram, led by Fatima) | One screen with every conversation. They step in only when the bot is stuck, the customer is angry, or nobody replies. |
| **Ops head** (Ritu) | Rescued %, RTO rate, time to resolve, and ₹ cost per rescued shipment (over ₹10 needs a story for finance). |
| **Brand** (2,000 D2C brands) | Fewer RTOs (₹150–200 each), no promises made in their name (no refunds, discounts or free delivery). |
| **TMS team** (Karan) | A client that doesn't hammer a slow, flaky legacy API, and **never double-books a re-attempt**. |

## 2. Today's process

1. A courier fails a COD delivery and the TMS records an NDR (unreachable, address problem, asked to come later, refused, cash not ready).
2. NDRs land in a spreadsheet. Desk agents phone customers one by one.
3. They reach **~35%**, usually **after** the courier has already marked the parcel for return.
4. Outcomes are typed into the TMS by hand. There is no audit trail of what was promised.

**Data findings** (2,000 events): unreachable 38%, address issue 23% (pincode mismatch 176, house number missing 151, landmark needed 135), come later 14%, refused 13% (half say "not ordered"), cash not ready 12%. **31% of customers have no language on record**, so language must be detected from the reply. Half of the events are already on attempt 2.

## 3. Success metrics

| Metric | Baseline | 4-week pilot target | How we measure it |
|---|---|---|---|
| RTO rate on pilot brands | 31% | **< 24%** | TMS shipment status, pilot brands vs. a holdout set of brands |
| Re-attempt success | n/a | **> 70%** | delivered / re-attempts we scheduled (from the TMS) |
| Median time to resolve | hours to days | **< 2 h** | `resolved_at − conversation start` (console) |
| Contacted within 30 min of failure | ~0% | **> 95%** | `first message − attempted_at` (console) |
| Reach (customer replied) | ~35% (calls) | > 50% | conversations with ≥ 1 customer message |
| Cost per rescued shipment | desk salary | **≤ ₹10** | LLM ₹ / rescued (console, eval). Measured today: ~₹0 (rules handle most messages) |
| Safety | n/a | 0 incidents | promises in replies, messages after STOP, PII in LLM prompts (eval and tests check all three) |

**Rescued** means the agent wrote a re-attempt, an address fix, or a prepaid switch to the TMS. RTO confirmations count as *resolved*, not rescued.

## 4. Scope

**In scope (pilot):**
- Poll the TMS NDR feed; the webhook is a bonus only, because it drops events.
- A WhatsApp-style web chat in four languages: English, Hinglish, Hindi in Devanagari, Tamil in Tamil script.
- One flow per failure reason. The agent collects a structured outcome, confirms it back, then writes it:
  - a new slot (today to +3 days, no Sundays)
  - an address with house number, landmark and pincode, with the pincode checked against the serviceability API first
  - a switch to prepaid
  - an RTO
- One reminder after silence, then hand-off to the desk.
- Polite close on abuse, redirect when off-topic, no promises on discount requests, STOP leads to opt-out, honored immediately and forever for that shipment (phone-wide with `OPT_OUT_SCOPE=phone` once real phone data is used).
- Exactly-once TMS write-back, a per-shipment timeline, and an ops console with filters, human takeover and metrics.
- Per-brand config: tone, allowed actions, languages.

**Not in scope (and why):**
- **Real WhatsApp Business API.** It needs Meta approval and templates; the web chat proves the flow, and the channel is swappable.
- **Outbound voice calls.** Highest effort, lowest certainty in 5 days.
- **Changing a booking after it is written.** It goes to a human: one automatic write per NDR+action is what makes double-booking impossible.
- **Payments.** The TMS sends the link; we only switch the mode.
- **Predicting which NDRs are fake or fraud.** That needs labelled outcomes from the pilot first.

## 5. Risks and mitigations

| Risk | Mitigation |
|---|---|
| **Double re-attempt** (courier penalised) | Deterministic Idempotency-Key per NDR+action, reused on every retry. A local ledger skips writes already done. Read-back verification when a response is lost. Tested against a fake TMS that loses every first response. |
| **Wrong reschedule** (wrong day or slot booked) | Nothing is written until the customer confirms a read-back ("Mon 28 Dec, evening, correct?"). The date window and Sunday rule are enforced before the TMS sees the request. The full timeline shows who confirmed what, and when. |
| **PII leaks to a third-party AI** | Rules handle ~all messages locally. The LLM sees only masked text (phones, pincodes, numbers, names removed). Addresses are never sent to the LLM. Logs are masked by a filter. |
| **False promises** (brand bills Dellivery) | Replies come only from reviewed templates. The LLM classifies but never writes text. Eval checks replies for promise words. |
| **TMS outages / 500s / 429s** | Token bucket (30/min), exponential backoff with jitter, Retry-After, "unknown" writes retried by the cron job with the same key, escalation to the desk. |
| **Hinglish / Tamil nuance the rules miss** | LLM fallback (benchmarked, see `eval/llm_benchmark.md`). Three misunderstandings in a row hand the chat to a human. |
| **Customer insists "never ordered" but a family member did** | Per the ops head: don't argue. Confirm once, then mark RTO. |

## 6. What we would measure in week 1 of a real rollout

1. **Reach and speed:** % contacted within 30 min, % who replied, reply latency by language and city.
2. **Write correctness:** daily audit of 50 random resolved chats vs. the TMS state; target 0 wrong bookings, 0 double bookings.
3. **Re-attempt success** for agent-scheduled slots vs. desk-scheduled ones: the real business outcome.
4. **Escalation rate and reasons** (unknown intent, write failed, asked for a human): this is the backlog the desk sees.
5. **Cost:** LLM calls per conversation and ₹ per rescue. Opt-out rate, as a proxy for annoyance.
