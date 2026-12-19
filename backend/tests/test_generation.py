import hashlib
import json
import subprocess
import sys

import pytest

from app.generation import DraftGeneration, GenerationError
from app.providers import CompletionResult, ModelInfo, ProviderError, TextDelta, TokenUsage
from app.venice import VeniceProvider
from conftest import update_metadata


CHAPTER = "lantern"
MODEL = "fictional-model"


class MockVenice(VeniceProvider):
    def __init__(self):
        super().__init__()
        self.catalog = [ModelInfo(MODEL, context_capacity=32000)]
        self.catalog_reads = 0
        self.requests = []
        self.events = [
            TextDelta("A lantern swung.\n"),
            TextDelta("Mira followed its light.\n"),
            CompletionResult(
                "completed", MODEL, "fictional-variant", "stop",
                TokenUsage(prompt_tokens=100, completion_tokens=12, cache_read_tokens=20),
                "request-1", "inference-1",
            ),
        ]

    def list_models(self):
        self.catalog_reads += 1
        return self.catalog

    def stream_completion(self, request):
        self.requests.append(request)
        for event in self.events:
            if isinstance(event, ProviderError):
                raise event
            yield event


@pytest.fixture
def generation(workspace):
    provider = MockVenice()
    return DraftGeneration(workspace, provider), provider


def test_approved_request_is_sent_and_saved_in_isolation(workspace, generation):
    service, provider = generation
    manuscript = f"chapters/{CHAPTER}/manuscript.md"
    update_metadata(workspace, manuscript, status="locked")
    original_files = {path: path.read_bytes() for path in workspace.rglob("*.md")}
    preview = service.prepare(CHAPTER, model=MODEL, retain_prompt=True)
    expected = preview["request_preview"]
    preview["request_preview"] = {}
    preview["source_hashes"].clear()
    assert not (workspace / "runs").exists()
    assert provider.catalog_reads == 0
    assert provider.requests == []

    result = service.run(preview["approval_id"])
    directory = workspace / "runs" / result["run_id"]
    record = json.loads((directory / "request.json").read_text(encoding="utf-8"))
    sent = provider.requests[0]
    assert sent.payload() == expected == record["payload"]
    assert sent.body == json.dumps(expected, ensure_ascii=False, indent=2).encode("utf-8")
    assert sent.payload()["venice_parameters"]["include_venice_system_prompt"] is False
    assert record["payload_sha256"] == hashlib.sha256(sent.body).hexdigest()
    assert manuscript in record["source_hashes"]
    assert record["estimated_total_tokens"] == preview["budget"]["estimated_total_tokens"]
    assert (directory / "candidate.md").read_bytes() == b"A lantern swung.\nMira followed its light.\n"
    assert result == json.loads((directory / "result.json").read_text(encoding="utf-8"))
    assert result["status"] == "completed"
    assert result["started_at"] <= result["finished_at"]
    assert result["resolved_model"] == "fictional-variant"
    assert result["inference_request_id"] == "inference-1"
    assert result["usage"]["cache_read_tokens"] == 20
    assert result["usage"]["total_tokens"] is None
    assert result["estimated_cost_usd"] is None
    assert {path: path.read_bytes() for path in original_files} == original_files
    with pytest.raises(GenerationError, match="Approve"):
        service.run(preview["approval_id"])
    assert len(provider.requests) == 1


def test_approval_is_current_and_bound_to_service(generation, workspace):
    service, provider = generation
    old = service.prepare(CHAPTER, model=MODEL)
    current = service.prepare(CHAPTER, model=MODEL)
    for target, approval in [(service, old), (DraftGeneration(workspace, provider), current)]:
        with pytest.raises(GenerationError, match="Approve"):
            target.run(approval["approval_id"])
    assert not provider.requests
    assert provider.catalog_reads == 0


@pytest.mark.parametrize("during_catalog", [False, True])
def test_source_changes_require_a_fresh_preview(workspace, generation, monkeypatch, during_catalog):
    service, provider = generation
    preview = service.prepare(CHAPTER, model=MODEL)
    outline = workspace / "chapters" / CHAPTER / "outline.md"

    def change_outline():
        outline.write_bytes(outline.read_bytes() + b"\nA different approved beat.\n")
        return provider.catalog

    if during_catalog:
        monkeypatch.setattr(provider, "list_models", change_outline)
    else:
        change_outline()
    with pytest.raises(GenerationError, match="Prepare a new preview"):
        service.run(preview["approval_id"])
    assert not provider.requests
    assert not (workspace / "runs").exists()


@pytest.mark.parametrize(("catalog", "message"), [
    ([], "unavailable"),
    ([ModelInfo(MODEL, context_capacity=32000, offline=True)], "unavailable"),
    ([ModelInfo(MODEL)], "does not specify"),
    ([ModelInfo(MODEL, context_capacity=10)], "exceeds"),
])
def test_catalog_validation_blocks_inference(workspace, generation, catalog, message):
    service, provider = generation
    provider.catalog = catalog
    preview = service.prepare(CHAPTER, model=MODEL)
    with pytest.raises(GenerationError, match=message):
        service.run(preview["approval_id"])
    assert not provider.requests
    assert not (workspace / "runs").exists()


def test_author_context_limit_blocks_before_catalog(generation):
    service, provider = generation
    preview = service.prepare(CHAPTER, model=MODEL, context_capacity=10)
    assert preview["budget"]["status"] == "exceeded"
    assert len(preview["request_preview"]["messages"]) > 1
    with pytest.raises(GenerationError, match="supplied context limit"):
        service.run(preview["approval_id"])
    assert provider.catalog_reads == 0


@pytest.mark.parametrize(("events", "status", "text"), [
    ([TextDelta("First light."), ProviderError("The connection failed.")], "incomplete", "First light."),
    ([TextDelta("First light.")], "incomplete", "First light."),
    ([ProviderError("The provider denied access.", http_status=403)], "failed", ""),
    ([TextDelta("First light."), CompletionResult("incomplete", MODEL, None, "length", None, None, None)],
     "incomplete", "First light."),
])
def test_terminal_status_and_partial_draft_are_saved(workspace, generation, events, status, text):
    service, provider = generation
    provider.events = events
    preview = service.prepare(CHAPTER, model=MODEL)
    result = service.run(preview["approval_id"])
    directory = workspace / "runs" / result["run_id"]
    assert (directory / "candidate.md").read_text(encoding="utf-8") == text
    assert result["status"] == status
    assert result["usage"] is None
    assert result["finished_at"]
    assert "payload" not in json.loads((directory / "request.json").read_text(encoding="utf-8"))
    assert len(provider.requests) == 1


def test_running_record_is_recovered_without_inference(workspace, generation):
    service, provider = generation
    directory = workspace / "runs" / ("a" * 32)
    directory.mkdir(parents=True)
    candidate = directory / "candidate.md"
    candidate.write_text("Surviving prose.", encoding="utf-8")
    result_path = directory / "result.json"
    result_path.write_text('{"status": "running"}', encoding="utf-8")
    assert service.recover_interrupted() == 1
    assert service.recover_interrupted() == 0
    assert json.loads(result_path.read_text(encoding="utf-8"))["status"] == "incomplete"
    assert candidate.read_text(encoding="utf-8") == "Surviving prose."
    assert not provider.requests


def test_active_run_flushes_prose_and_blocks_other_generation(workspace, generation, monkeypatch):
    service, provider = generation
    second = DraftGeneration(workspace, provider)
    other_preview = second.prepare(CHAPTER, model=MODEL)
    preview = service.prepare(CHAPTER, model=MODEL)

    def stream(_request):
        yield TextDelta("First light.")
        [directory] = (workspace / "runs").iterdir()
        assert (directory / "candidate.md").read_bytes() == b"First light."
        assert json.loads((directory / "result.json").read_text(encoding="utf-8"))["status"] == "running"
        with pytest.raises(GenerationError, match="in progress"):
            second.run(other_preview["approval_id"])
        with pytest.raises(GenerationError, match="in progress"):
            second.recover_interrupted()
        yield CompletionResult("completed", MODEL, MODEL, "stop", None, None, None)

    monkeypatch.setattr(provider, "stream_completion", stream)
    assert service.run(preview["approval_id"])["status"] == "completed"


def test_closing_stream_preserves_partial_candidate(generation):
    service, provider = generation
    events = service.stream(service.prepare(CHAPTER, model=MODEL)["approval_id"])
    try:
        _, start = next(events)
        assert next(events) == ("delta", {"text": "A lantern swung.\n"})
    finally:
        events.close()
    review = service.read_candidate(start["run_id"])
    assert review["result"]["status"] == "cancelled"
    assert review["candidate"] == "A lantern swung.\n"
    assert len(provider.requests) == 1


def test_redirected_runs_directory_blocks_writes(workspace, tmp_path, generation):
    service, provider = generation
    destination = tmp_path / "outside"
    destination.mkdir()
    if sys.platform == "win32":
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(workspace / "runs"), str(destination)],
            check=True, capture_output=True,
        )
    else:
        (workspace / "runs").symlink_to(destination, target_is_directory=True)
    preview = service.prepare(CHAPTER, model=MODEL)
    with pytest.raises(GenerationError, match="Redirected"):
        service.run(preview["approval_id"])
    with pytest.raises(GenerationError, match="Redirected"):
        service.recover_interrupted()
    assert not provider.requests
    assert list(destination.iterdir()) == []


def test_editorial_stale_sources_stop_remaining_passes_and_release_generation(workspace, generation):
    from app.editorial import ReviewOptions
    from app.workspace import Workspace

    service, provider = generation
    target = workspace / "chapters" / CHAPTER / "manuscript.md"
    target.write_bytes(target.read_bytes() + b"\nMira waited.\n")
    ws = Workspace(workspace)
    options = ReviewOptions(chapter_id=CHAPTER, manuscript_sha256=ws.chapters[CHAPTER].sha256,
                            project_sha256=ws.project.sha256, passes=[
                                {"kind": "dialogue", "model": MODEL}, {"kind": "sequencing", "model": MODEL},
                            ])
    provider.events = [TextDelta('{"findings":[]}'), CompletionResult("completed", MODEL, MODEL, "stop", None, None, None)]
    approved = service.editorial.prepare(options)
    stream = service.editorial.stream(approved["approval_id"])
    assert next(stream)[0] == "start"
    assert next(stream)[1]["status"] == "running"
    assert next(stream)[1]["status"] == "completed"
    target.write_bytes(target.read_bytes() + b"The tide changed.\n")
    done = list(stream)[-1][1]
    assert done["status"] == "partial" and done["stale"]
    assert [row["status"] for row in done["passes"]] == ["completed", "incomplete"]
    assert len(provider.requests) == 1
    ordinary = service.prepare(CHAPTER, model=MODEL)
    assert service.run(ordinary["approval_id"])["status"] == "completed"


@pytest.mark.parametrize("mode", ["cancel", "disconnect", "capacity", "reasoning"])
def test_editorial_interruption_and_budget(workspace, generation, mode):
    from threading import Event

    from app.editorial import ReviewOptions
    from app.workspace import Workspace

    service, provider = generation
    target = workspace / "chapters" / CHAPTER / "manuscript.md"
    target.write_bytes(target.read_bytes() + b"\nMira waited.\n")
    ws = Workspace(workspace)
    options = ReviewOptions(chapter_id=CHAPTER, manuscript_sha256=ws.chapters[CHAPTER].sha256,
                            project_sha256=ws.project.sha256, passes=[
                                {"kind": "dialogue", "model": MODEL, "max_completion_tokens": 128},
                                {"kind": "sequencing", "model": MODEL},
                            ])
    provider.events = [CompletionResult("incomplete", MODEL, MODEL, "length",
                                        TokenUsage(prompt_tokens=20, completion_tokens=128, reasoning_tokens=128),
                                        None, None)] if mode == "reasoning" else [
        TextDelta('{"findings":[]}'), CompletionResult("completed", MODEL, MODEL, "stop", None, None, None),
    ]
    if mode == "capacity":
        provider.catalog = [ModelInfo(MODEL, context_capacity=100)]
        service.refresh_models()
    approved = service.editorial.prepare(options)
    event = Event()
    stream = service.editorial.stream(approved["approval_id"], event)
    if mode == "capacity":
        assert approved["passes"][0]["budget_status"] == "exceeded"
        with pytest.raises(GenerationError, match="capacity"):
            next(stream)
        assert provider.requests == []
    else:
        run_id = next(stream)[1]["run_id"]
        assert next(stream)[1]["status"] == "running"
        assert next(stream)[1]["status"] == ("incomplete" if mode == "reasoning" else "completed")
        if mode == "cancel":
            event.set()
        if mode == "disconnect":
            stream.close()
        elif mode == "reasoning":
            assert list(stream)[-1][1]["passes"][0]["error"]["message"] == "Reported reasoning used the completion budget."
        else:
            list(stream)
        result = service.editorial.read(run_id)
        assert result["status"] == "partial"
        assert len(provider.requests) == (2 if mode == "reasoning" else 1)
        if mode == "cancel":
            assert result["passes"][1]["status"] == "cancelled"
        if mode == "disconnect":
            assert result["passes"][1]["status"] == "incomplete"
    service.prepare(CHAPTER, model=MODEL)


def test_editorial_capability_gating_and_interrupted_run_recovery(workspace, generation):
    from app.editorial import ReviewOptions
    from app.metadata import WorkspaceError
    from app.workspace import Workspace

    service, provider = generation
    target = workspace / "chapters" / CHAPTER / "manuscript.md"
    target.write_bytes(target.read_bytes() + b"\nMira waited.\n")
    ws = Workspace(workspace)
    settings = dict(kind="continuity", model=MODEL, structured=True, low_reasoning=True)
    options = ReviewOptions(chapter_id=CHAPTER, manuscript_sha256=ws.chapters[CHAPTER].sha256,
                            project_sha256=ws.project.sha256, passes=[settings])
    with pytest.raises(WorkspaceError, match="advertise"):
        service.editorial.prepare(options)
    provider.catalog = [ModelInfo(MODEL, context_capacity=32000, metadata={"model_spec": {
        "capabilities": {"supportsResponseSchema": True}, "constraints": {"reasoningEffort": ["low"]},
    }})]
    service.refresh_models()
    preview = service.editorial.prepare(options)
    payload = preview["passes"][0]["request_preview"]
    assert payload["reasoning_effort"] == "low"
    assert payload["response_format"]["type"] == "json_schema"
    assert provider.requests == []
    stream = service.editorial.stream(preview["approval_id"])
    run_id = next(stream)[1]["run_id"]
    saved = service.editorial.read(run_id)
    stream.close()
    # Simulate the files observed after a process stopped before its generator could close.
    result = workspace / "runs" / run_id / "result.json"
    result.write_text(json.dumps(saved), encoding="utf-8")
    assert service.recover_interrupted() == 1
    recovered = service.editorial.read(run_id)
    assert recovered["status"] == "incomplete" and recovered["passes"][0]["status"] == "incomplete"
    assert provider.requests == []
