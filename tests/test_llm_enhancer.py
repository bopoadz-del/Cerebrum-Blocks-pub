"""Tests for the LLM enhancer block against the configured LLM provider.

The block calls whatever provider the operator configures (LLM_PROVIDER /
LLM_BASE_URL / LLM_MODEL / LLM_API_KEY) through app.core.llm_client. These
tests never hit a real API — they install an httpx MockTransport so the JSON
parsing / filtering logic is still exercised.

- ``is_active()`` is False when no provider is configured.
- ``enhance_*`` short-circuit to ``{"additions": [], "skipped": True, ...}``
  when no provider is configured.
- With a doubled provider reply returning JSON additions, ``enhance_quantities``
  parses them and reports the provider/model that answered; bad JSON surfaces
  as an error, not a raise and not an empty success.
- ``process()`` dispatches on ``params.action`` and errors on unknown.
"""

from __future__ import annotations

import pytest

from app.blocks.llm_enhancer import LLMEnhancerBlock
from tests import llm_fakes


def _provider_says(monkeypatch: pytest.MonkeyPatch, content_text: str, provider: str = "openai_compatible"):
    llm_fakes.configure(monkeypatch, provider)
    return llm_fakes.install(
        monkeypatch, lambda body, req: llm_fakes.reply_for(provider, content_text)
    )


def _no_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    llm_fakes.clear(monkeypatch)


# ── is_active() ────────────────────────────────────────────────────────────


def test_is_active_false_without_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    _no_provider(monkeypatch)
    assert LLMEnhancerBlock().is_active() is False


def test_is_active_true_with_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    llm_fakes.configure(monkeypatch)
    assert LLMEnhancerBlock().is_active() is True


# ── enhance_* short-circuit when no provider ───────────────────────────────


@pytest.mark.asyncio
async def test_enhance_quantities_skipped_without_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    _no_provider(monkeypatch)
    out = await LLMEnhancerBlock().enhance_quantities("some text", {})
    assert out == {"additions": [], "skipped": True, "reason": "client_unavailable"}


@pytest.mark.asyncio
async def test_enhance_risks_skipped_without_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    _no_provider(monkeypatch)
    out = await LLMEnhancerBlock().enhance_risks("some text", [])
    assert out == {"additions": [], "skipped": True, "reason": "client_unavailable"}


@pytest.mark.asyncio
async def test_enhance_rfis_skipped_without_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    _no_provider(monkeypatch)
    out = await LLMEnhancerBlock().enhance_rfis("some text", [])
    assert out == {"additions": [], "skipped": True, "reason": "client_unavailable"}


# ── happy path with a doubled provider reply ───────────────────────────────


@pytest.mark.asyncio
async def test_enhance_quantities_parses_additions(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = (
        '{"additions": ['
        '{"item": "switchgear_400v", "quantity": 6, "unit": "ea", '
        '"category": "electrical", "source_quote": "400V switchgear: 6 ea"}'
        "]}"
    )
    calls = _provider_says(monkeypatch, payload)
    out = await LLMEnhancerBlock().enhance_quantities(
        "Document text mentioning 400V switchgear: 6 ea",
        {"floor_area_m2": {"quantity": 1000, "unit": "m2"}},
    )
    assert out.get("additions"), "expected at least one parsed addition"
    assert out["additions"][0]["item"] == "switchgear_400v"
    assert out["additions"][0]["quantity"] == 6
    assert out["provider"] == "openai_compatible"
    assert out["model"] == llm_fakes.TEST_MODEL

    # The chat call shape: system + user messages, token cap,
    # BASELINE + DOCUMENT TEXT in the user content.
    assert len(calls) == 1
    body = calls[0]["body"]
    assert body["max_tokens"] == 4000
    roles = [m["role"] for m in body["messages"]]
    assert roles == ["system", "user"]
    user_content = body["messages"][1]["content"]
    assert "BASELINE:" in user_content
    assert "DOCUMENT TEXT:" in user_content


@pytest.mark.asyncio
async def test_enhance_quantities_on_the_anthropic_family(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _provider_says(monkeypatch, '{"additions": [{"item": "pile_cap", "quantity": 2}]}', "anthropic")
    out = await LLMEnhancerBlock().enhance_quantities("two pile caps", {})
    assert out["additions"][0]["item"] == "pile_cap"
    assert out["provider"] == "anthropic"
    body = calls[0]["body"]
    assert body["max_tokens"] == 4000
    assert [m["role"] for m in body["messages"]] == ["user"]
    assert "BASELINE:" in body["messages"][0]["content"][0]["text"]
    assert body["system"]


@pytest.mark.asyncio
async def test_enhance_quantities_handles_bad_json(monkeypatch: pytest.MonkeyPatch) -> None:
    _provider_says(monkeypatch, "this is not JSON at all, just prose")
    out = await LLMEnhancerBlock().enhance_quantities("some doc text", {})
    assert out["additions"] == []
    assert "error" in out
    assert "json_parse_failed" in out["error"]


@pytest.mark.asyncio
async def test_enhance_rfis_filters_short_questions(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = (
        '{"additions": ['
        '{"category": "clarification", "subject": "Beam size", '
        '"question": "What is the steel grade for the W14x90 beams on level 3?", '
        '"discipline": "Structural", "severity": "medium", '
        '"source_quote": "W14x90 beams TBD"},'
        '{"category": "clarification", "subject": "TBD", '
        '"question": "TBD", "discipline": "Architecture", '
        '"severity": "low", "source_quote": "TBD"}'
        "]}"
    )
    _provider_says(monkeypatch, payload)
    out = await LLMEnhancerBlock().enhance_rfis("text mentioning W14x90 beams TBD", [])
    assert len(out["additions"]) == 1
    assert "steel grade" in out["additions"][0]["question"]


# ── process() dispatch ─────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_process_status_reports_inactive(monkeypatch: pytest.MonkeyPatch) -> None:
    _no_provider(monkeypatch)
    out = await LLMEnhancerBlock().process({}, {"action": "status"})
    assert out["status"] == "success"
    assert out["is_active"] is False
    assert out["provider"] is None
    assert out["model"] is None
    assert "no LLM provider configured" in out["reason"]


@pytest.mark.asyncio
async def test_process_status_reports_active(monkeypatch: pytest.MonkeyPatch) -> None:
    llm_fakes.configure(monkeypatch, "anthropic")
    out = await LLMEnhancerBlock().process({}, {"action": "status"})
    assert out["status"] == "success"
    assert out["is_active"] is True
    assert out["provider"] == "anthropic"
    assert out["model"] == llm_fakes.TEST_MODEL


@pytest.mark.asyncio
async def test_process_dispatches_enhance_quantities(monkeypatch: pytest.MonkeyPatch) -> None:
    _provider_says(
        monkeypatch,
        '{"additions": [{"item": "rebar_20mm", "quantity": 1500, '
        '"unit": "kg", "category": "concrete", "source_quote": "20mm rebar: 1500 kg"}]}',
    )
    out = await LLMEnhancerBlock().process(
        {"text": "doc...", "baseline": {}}, {"action": "enhance_quantities"}
    )
    assert out["status"] == "success"
    assert out["additions"][0]["item"] == "rebar_20mm"


@pytest.mark.asyncio
async def test_process_reports_an_unparseable_reply_as_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    _provider_says(monkeypatch, "prose, not JSON")
    out = await LLMEnhancerBlock().process(
        {"text": "doc...", "baseline": {}}, {"action": "enhance_quantities"}
    )
    assert out["status"] == "error"
    assert "json_parse_failed" in out["error"]


@pytest.mark.asyncio
async def test_process_dispatches_enhance_risks(monkeypatch: pytest.MonkeyPatch) -> None:
    _provider_says(monkeypatch, '{"additions": []}')
    out = await LLMEnhancerBlock().process(
        {"text": "doc...", "baseline": []}, {"action": "enhance_risks"}
    )
    assert out["status"] == "success"
    assert out["additions"] == []


@pytest.mark.asyncio
async def test_process_dispatches_enhance_rfis(monkeypatch: pytest.MonkeyPatch) -> None:
    _provider_says(monkeypatch, '{"additions": []}')
    out = await LLMEnhancerBlock().process(
        {"text": "doc...", "baseline": []}, {"action": "enhance_rfis"}
    )
    assert out["status"] == "success"
    assert out["additions"] == []


@pytest.mark.asyncio
async def test_process_unknown_action_errors() -> None:
    out = await LLMEnhancerBlock().process({}, {"action": "do_something_undefined"})
    assert out["status"] == "error"
    assert "Unknown action" in out["error"]
