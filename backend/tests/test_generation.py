import hashlib
import json
import subprocess
import sys
from contextlib import closing
from threading import Event

import pytest

from app import generation as generation_module
from app.generation import DraftGeneration, GenerationError
from app.metadata import WorkspaceError
from app.providers import CompletionResult, ModelInfo, ProviderError, TextDelta, TokenUsage
from app.venice import VeniceProvider
from app.workspace import Workspace, create_workspace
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


@pytest.mark.parametrize("operation", ["draft", "continue"])
@pytest.mark.parametrize("write_manuscript", [False, True], ids=["before-manuscript-write", "after-manuscript-write"])
def test_acceptance_retry_recovers_from_interrupted_write(workspace, generation, monkeypatch, operation, write_manuscript):
    service, provider = generation
    manuscript = workspace / "chapters" / CHAPTER / "manuscript.md"
    original = manuscript.read_bytes()
    preview = service.prepare(CHAPTER, model=MODEL, operation=operation)
    run_id = service.run(preview["approval_id"])["run_id"]
    write_result = generation_module._write_result
    replace_file = generation_module.replace_file

    def fail_acceptance_record(directory, result):
        if result.get("accepted_at"):
            raise OSError("simulated interruption")
        write_result(directory, result)

    def fail_manuscript(path, contents):
        if path == manuscript:
            raise OSError("simulated interruption")
        replace_file(path, contents)

    with monkeypatch.context() as patch:
        if write_manuscript:
            patch.setattr(generation_module, "_write_result", fail_acceptance_record)
        else:
            patch.setattr(generation_module, "replace_file", fail_manuscript)
        with pytest.raises(OSError, match="simulated interruption"):
            service.accept(run_id)

    interrupted = manuscript.read_bytes()
    assert (interrupted != original) == write_manuscript
    restarted = DraftGeneration(workspace, provider)
    accepted = restarted.accept(run_id)
    saved = manuscript.read_bytes()
    assert saved != original
    if write_manuscript:
        assert saved == interrupted
    assert accepted["sha256"] == hashlib.sha256(saved).hexdigest()
    assert saved.count(b"A lantern swung.") == 1
    assert (workspace / "runs" / run_id / "previous.md").read_bytes() == original
    assert restarted.read_candidate(run_id)["result"]["accepted_at"]
    with pytest.raises(GenerationError, match="already been accepted"):
        restarted.accept(run_id)


@pytest.mark.parametrize("outcome", ["failed", "cancelled"])
def test_retry_new_chapter_after_creation_reuses_empty_draft(workspace, generation, outcome):
    service, provider = generation
    original = Workspace(workspace)
    position = 1
    preview = service.prepare(model=MODEL, instruction="Meet at the harbor.",
                              new_chapter_position=position, project_sha256=original.project.sha256)
    intended_id = preview["destination"]["chapter_id"]
    assert Workspace(workspace).order == original.order
    assert not (workspace / "chapters" / intended_id).exists()
    original_events = provider.events
    cancelled = Event()
    if outcome == "failed":
        provider.events = [ProviderError("Mock inference failed.")]
    with closing(service.stream(preview["approval_id"], cancelled)) as events:
        event, start = next(events)
        assert event == "start" and start["chapter_id"] == intended_id
        if outcome == "cancelled":
            cancelled.set()
        assert list(events)[-1][1]["status"] == outcome
    opened = Workspace(workspace)
    assert opened.order == original.order[:position] + [intended_id] + original.order[position:]
    assert opened.chapters[intended_id].body == "" and opened.chapters[intended_id].metadata["status"] == "draft"
    assert original.chapters[original.order[0]].sha256 == opened.chapters[original.order[0]].sha256
    provider.events = original_events
    retry = service.prepare(intended_id, model=MODEL, instruction="Try again.", draft_mode="quick",
                            writing_action="draft_empty", project_sha256=opened.project.sha256)
    assert retry["destination"]["new"] is False
    result = service.run(retry["approval_id"])
    service.accept(result["run_id"])
    final = Workspace(workspace)
    assert final.order == opened.order and final.chapters[intended_id].body.startswith("A lantern swung.")


def test_empty_and_redraft_actions_check_current_manuscript(workspace, generation):
    _, provider = generation
    workspace = create_workspace(workspace.parent, "A new novel")
    service = DraftGeneration(workspace, provider)
    original = Workspace(workspace)
    first = original.order[0]
    chapter = original.chapters[first]
    options = {"model": MODEL, "instruction": "Open with the lantern.", "draft_mode": "quick"}
    with pytest.raises(WorkspaceError, match="does not match"):
        service.prepare(first, **options, writing_action="redraft")
    empty = service.prepare(first, **options, writing_action="draft_empty")
    assert empty["destination"]["position"] == 0 and empty["destination"]["new"] is False
    service.accept(service.run(empty["approval_id"])["run_id"])
    assert Workspace(workspace).order == original.order
    with pytest.raises(WorkspaceError, match="does not match"):
        service.prepare(first, **options, writing_action="draft_empty")
    provider.events = [TextDelta("The lantern went out."), provider.events[-1]]
    redraft = service.prepare(first, **options, writing_action="redraft")
    run = service.run(redraft["approval_id"])
    assert "swung" in Workspace(workspace).chapters[first].body
    service.accept(run["run_id"])
    assert Workspace(workspace).chapters[first].body == "The lantern went out."
    update_metadata(workspace, chapter.path, status="locked")
    before = (workspace / chapter.path).read_bytes()
    for operation in ("draft", "continue", "revise"):
        with pytest.raises(WorkspaceError, match="locked"):
            service.prepare(first, **options, operation=operation)
    assert (workspace / chapter.path).read_bytes() == before
    update_metadata(workspace, chapter.path, status="published")
    before = (workspace / chapter.path).read_bytes()
    with pytest.raises(WorkspaceError, match="status must be 'draft' or 'locked'"):
        service.prepare(first, **options, writing_action="redraft")
    assert (workspace / chapter.path).read_bytes() == before


@pytest.mark.parametrize("change", ["project", "reference"])
def test_new_chapter_approval_rechecks_project_and_references(workspace, generation, change):
    service, provider = generation
    original = Workspace(workspace)
    reference = original.chapters[original.order[0]].path
    preview = service.prepare(model=MODEL, instruction="Meet at the harbor.", new_chapter_position=1,
                              project_sha256=original.project.sha256, context_paths=[reference])
    if change == "project":
        update_metadata(workspace, "project.md", title="A new project title")
    else:
        source = workspace / reference
        source.write_bytes(source.read_bytes() + b"\nA new line in the source.")
    with pytest.raises(GenerationError, match="sources changed"):
        service.run(preview["approval_id"])
    assert Workspace(workspace).order == original.order
    assert not (workspace / "chapters" / preview["destination"]["chapter_id"]).exists() and not provider.requests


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
    provider.events = [TextDelta("No findings."), CompletionResult("completed", MODEL, MODEL, "stop", None, None, None)]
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
        TextDelta("No findings."), CompletionResult("completed", MODEL, MODEL, "stop", None, None, None),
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


def test_editorial_ignores_schema_capability_and_recovers_interrupted_run(workspace, generation):
    from app.editorial import ReviewOptions
    from app.workspace import Workspace

    service, provider = generation
    target = workspace / "chapters" / CHAPTER / "manuscript.md"
    target.write_bytes(target.read_bytes() + b"\nMira waited.\n")
    ws = Workspace(workspace)
    settings = dict(kind="continuity", model=MODEL, structured=True, low_reasoning=True)
    options = ReviewOptions(chapter_id=CHAPTER, manuscript_sha256=ws.chapters[CHAPTER].sha256,
                            project_sha256=ws.project.sha256, passes=[settings])
    unknown = service.editorial.prepare(options)
    assert "response_format" not in unknown["passes"][0]["request_preview"]
    provider.catalog = [ModelInfo(MODEL, context_capacity=32000, metadata={"model_spec": {
        "capabilities": {"supportsResponseSchema": True}, "constraints": {"reasoningEffort": ["low"]},
    }})]
    payload = unknown["passes"][0]["request_preview"]
    assert {"response_format", "reasoning_effort"}.isdisjoint(payload)
    assert provider.requests == []
    stream = service.editorial.stream(unknown["approval_id"])
    run_id = next(stream)[1]["run_id"]
    saved = service.editorial.read(run_id)
    stream.close()
    # Simulate the files observed after a process stopped before its generator could close.
    result = workspace / "runs" / run_id / "result.json"
    saved["passes"][0]["status"] = "running"
    result.write_text(json.dumps(saved), encoding="utf-8")
    result.with_name("continuity-feedback.md").write_bytes(b"A partly streamed review.")
    assert service.recover_interrupted() == 1
    recovered = service.editorial.read(run_id)
    assert recovered["status"] == "incomplete" and recovered["passes"][0]["status"] == "incomplete"
    assert service.editorial.public(recovered)["passes"][0]["original_feedback"] == "A partly streamed review."
    assert provider.requests == []

    rejected = service.editorial.prepare(options)
    provider.events = [ProviderError("The provider rejected the request.", http_status=400)]
    failed = list(service.editorial.stream(rejected["approval_id"]))[-1][1]
    assert failed["passes"][0]["error"]["http_status"] == 400
    assert [item.payload() for item in provider.requests] == [rejected["passes"][0]["request_preview"]]

    completed = service.editorial.prepare(options)
    provider.events = [TextDelta("No findings."),
                       CompletionResult("completed", MODEL, MODEL, "stop", None, None, None)]
    success = list(service.editorial.stream(completed["approval_id"]))[-1][1]
    assert success["passes"][0]["status"] == "completed"
    assert success["passes"][0]["findings"] == []
    assert len(provider.requests) == 2 and provider.requests[-1].payload() == completed["passes"][0]["request_preview"]


TUNING_FIELDS = {"temperature", "top_p", "seed", "reasoning_effort", "frequency_penalty", "presence_penalty"}


@pytest.mark.parametrize("operation,mode", [("draft", "quick"), ("continue", "quick"), ("revise", "quick"),
                                           ("draft", "structured")])
def test_creative_requests_keep_defaults_and_selection(workspace, generation, operation, mode):
    service, provider = generation
    body = "The tide rose.\r\n\r\nMira held the lantern.\r\n"
    path = workspace / "chapters" / CHAPTER / "manuscript.md"
    raw = path.read_bytes()
    front = raw.split(b"\r\n---\r\n")[0] + b"\r\n---\r\n" if b"\r\n---\r\n" in raw else raw.split(b"\n---\n")[0] + b"\n---\n"
    path.write_bytes(front + body.encode())
    selection = (16, 38) if operation == "revise" else None
    preview = service.prepare(CHAPTER, model=MODEL, instruction="Mira waits.", context_paths=[],
                              draft_mode=mode, operation=operation, selection=selection)
    result = service.run(preview["approval_id"])
    captured, = provider.requests
    payload = captured.payload()
    assert result["status"] == "completed" and payload == preview["request_preview"]
    assert provider.catalog_reads == 1
    assert TUNING_FIELDS.isdisjoint(payload) and "response_format" not in payload
    assert payload["venice_parameters"]["include_venice_system_prompt"] is False
    message = payload["messages"][1]["content"]
    assert message.count("Mira held the lantern.") == (1 if operation != "draft" else 0)
    if operation == "continue":
        manuscript = json.loads(message.split("Existing manuscript:\n")[1].split("\n\n", 1)[0])
        assert manuscript[0]["text"] == body
    if selection:
        passage = json.loads(message.split("Manuscript and selection:\n")[1].split("\n\n", 1)[0])
        assert passage == {"before": "The tide rose.\r\n\r\n", "selected": "Mira held the lantern.", "after": "\r\n"}


@pytest.mark.parametrize("text,stop,usage,warning,eligible", [
    ('\u201cHere is your answer,\u201d Mira said.\r\n\r\n~~~\r\nChart\r\n~~~\r\n', "stop", None, None, True),
    ('~~~\nMap\n~~~\n\nMira nodded.\n\n~~~\nChart\n~~~', "stop", None, None, True),
    ("Here is your draft:\r\n\r\nMira waited.\r\n", "stop", None, "Possible assistant", True),
    ("~~~markdown\nMira waited.\n~~~", "stop", None, "Possible assistant", True),
    ("She was about to", "length", None, "may be truncated", False),
    (" \r\n", "length", TokenUsage(completion_tokens=8, reasoning_tokens=8), "reasoning used", False),
    ("<!-- a hidden note -->", "length", None, "No visible prose", False),
    ("", "stop", TokenUsage(completion_tokens=8, reasoning_tokens=8), "No visible prose", False),
])
def test_candidate_warnings_preserve_raw_text_and_acceptance(workspace, generation, text, stop, usage, warning, eligible):
    service, provider = generation
    provider.events = [TextDelta(text[:3]), TextDelta(text[3:]), CompletionResult(
        "completed" if stop == "stop" else "incomplete", MODEL, MODEL, stop, usage, None, None,
    )]
    preview = service.prepare(CHAPTER, model=MODEL, target_words=50, draft_mode="quick", instruction="Write the scene.")
    result = service.run(preview["approval_id"])
    assert len(provider.requests) == 1
    run_id = result["run_id"]
    warnings = result["candidate_warnings"]
    if warning:
        assert any(warning in message for message in warnings)
    else:
        assert len(warnings) == 1
    if eligible:
        assert any("target of 50. Length is approximate." in message for message in warnings)
    if stop != "length" or usage is None:
        assert not any("reasoning" in message for message in warnings)
    directory = workspace / "runs" / run_id
    assert (directory / "candidate.md").read_bytes() == text.encode()
    old_result = json.loads((directory / "result.json").read_bytes())
    del old_result["candidate_warnings"]  # Older runs derive the same warnings from the saved response.
    (directory / "result.json").write_text(json.dumps(old_result), encoding="utf-8")
    reloaded = DraftGeneration(workspace, provider)
    assert reloaded.read_candidate(run_id) == {"result": result, "candidate": text}
    if eligible:
        reloaded.accept(run_id)
        assert (workspace / "chapters" / CHAPTER / "manuscript.md").read_bytes().endswith(text.encode())
    else:
        assert result["status"] == "incomplete"
        with pytest.raises(GenerationError, match="Only a completed run"):
            reloaded.accept(run_id)


@pytest.mark.parametrize("capability", [True, False, None])
def test_chapter_analysis_format_is_previewed_and_validated(workspace, generation, capability):
    from app.chapter_records import body_digest
    from app.workspace import Workspace

    service, provider = generation
    chapter_path = workspace / "chapters" / CHAPTER / "manuscript.md"
    chapter_path.write_bytes(chapter_path.read_bytes() + b"Mira waited at dawn.")
    body_hash = body_digest(Workspace(workspace).chapters[CHAPTER].body)
    provider.catalog = [ModelInfo(MODEL, context_capacity=32000, metadata={"model_spec": {"capabilities": {
        "supportsResponseSchema": capability}}})]
    service.refresh_models()
    good = json.dumps({"events": ["Mira waited."], "ending_state": "Mira is waiting.",
                       "unresolved": ["Where is the boat?"], "lore_suggestions": [], "continuity_proposals": []})
    stop = CompletionResult("completed", MODEL, MODEL, "stop", None, None, None)
    for raw, result_event, wanted_status in [
        (good, stop, "completed"),
        ("{invalid", stop, "failed"),
        ("", stop, "failed"),
        (good, CompletionResult("incomplete", MODEL, MODEL, "length", None, None, None), "incomplete"),
        ("", ProviderError("The provider rejected the request.", http_status=400), "failed"),
    ]:
        summary = workspace / "chapters" / CHAPTER / "summary.md"
        before = summary.read_bytes() if summary.exists() else None
        calls = len(provider.requests)
        provider.events = [TextDelta(raw), result_event] if raw else [result_event]
        preview = service.prepare_chapter_record(CHAPTER, MODEL, body_hash, regenerate=True, propose_continuity=True)
        payload = preview["request_preview"]
        assert len(provider.requests) == calls
        assert TUNING_FIELDS.isdisjoint(payload)
        assert payload["venice_parameters"]["include_venice_system_prompt"] is False
        if capability is True:
            schema = payload["response_format"]["json_schema"]["schema"]
            assert "continuity_proposals" in schema["required"]
            assert schema["$defs"]["Proposal"]["required"] == ["kind", "subjects", "description", "evidence"]
            lore = schema["$defs"]["AnalysisLoreSuggestion"]
            fields = lore["properties"]
            assert {"kind", "entry_id", "fact"} <= set(lore["required"])
            assert fields["fact"] == {"type": "string"} and "value" not in fields
            assert fields["entry_id"] == {"anyOf": [{"type": "string"}, {"type": "null"}]}
            assert fields["section"] == {"anyOf": [
                {"type": "string", "enum": ["appearance", "personality"]}, {"type": "null"},
            ]}
            assert set(fields["kind"]["enum"]) == {"new", "addition", "known", "ambiguous", "conflict"}
        else:
            assert "response_format" not in payload
        result = service.run(preview["approval_id"])
        assert result["status"] == wanted_status
        assert len(provider.requests) == calls + 1 and provider.requests[-1].payload() == payload
        if before is not None:
            assert summary.read_bytes() == before
