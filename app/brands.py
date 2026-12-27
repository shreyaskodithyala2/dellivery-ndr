"""
brands.py: per-brand configuration (G2: tone, allowed actions, languages).

Input:  a brand name from the NDR event.
Output: BrandConfig with defaults filled in from app/data/brands.json "_default".

Example: Lenskart Lite does not allow switching to prepaid, so for them the agent
answers "online payment isn't available" and offers a cash re-attempt instead.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

_PATH = Path(__file__).parent / "data" / "brands.json"


@dataclass(frozen=True)
class BrandConfig:
    name: str
    tone: str
    allowed_actions: tuple[str, ...]
    languages: tuple[str, ...]

    def allows(self, action: str) -> bool:
        return action in self.allowed_actions

    def pick_language(self, lang: str) -> str:
        return lang if lang in self.languages else "en"


@lru_cache(maxsize=1)
def _load() -> dict:
    return json.loads(_PATH.read_text())


def get_brand(name: str) -> BrandConfig:
    data = _load()
    merged = {**data["_default"], **data.get(name, {})}
    return BrandConfig(name=name, tone=merged["tone"], allowed_actions=tuple(merged["allowed_actions"]),
                       languages=tuple(merged["languages"]))
