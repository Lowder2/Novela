import json

import pytest

from app.chapter_records import body_digest
from app.character_analysis import TextAnalysis
from app.editorial import ReviewOptions, RevisionOptions
from app.generation import DraftGeneration, GenerationError
from app.providers import CompletionResult, ModelInfo, OpenAIProvider, TextDelta, TokenUsage
from app.settings import CompletionLimits
from app.workspace import Workspace
from test_generation import CHAPTER, MODEL, TUNING_FIELDS, MockVenice


PROFILE = "bible/characters/mira.md"


@pytest.mark.parametrize("field", ["max_completion_tokens", "max_tokens"])
def test_provider_sends_only_the_configured_ceiling_field(field):
    provider = OpenAIProvider("http://127.0.0.1:8001", api_key_env=None, completion_token_field=field)
    messages = [{"role": "user", "content": "Fictional request."}]
    unlimited = provider.prepare_completion(MODEL, messages).payload()
    limited = provider.prepare_completion(MODEL, messages, 725).payload()
    assert {"max_completion_tokens", "max_tokens"}.isdisjoint(unlimited)
    assert limited == unlimited | {field: 725}


@pytest.mark.parametrize("enabled", [False, True])
def test_completion_policy_applies_to_text_workflows(workspace, enabled):
    provider = MockVenice()
    provider.catalog = [ModelInfo(MODEL, 32000, pricing_usd_per_million={"input": 2, "output": 3, "cache_write": 5})]
    service = DraftGeneration(workspace, provider, CompletionLimits(enabled, 1800))
    service.refresh_models()
    target = workspace / "chapters" / CHAPTER / "manuscript.md"
    quote = "Mira waited by the lantern."
    target.write_bytes(target.read_bytes() + b"\n" + quote.encode())
    original = target.read_bytes()
    ws = Workspace(workspace)
    chapter = ws.chapters[CHAPTER]
    usage = TokenUsage(100, 40, total_tokens=140, reasoning_tokens=16)

    def mock_reply(text):
        provider.events = [TextDelta(text), CompletionResult("completed", MODEL, MODEL, "stop", usage, None, None)]

    def check_preview(preview, effective_ceiling):
        payload = preview["request_preview"]
        assert "max_tokens" not in payload
        if enabled:
            assert payload["max_completion_tokens"] == effective_ceiling
        else:
            assert "max_completion_tokens" not in payload
        assert TUNING_FIELDS.isdisjoint(payload)
        assert payload["venice_parameters"]["include_venice_system_prompt"] is False
        budget = preview.get("budget", preview)
        assert budget["max_cost_usd"] == (None if enabled else pytest.approx(0.16))
        assert (budget["estimated_cost_usd"] is not None) == enabled
        return payload

    for operation, selection, override in [
        ("draft", None, None), ("continue", None, 850), ("revise", (0, 5), 600),
    ]:
        mock_reply("She lit the wick.")
        draft = service.prepare(CHAPTER, model=MODEL, draft_mode="quick", operation=operation,
                                selection=selection, instruction="Keep Mira near the lantern.",
                                target_words=397, max_completion_tokens=override)
        payload = check_preview(draft, override or 1800)
        assert any("397" in message["content"] for message in payload["messages"])
        result = service.run(draft["approval_id"])
        assert provider.requests[-1].payload() == payload
        assert result["status"] == "completed" and result["target_words"] == 397
        assert result["usage"]["reasoning_tokens"] == 16
        assert result["estimated_cost_usd"] == pytest.approx(0.00032)

    mock_reply(json.dumps({"events": ["Mira waited."], "ending_state": "Mira is waiting.",
                           "unresolved": [], "lore_suggestions": []}))
    record = service.prepare_chapter_record(CHAPTER, MODEL, body_digest(chapter.body))
    payload = check_preview(record, 1800)
    assert service.run(record["approval_id"])["status"] == "completed"
    assert provider.requests[-1].payload() == payload

    mock_reply(json.dumps({"findings": [{"quote": quote, "priority": "HIGH", "reason": "Clarify why she waited.",
                                         "evidence": "", "suggestion": "Mention the signal."}]}))
    reviews = service.editorial.prepare(ReviewOptions(
        chapter_id=CHAPTER, manuscript_sha256=chapter.sha256, project_sha256=ws.project.sha256,
        passes=[{"kind": "dialogue", "model": MODEL, "max_completion_tokens": 700},
                {"kind": "continuity", "model": MODEL}],
    ))
    payloads = [check_preview(row, limit) for row, limit in zip(reviews["passes"], (700, 1800), strict=True)]
    assert reviews["max_cost_usd"] == (None if enabled else pytest.approx(0.32))
    batch = list(service.editorial.stream(reviews["approval_id"]))[-1][1]
    assert batch["status"] == "completed"
    assert [req.payload() for req in provider.requests[-2:]] == payloads
    assert [row["settings"]["max_completion_tokens"] for row in batch["passes"]] == [700, None]

    mock_reply("Mira waited for the signal.")
    finding_id = batch["passes"][0]["findings"][0]["id"]
    service.editorial.decide(batch["run_id"], finding_id, "selected")
    replacement = service.editorial.prepare_revision(RevisionOptions(
        batch_id=batch["run_id"], finding_ids=[finding_id], model=MODEL,
        manuscript_sha256=chapter.sha256, project_sha256=ws.project.sha256, max_completion_tokens=900,
    ))
    payload = check_preview(replacement, 900)
    assert service.run(replacement["approval_id"])["status"] == "completed"
    assert provider.requests[-1].payload() == payload

    mock_reply('{"proposals":[]}')
    source = ws.read(PROFILE).body.replace("\r\n", "\n")
    analysis = service.character_analysis.prepare_text(TextAnalysis(
        path=PROFILE, model=MODEL, start=0, end=len(source),
    ))
    payload = check_preview(analysis, 1800)
    result = list(service.character_analysis.stream(analysis["approval_id"]))[-1][1]
    assert result["status"] == "completed" and result["usage"]["reasoning_tokens"] == 16
    assert provider.requests[-1].payload() == payload
    assert len(provider.requests) == 8
    assert target.read_bytes() == original


def test_catalog_capacity_is_checked_with_and_without_a_ceiling(workspace):
    provider = MockVenice()
    service = DraftGeneration(workspace, provider, CompletionLimits(True, 32000))
    service.refresh_models()
    limited = service.prepare(CHAPTER, model=MODEL)
    assert limited["budget"]["status"] == "exceeded"
    with pytest.raises(GenerationError, match="context capacity"):
        service.run(limited["approval_id"])

    service.configure_completion_limits(CompletionLimits(False, 32000))
    unlimited = service.prepare(CHAPTER, model=MODEL, max_completion_tokens=32000)
    assert unlimited["budget"]["status"] == "within"
    assert unlimited["budget"]["max_cost_usd"] is None
    provider.catalog = [ModelInfo(MODEL, 100)]
    with pytest.raises(GenerationError, match="context capacity"):
        service.run(unlimited["approval_id"])
    assert provider.requests == []
