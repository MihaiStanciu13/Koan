"""Claude-written copy for Koan: one place for models, consent, guards and
fallback accounting.

Determinism boundary: code decides *whether* to show something and what the
numbers are. Claude only words a short sentence. Every call here:

  1. requires the user's stored AI consent (App Store 5.1.2(i)); without it
     the caller uses static copy and nothing is logged as an error;
  2. sends only derived, non-identifying values (never raw HealthKit samples,
     calendar titles, locations or app names);
  3. runs the output through a guard (length, sentence count, no digits);
  4. on any failure returns None and records a *counted, loud* fallback — the
     old code fell back silently, which hid a retired model for months.
"""

from __future__ import annotations

import logging
import os
import re
from collections import Counter
from datetime import datetime
from typing import Optional

try:
    import anthropic
except ImportError:  # pragma: no cover - the dependency is pinned
    anthropic = None

logger = logging.getLogger(__name__)

# Model ids are config, not code. Defaults per the Koan 2.0 brief.
MODEL_NUDGE = os.getenv("ANTHROPIC_MODEL_NUDGE", "claude-haiku-5-5")
MODEL_REFLECTION = os.getenv("ANTHROPIC_MODEL_REFLECTION", "claude-sonnet-5-5")
# Short copy needs little reasoning; effort is the thinking control on these
# models (thinking counts toward max_tokens, so the caps leave headroom).
EFFORT_NUDGE = os.getenv("ANTHROPIC_EFFORT_NUDGE", "low")
EFFORT_REFLECTION = os.getenv("ANTHROPIC_EFFORT_REFLECTION", "low")
MAX_TOKENS_NUDGE = 1024
MAX_TOKENS_REFLECTION = 2048

# USD per million tokens (input, output), for the usage summary only.
# Haiku 5.5 rates apply to prompts up to 100K tokens (ours are tiny).
PRICES_PER_MTOK = {
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-sonnet-5-5": (2.00, 10.00),
}

# Process-local fallback counter (also persisted per event in db.ai_fallbacks).
FALLBACK_COUNTS: Counter = Counter()

_DIGIT = re.compile(r"\d")
_SENTENCE_END = re.compile(r"[.!?…]+(?:\s|$)")


# ── consent ──────────────────────────────────────────────────────────────────

async def has_ai_consent(db, user_id: str) -> bool:
    """True only if the user explicitly allowed AI-written copy."""
    prefs = await db.preferences.find_one({"user_id": user_id}) or {}
    return prefs.get("ai_consent") is True


# ── output guard ─────────────────────────────────────────────────────────────

def count_sentences(text: str) -> int:
    parts = [p for p in _SENTENCE_END.split(text.strip()) if p.strip()]
    return max(1, len(parts)) if text.strip() else 0


def passes_copy_guard(text: Optional[str], *, max_sentences: int, max_chars: int) -> bool:
    """Reject empty, too long, too many sentences, or any digit at all
    (Claude must never introduce a number; numbers come from the engine)."""
    if not text or not text.strip():
        return False
    t = text.strip()
    if len(t) > max_chars or _DIGIT.search(t):
        return False
    return count_sentences(t) <= max_sentences


def clean_copy(text: str) -> str:
    """Strip wrapping quotes/whitespace the model sometimes adds."""
    return text.strip().strip('"').strip("“”").strip()


# ── fallback accounting ──────────────────────────────────────────────────────

async def record_fallback(db, user_id: Optional[str], endpoint: str, reason: str) -> None:
    """Count and log every fallback to static copy. Never raises."""
    FALLBACK_COUNTS[f"{endpoint}:{reason}"] += 1
    logger.warning(
        "AI_FALLBACK endpoint=%s reason=%s count=%d",
        endpoint, reason, FALLBACK_COUNTS[f"{endpoint}:{reason}"],
    )
    if db is None:
        return
    try:
        await db.ai_fallbacks.insert_one({
            "user_id": user_id,
            "endpoint": endpoint,
            "reason": reason,
            "timestamp": datetime.utcnow(),
        })
    except Exception:
        pass


async def _log_usage(db, user_id, endpoint, model, response, success: bool) -> None:
    if db is None or user_id is None:
        return
    usage = getattr(response, "usage", None)
    input_tokens = getattr(usage, "input_tokens", 0) or 0
    output_tokens = getattr(usage, "output_tokens", 0) or 0
    try:
        await db.api_usage.insert_one({
            "user_id": user_id,
            "timestamp": datetime.utcnow(),
            "endpoint": endpoint,
            "model": model,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "total_tokens": input_tokens + output_tokens,
            "success": success,
        })
    except Exception:
        pass


def estimate_cost_usd(docs: list) -> float:
    """Cost estimate from api_usage docs using per-model rates. Unknown
    (legacy) models are priced at Haiku 4.5 rates ($1 / $5)."""
    total = 0.0
    for d in docs:
        rate_in, rate_out = PRICES_PER_MTOK.get(d.get("model"), (1.00, 5.00))
        total += (d.get("input_tokens", 0) or 0) * rate_in / 1_000_000
        total += (d.get("output_tokens", 0) or 0) * rate_out / 1_000_000
    return round(total, 6)


def _response_text(response) -> str:
    """Concatenate text blocks. Responses on these models can start with
    (empty) thinking blocks, so never read content[0]."""
    return "".join(
        getattr(b, "text", "") for b in (getattr(response, "content", None) or [])
        if getattr(b, "type", None) == "text"
    )


def _client():
    if anthropic is None:
        return None, "sdk_missing"
    if not os.getenv("ANTHROPIC_API_KEY"):
        return None, "no_api_key"
    return anthropic.AsyncAnthropic(), None


# ── public API ───────────────────────────────────────────────────────────────

NUDGE_SYSTEM = (
    "You write single lines of copy for Koan, a calm wellbeing app. "
    "Write one or two short sentences, at most 25 words in total. "
    "Quiet, observational, plain words. No advice, no imperatives, no questions, "
    "no exclamation marks, no clichés, no emoji, no numbers or digits. "
    "Reply with the sentence only."
)

REFLECTION_SYSTEM = (
    "You are Koan, a calm behavioral companion. You write a short weekly "
    "reflection in a quiet, observational tone, like a sentence someone would "
    "underline in a book. Two or three sentences. No advice, no imperatives, "
    "no clichés, no medical or diagnostic language, no numbers or digits. "
    "Reply with the reflection only."
)


async def generate_nudge_copy(db, user_id: str, prompt: str, *, endpoint: str = "nudge_generate") -> Optional[str]:
    """One short nudge sentence from Claude, or None (caller uses static copy).

    `prompt` must contain only derived, non-identifying context.
    """
    if not await has_ai_consent(db, user_id):
        return None  # consent off: static copy, not an error
    client, why = _client()
    if client is None:
        await record_fallback(db, user_id, endpoint, why)
        return None
    response = None
    try:
        response = await client.messages.create(
            model=MODEL_NUDGE,
            max_tokens=MAX_TOKENS_NUDGE,
            output_config={"effort": EFFORT_NUDGE},
            system=NUDGE_SYSTEM,
            messages=[{"role": "user", "content": prompt}],
        )
    except Exception as e:
        await record_fallback(db, user_id, endpoint, f"api_error:{type(e).__name__}")
        await _log_usage(db, user_id, endpoint, MODEL_NUDGE, None, False)
        return None

    if response.stop_reason != "end_turn":
        await record_fallback(db, user_id, endpoint, f"stop_reason:{response.stop_reason}")
        await _log_usage(db, user_id, endpoint, MODEL_NUDGE, response, False)
        return None
    text = clean_copy(_response_text(response))
    if not passes_copy_guard(text, max_sentences=2, max_chars=200):
        await record_fallback(db, user_id, endpoint, "guard_rejected")
        await _log_usage(db, user_id, endpoint, MODEL_NUDGE, response, False)
        return None
    await _log_usage(db, user_id, endpoint, MODEL_NUDGE, response, True)
    return text


async def generate_weekly_reflection(db, user_id: str, prompt: str, *, endpoint: str = "weekly_narrative") -> Optional[str]:
    """Two-three sentence weekly reflection from Claude, or None."""
    if not await has_ai_consent(db, user_id):
        return None
    client, why = _client()
    if client is None:
        await record_fallback(db, user_id, endpoint, why)
        return None
    try:
        # Server-side fallback routes a safety-classifier decline to another
        # model inside the same call instead of failing.
        response = await client.beta.messages.create(
            model=MODEL_REFLECTION,
            max_tokens=MAX_TOKENS_REFLECTION,
            output_config={"effort": EFFORT_REFLECTION},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            system=REFLECTION_SYSTEM,
            messages=[{"role": "user", "content": prompt}],
        )
    except Exception as e:
        await record_fallback(db, user_id, endpoint, f"api_error:{type(e).__name__}")
        await _log_usage(db, user_id, endpoint, MODEL_REFLECTION, None, False)
        return None

    if response.stop_reason != "end_turn":
        await record_fallback(db, user_id, endpoint, f"stop_reason:{response.stop_reason}")
        await _log_usage(db, user_id, endpoint, MODEL_REFLECTION, response, False)
        return None
    text = clean_copy(_response_text(response))
    if not passes_copy_guard(text, max_sentences=3, max_chars=500):
        await record_fallback(db, user_id, endpoint, "guard_rejected")
        await _log_usage(db, user_id, endpoint, MODEL_REFLECTION, response, False)
        return None
    await _log_usage(db, user_id, endpoint, getattr(response, "model", MODEL_REFLECTION), response, True)
    return text


async def self_check() -> dict:
    """Synthetic call (no user data) to confirm the API key, model id and
    parameters work in this deployment. Used by GET /api/admin/ai-check."""
    client, why = _client()
    if client is None:
        return {"ok": False, "model": MODEL_NUDGE, "reason": why}
    try:
        response = await client.messages.create(
            model=MODEL_NUDGE,
            max_tokens=MAX_TOKENS_NUDGE,
            output_config={"effort": EFFORT_NUDGE},
            system=NUDGE_SYSTEM,
            messages=[{"role": "user", "content": "Write one calm observation about an ordinary afternoon."}],
        )
    except Exception as e:
        return {"ok": False, "model": MODEL_NUDGE, "reason": f"api_error:{type(e).__name__}: {e}"}
    text = clean_copy(_response_text(response))
    return {
        "ok": response.stop_reason == "end_turn" and passes_copy_guard(text, max_sentences=2, max_chars=200),
        "model": getattr(response, "model", MODEL_NUDGE),
        "stop_reason": response.stop_reason,
        "text": text,
        "output_tokens": getattr(response.usage, "output_tokens", None),
    }
