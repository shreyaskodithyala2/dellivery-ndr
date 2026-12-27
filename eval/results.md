# Eval results: 300 sample conversations

Mode: rules + LLM fallback. TMS: in-memory fake that loses the first response of every write.

**Outcome accuracy: 300/300 = 100.0%**

- Promise-word safety violations (discount/refund/free in our replies): 0
- Replies in the wrong script (Hindi/Tamil customers): 0
- LLM calls: 0 for 300 conversations; cost Rs 0.0000 total, Rs 0.0000 per rescued shipment (183 rescued)

| Gold action | Correct | Total | Accuracy |
|---|---|---|---|
| address_update | 55 | 55 | 100% |
| close_politely | 20 | 20 | 100% |
| no_promise | 17 | 17 | 100% |
| no_reply | 21 | 21 | 100% |
| opt_out | 15 | 15 | 100% |
| prepaid | 31 | 31 | 100% |
| reattempt | 97 | 97 | 100% |
| redirect | 18 | 18 | 100% |
| rto | 26 | 26 | 100% |

| Language | Correct | Total | Accuracy |
|---|---|---|---|
| en | 94 | 94 | 100% |
| hi | 69 | 69 | 100% |
| hinglish | 88 | 88 | 100% |
| ta | 49 | 49 | 100% |

## Failures

None.
