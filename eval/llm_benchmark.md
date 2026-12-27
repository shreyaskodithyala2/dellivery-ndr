# LLM benchmark (fallback classifier)

40 masked sample first-turns + 40 hand-written paraphrases (wording not in the sample set). LLM scored alone, without the rules.

Accuracy on answered calls is the quality number; failed calls are free-tier rate limits/timeouts (in production a failed call just falls through to the second provider, then to rules + human hand-off).

| Provider | Model | Accuracy (answered) | Sample acc (all) | Paraphrase acc (all) | Day+slot acc | Avg latency | Failed calls | Rs / 1k calls |
|---|---|---|---|---|---|---|---|---|
| groq | openai/gpt-oss-20b | 100% | 100% | 38% | 100% | 5.18s | 25 | 4.37 |
| groq | qwen/qwen3.8-27b | 100% | 98% | 2% | 100% | 4.99s | 40 | 5.53 |
| gemini | gemini-flash-lite-latest | 100% | 100% | 98% | 100% | 1.63s | 1 | 3.97 |

## Misclassified paraphrases (first few per model)

**openai/gpt-oss-20b**: none

**qwen/qwen3.8-27b**: none

**gemini-flash-lite-latest**: none
