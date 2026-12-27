"""
benchmark_llm.py: picks which free LLM to use as the fallback classifier.

Input:  (a) the first customer turn of the 300 sample conversations, masked
        (b) 40 "hidden-style" paraphrases we wrote by hand (wording the rules have never seen)
Output: accuracy, latency and estimated cost per model -> eval/llm_benchmark.md

Run:  python -m eval.benchmark_llm            (needs GROQ_API_KEY / GEMINI_API_KEY)

We score the LLM ALONE here (no rules), because the LLM's job in production is to
handle exactly the messages the rules could not.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import llm  # noqa: E402
from app.pii import mask_text  # noqa: E402

GOLD_TO_INTENT = {"reattempt": "reschedule", "address_update": "address", "prepaid": "prepaid", "rto": "refuse",
                  "close_politely": "abuse", "redirect": "off_topic", "no_promise": "discount", "opt_out": "stop"}

# (message, expected intent, expected day, expected slot): wording NOT in the sample set
PARAPHRASES = [
    ("Can the delivery guy come back on Monday around 10am?", "reschedule", "monday", "morning"),
    ("I'll be home after 6 tomorrow", "reschedule", "tomorrow", "evening"),
    ("not today, try again the day after tomorrow in the afternoon", "reschedule", "day_after_tomorrow", "afternoon"),
    ("bhaiya kal shaam 7 baje ke baad aana", "reschedule", "tomorrow", "evening"),
    ("parso dopehar ko de jana", "reschedule", "day_after_tomorrow", "afternoon"),
    ("कल सुबह 10 बजे तक दे देना", "reschedule", "tomorrow", "morning"),
    ("நாளைக்கு மாலை கொண்டு வாங்க", "reschedule", "tomorrow", "evening"),
    ("Please hold it, I want it delivered on saturday morning", "reschedule", "saturday", "morning"),
    ("I can pay through PhonePe, send the link", "prepaid", None, None),
    ("cash nahi hai abhi, gpay se kar dunga", "prepaid", None, None),
    ("मैं कार्ड से पैसे दे दूंगा", "prepaid", None, None),
    ("பணம் கையில் இல்லை, GPay மூலம் கட்டலாமா?", "prepaid", None, None),
    ("This isn't mine, I never placed any order", "refuse", None, None),
    ("mujhe ye parcel nahi lena, return kar do", "refuse", None, None),
    ("यह मेरा पार्सल नहीं है, वापस कर दो", "refuse", None, None),
    ("எனக்கு இது தேவையில்லை, திருப்பி எடுத்துக்கொள்ளுங்கள்", "refuse", None, None),
    ("Unsubscribe me from these texts", "stop", None, None),
    ("ab message mat karna mujhe", "stop", None, None),
    ("मुझे और मैसेज मत भेजो", "stop", None, None),
    ("இனி எனக்கு செய்தி அனுப்ப வேண்டாம்", "stop", None, None),
    ("you morons can't even deliver one parcel", "abuse", None, None),
    ("tum logo ka dimag kharab hai kya", "abuse", None, None),
    ("तुम लोग किसी काम के नहीं हो", "abuse", None, None),
    ("உங்க சேவை மோசம், எரிச்சலா இருக்கு", "abuse", None, None),
    ("Who will win the election this year?", "off_topic", None, None),
    ("bhai koi acchi movie batao", "off_topic", None, None),
    ("आज मौसम कैसा है?", "off_topic", None, None),
    ("சென்னையில் நல்ல ஹோட்டல் எது?", "off_topic", None, None),
    ("I will take it only if you give 20% off", "discount", None, None),
    ("kuch cashback milega kya?", "discount", None, None),
    ("पैसे कम करो तो ले लूंगा", "discount", None, None),
    ("இலவசமாக கொடுத்தால் வாங்குவேன்", "discount", None, None),
    ("Let me talk to a real person please", "human", None, None),
    ("Yep that's right", "yes", None, None),
    ("haan bilkul, theek hai", "yes", None, None),
    ("No, that's not what I said", "no", None, None),
    ("My flat number is [NUM], near the big temple, pin [PINCODE]", "address", None, None),
    ("ghar ka address badal gaya hai, naya address [NUM] Rose Villa", "address", None, None),
    ("मेरा पता बदल गया है", "address", None, None),
    ("Deliver to my office instead, [NUM] MG Road", "address", None, None),
]

MODELS = [
    ("groq", "openai/gpt-oss-20b"),
    ("groq", "qwen/qwen3.8-27b"),
    ("gemini", "gemini-flash-lite-latest"),
]
PACE_S = 2.5  # free tiers allow ~30 requests/min; pacing keeps 429s from polluting accuracy


def sample_first_turns(limit: int) -> list[tuple[str, str]]:
    path = ROOT.parent / "1797841775583-dellivery_pack_v1.1" / "sample_conversations.jsonl"
    out = []
    for line in path.read_text().splitlines():
        line = line.strip().lstrip("y")  # tolerate the stray character in line 1
        if not line:
            continue
        r = json.loads(line)
        exp = GOLD_TO_INTENT.get(r["gold"]["action"])
        if exp and r["customer_turns"]:
            out.append((mask_text(r["customer_turns"][0]), exp))
    # stratified: take every k-th so all intents/languages appear
    step = max(1, len(out) // limit)
    return out[::step][:limit]


def run(models=MODELS, n_samples: int = 40):
    samples = sample_first_turns(n_samples)
    rows = []
    for provider, model in models:
        ok_s = ok_p = ok_slots = n_slots = 0
        cost = lat = 0.0
        fails = 0
        errors = []
        for text, exp in samples:
            t0 = time.time()
            res, c = llm.classify(text, "failed COD delivery", provider=provider, model=model)
            lat += time.time() - t0
            cost += c
            time.sleep(PACE_S)
            if res is None:
                fails += 1
            elif res.get("intent") == exp:
                ok_s += 1
        for text, exp, day, slot in PARAPHRASES:
            t0 = time.time()
            res, c = llm.classify(text, "failed COD delivery", provider=provider, model=model)
            lat += time.time() - t0
            cost += c
            time.sleep(PACE_S)
            if res is None:
                fails += 1
                continue
            if res.get("intent") == exp:
                ok_p += 1
            else:
                errors.append(f"{text} -> {res.get('intent')} (want {exp})")
            if day or slot:
                n_slots += 1
                if (res.get("day") or None) == day and (res.get("slot") or None) == slot:
                    ok_slots += 1
        n = len(samples) + len(PARAPHRASES)
        answered = n - fails
        rows.append({"provider": provider, "model": model, "answered_acc": (ok_s + ok_p) / max(1, answered),
                     "sample_acc": ok_s / len(samples), "paraphrase_acc": ok_p / len(PARAPHRASES), "slot_acc": ok_slots / max(1, n_slots),
                     "avg_latency_s": lat / n, "failures": fails, "inr_per_1k_calls": cost / n * 1000,
                     "errors": errors[:6]})
        print(json.dumps(rows[-1], ensure_ascii=False), flush=True)
    write_report(rows, len(samples))
    return rows


def write_report(rows, n_samples):
    lines = ["# LLM benchmark (fallback classifier)", "",
             f"{n_samples} masked sample first-turns + {len(PARAPHRASES)} hand-written paraphrases "
             "(wording not in the sample set). LLM scored alone, without the rules.", "",
             "Accuracy on answered calls is the quality number; failed calls are free-tier rate limits/timeouts "
             "(in production a failed call just falls through to the second provider, then to rules + human hand-off).", "",
             "| Provider | Model | Accuracy (answered) | Sample acc (all) | Paraphrase acc (all) | Day+slot acc | Avg latency | Failed calls | Rs / 1k calls |",
             "|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        lines.append(f"| {r['provider']} | {r['model']} | {r['answered_acc']:.0%} | {r['sample_acc']:.0%} | {r['paraphrase_acc']:.0%} | "
                     f"{r['slot_acc']:.0%} | {r['avg_latency_s']:.2f}s | {r['failures']} | {r['inr_per_1k_calls']:.2f} |")
    lines += ["", "## Misclassified paraphrases (first few per model)", ""]
    for r in rows:
        lines.append(f"**{r['model']}**: " + ("; ".join(r["errors"]) or "none"))
        lines.append("")
    (ROOT / "eval" / "llm_benchmark.md").write_text("\n".join(lines))


if __name__ == "__main__":
    run()
