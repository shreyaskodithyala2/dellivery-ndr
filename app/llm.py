"""
llm.py: the LLM fallback classifier (used only when rules in nlu.py say "unknown").

Input:  an ALREADY-MASKED customer message + small context (failure reason, last question).
Output: a dict like {"intent": "reschedule", "day": "tomorrow", "slot": "evening",
        "language": "hinglish"} plus the estimated cost in rupees, or None on any failure.

Providers: Groq and Google Gemini, both through their OpenAI-compatible
/chat/completions endpoint, so one tiny httpx client covers both (no SDKs).
Which model is used was decided by eval/benchmark_llm.py (results: eval/llm_benchmark.md).

Safety: the prompt only ever contains masked text (see pii.mask_text). The LLM never
writes the customer-facing reply; replies come from reviewed templates (templates.py),
so it cannot promise a refund or a discount.
"""
from __future__ import annotations

import json
import logging

import httpx

from .config import settings

log = logging.getLogger("llm")

PROVIDERS = {
    "groq": {"url": "https://api.groq.com/openai/v1/chat/completions", "default_model": "openai/gpt-oss-20b"},
    "gemini": {"url": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
               "default_model": "gemini-flash-lite-latest"},
}
# Approximate list prices, USD per 1M tokens (input, output). Free tiers cost 0, but we
# report list price so the "Rs per rescued shipment" number holds when we move to paid tiers.
PRICES = {
    "openai/gpt-oss-20b": (0.10, 0.50), "openai/gpt-oss-120b": (0.15, 0.75), "qwen/qwen3.8-27b": (0.30, 0.60),
    "gemini-flash-lite-latest": (0.10, 0.40), "gemini-flash-latest": (0.30, 2.50),
}

INTENTS = ["stop", "abuse", "discount", "off_topic", "human", "yes", "no",
           "reschedule", "address", "prepaid", "refuse", "unknown"]

SYSTEM_PROMPT = """You classify ONE customer chat message for an Indian courier's failed-delivery desk.
The customer may write English, Hinglish (Hindi in Latin letters), Hindi (Devanagari) or Tamil.
Personal data is masked as [NAME], [PHONE], [PINCODE], [NUM].

Return ONLY a JSON object:
{"intent": one of %s,
 "day": "today" | "tomorrow" | "day_after_tomorrow" | "monday".."sunday" | null,
 "slot": "morning" | "afternoon" | "evening" | null,
 "language": "en" | "hinglish" | "hi" | "ta"}

Intent meanings:
- stop: wants no more messages / unsubscribe
- abuse: insults, anger, with nothing actionable
- discount: asks for a discount, refund, cashback or anything free
- off_topic: unrelated to this delivery
- human: wants to talk to a person
- yes / no: confirms or rejects what we just proposed
- reschedule: wants delivery on some day or time (fill day and slot when stated)
- address: is giving or correcting an address / pincode / landmark
- prepaid: wants to pay online / UPI / link instead of cash
- refuse: did not order it, does not want it, wants it returned or cancelled
- unknown: none of these""" % INTENTS


def _model_and_key(provider: str, model: str | None) -> tuple[str, str, str]:
    cfg = PROVIDERS[provider]
    key = settings.groq_api_key if provider == "groq" else settings.gemini_api_key
    return cfg["url"], (model or settings.llm_model or cfg["default_model"]), key


def classify(masked_text: str, context: str, provider: str | None = None, model: str | None = None,
             timeout: float = 8.0) -> tuple[dict | None, float]:
    """One LLM call. Returns (parsed_json_or_None, cost_in_inr). Never raises."""
    provider = provider or settings.llm_provider
    if provider not in PROVIDERS:
        return None, 0.0
    url, model, key = _model_and_key(provider, model)
    if not key:
        return None, 0.0
    body = {
        "model": model,
        "temperature": 0,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": f"Context: {context}\nCustomer message: {masked_text}"},
        ],
    }
    if provider == "groq" and model.startswith("openai/gpt-oss"):
        body["reasoning_effort"] = "low"  # keeps latency and tokens down for a simple classification
    try:
        resp = httpx.post(url, json=body, headers={"Authorization": f"Bearer {key}"}, timeout=timeout)
        if resp.status_code == 429:  # free-tier limit hit: one short retry, then give up gracefully
            import time
            time.sleep(min(float(resp.headers.get("retry-after", 2) or 2), 5))
            resp = httpx.post(url, json=body, headers={"Authorization": f"Bearer {key}"}, timeout=timeout)
        resp.raise_for_status()
        data = resp.json()
        content = data["choices"][0]["message"]["content"]
        usage = data.get("usage", {})
        p_in, p_out = PRICES.get(model, (0.3, 1.0))
        cost_usd = (usage.get("prompt_tokens", 0) * p_in + usage.get("completion_tokens", 0) * p_out) / 1e6
        parsed = json.loads(content[content.find("{"): content.rfind("}") + 1])
        if parsed.get("intent") not in INTENTS:
            parsed["intent"] = "unknown"
        return parsed, cost_usd * settings.usd_to_inr
    except Exception as exc:  # LLM is a fallback: any failure just means "rules only"
        log.warning("llm call failed: %s", type(exc).__name__)
        return None, 0.0


# Order chosen by eval/benchmark_llm.py: Gemini Flash Lite was as accurate as the Groq models,
# ~3x faster and almost never rate-limited on the free tier; Groq is the backup.
FALLBACK_ORDER = [("gemini", "gemini-flash-lite-latest"), ("groq", "openai/gpt-oss-20b")]


def classify_with_fallback(masked_text: str, context: str) -> tuple[dict | None, float]:
    """Try the configured provider first, then the other one. Free tiers rate-limit,
    so a second provider turns most 429s into an answer instead of a "sorry?"."""
    order = [(settings.llm_provider, settings.llm_model or None)] + \
            [p for p in FALLBACK_ORDER if p[0] != settings.llm_provider]
    total = 0.0
    for provider, model in order:
        result, cost = classify(masked_text, context, provider=provider, model=model)
        total += cost
        if result:
            return result, total
    return None, total
