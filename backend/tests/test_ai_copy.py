from types import SimpleNamespace

import pytest

import ai_copy


def _resp(text, stop_reason="end_turn", with_thinking=True):
    blocks = []
    if with_thinking:
        blocks.append(SimpleNamespace(type="thinking", thinking=""))
    blocks.append(SimpleNamespace(type="text", text=text))
    return SimpleNamespace(
        content=blocks, stop_reason=stop_reason, model="claude-haiku-5-5",
        usage=SimpleNamespace(input_tokens=40, output_tokens=20),
    )


class FakeClient:
    def __init__(self, response=None, exc=None):
        self._response, self._exc = response, exc
        self.calls = []
        self.messages = SimpleNamespace(create=self._create)
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    async def _create(self, **kwargs):
        self.calls.append(kwargs)
        if self._exc:
            raise self._exc
        return self._response


@pytest.fixture(autouse=True)
def _reset_counts():
    ai_copy.FALLBACK_COUNTS.clear()


async def _consent(db, user_id="u1", value=True):
    await db.preferences.insert_one({"user_id": user_id, "ai_consent": value})


@pytest.mark.parametrize("text,ok", [
    ("Attention has been in many places at once.", True),
    ("One. Two.", True),
    ("One. Two. Three.", False),          # too many sentences
    ("You picked up the phone 12 times.", False),  # digits never allowed
    ("", False),
    ("   ", False),
    ("x" * 201, False),
])
def test_copy_guard(text, ok):
    assert ai_copy.passes_copy_guard(text, max_sentences=2, max_chars=200) is ok


def test_default_models_match_brief():
    assert ai_copy.MODEL_NUDGE == "claude-haiku-5-5"
    assert ai_copy.MODEL_REFLECTION == "claude-sonnet-5-5"


async def test_no_consent_means_no_call_and_no_fallback_logged(mock_db, monkeypatch):
    fake = FakeClient(_resp("Quiet."))
    monkeypatch.setattr(ai_copy, "_client", lambda: (fake, None))
    await _consent(mock_db, value=False)
    assert await ai_copy.generate_nudge_copy(mock_db, "u1", "p") is None
    assert fake.calls == []
    assert await mock_db.ai_fallbacks.count_documents({}) == 0


async def test_missing_key_is_a_counted_fallback(mock_db, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    await _consent(mock_db)
    assert await ai_copy.generate_nudge_copy(mock_db, "u1", "p") is None
    assert ai_copy.FALLBACK_COUNTS["nudge_generate:no_api_key"] == 1
    assert await mock_db.ai_fallbacks.count_documents({"reason": "no_api_key"}) == 1


async def test_reads_text_after_thinking_block_and_sends_effort(mock_db, monkeypatch):
    fake = FakeClient(_resp("The afternoon has a slower edge to it."))
    monkeypatch.setattr(ai_copy, "_client", lambda: (fake, None))
    await _consent(mock_db)
    out = await ai_copy.generate_nudge_copy(mock_db, "u1", "prompt")
    assert out == "The afternoon has a slower edge to it."
    call = fake.calls[0]
    assert call["model"] == "claude-haiku-5-5"
    assert call["output_config"] == {"effort": "low"}
    assert "temperature" not in call
    assert call["max_tokens"] >= 1024
    usage = await mock_db.api_usage.find_one({"user_id": "u1"})
    assert usage["success"] is True and usage["model"] == "claude-haiku-5-5"


@pytest.mark.parametrize("response,reason", [
    (_resp("Fine.", stop_reason="max_tokens"), "stop_reason:max_tokens"),
    (_resp("Fine.", stop_reason="refusal"), "stop_reason:refusal"),
    (_resp("You did 3 things."), "guard_rejected"),
])
async def test_bad_outputs_fall_back(mock_db, monkeypatch, response, reason):
    monkeypatch.setattr(ai_copy, "_client", lambda: (FakeClient(response), None))
    await _consent(mock_db)
    assert await ai_copy.generate_nudge_copy(mock_db, "u1", "p") is None
    assert ai_copy.FALLBACK_COUNTS[f"nudge_generate:{reason}"] == 1


async def test_api_error_falls_back(mock_db, monkeypatch):
    monkeypatch.setattr(ai_copy, "_client", lambda: (FakeClient(exc=RuntimeError("boom")), None))
    await _consent(mock_db)
    assert await ai_copy.generate_nudge_copy(mock_db, "u1", "p") is None
    assert ai_copy.FALLBACK_COUNTS["nudge_generate:api_error:RuntimeError"] == 1


async def test_reflection_uses_sonnet_with_server_side_fallback(mock_db, monkeypatch):
    fake = FakeClient(_resp("The week moved quietly. Some evenings ran long."))
    monkeypatch.setattr(ai_copy, "_client", lambda: (fake, None))
    await _consent(mock_db)
    out = await ai_copy.generate_weekly_reflection(mock_db, "u1", "prompt")
    assert out.startswith("The week")
    call = fake.calls[0]
    assert call["model"] == "claude-sonnet-5-5"
    assert call["fallbacks"] == "default"
    assert "server-side-fallback-2026-07-01" in call["betas"]


def test_cost_estimate_uses_model_rates():
    docs = [
        {"model": "claude-haiku-5-5", "input_tokens": 1_000_000, "output_tokens": 0},
        {"model": "claude-sonnet-5-5", "input_tokens": 0, "output_tokens": 1_000_000},
    ]
    assert ai_copy.estimate_cost_usd(docs) == pytest.approx(10.10)


async def test_nudge_content_uses_static_explanation_and_fallback(mock_db, monkeypatch):
    import nudge_engine
    monkeypatch.setattr(ai_copy, "_client", lambda: (FakeClient(_resp("Model line here.")), None))
    await _consent(mock_db)
    msg, why = await nudge_engine.generate_nudge_content(
        "attention_limit", {"threshold_minutes": 90}, {}, mock_db, "u1")
    assert msg == "Model line here."
    assert why == nudge_engine.FALLBACK_COPY["attention_limit"][1]
    # without consent: static copy (attention_limit used to have none)
    await mock_db.preferences.update_one({"user_id": "u1"}, {"$set": {"ai_consent": False}})
    msg2, _ = await nudge_engine.generate_nudge_content(
        "attention_limit", {"threshold_minutes": 90}, {}, mock_db, "u1")
    assert msg2 == nudge_engine.FALLBACK_COPY["attention_limit"][0]
