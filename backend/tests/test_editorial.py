import json
from threading import Event

import pytest

from app.editorial import MAX_FEEDBACK_CHARS, ReviewOptions
from app.generation import DraftGeneration, GenerationError
from app.metadata import WorkspaceError
from app.providers import CompletionResult, ProviderError, TextDelta
from app.workspace import Workspace
from test_generation import CHAPTER, MODEL, MockVenice


PASSAGE = "Mira lowered the lantern.\r\nThe glass chimed."
EVIDENCE = "Ivo heard the glass chime."
BODY = f"{PASSAGE}\r\n{EVIDENCE}\r\nThe tide turned. The tide turned.\r\n"
FEEDBACK = """## Finding 1
Priority: HIGH
### Passage
> Mira lowered the lantern.
> The glass chimed.
### Editorial comment
Clarify who is within earshot.
### Evidence
> Ivo heard the glass chime.
### Suggested fix
Put Ivo beside Mira.
"""


@pytest.fixture
def review(workspace):
    provider = MockVenice()
    service = DraftGeneration(workspace, provider).editorial
    target = workspace / "chapters" / CHAPTER / "manuscript.md"
    target.write_bytes(target.read_bytes() + b"\r\n" + BODY.encode("utf-8"))
    chapter = Workspace(workspace).chapters[CHAPTER]

    def preview(kind="continuity", **options):
        return service.prepare(ReviewOptions(
            chapter_id=CHAPTER, manuscript_sha256=chapter.sha256,
            project_sha256=Workspace(workspace).project.sha256,
            passes=[{"kind": kind, "model": MODEL}], **options,
        ))

    return service, provider, preview


def complete(text, finish="stop"):
    return [TextDelta(text), CompletionResult("completed", MODEL, MODEL, finish, None, None, None)]


def run(review, events, kind="continuity"):
    service, provider, preview = review
    provider.events = events
    return list(service.stream(preview(kind)["approval_id"]))[-1][1]


@pytest.mark.parametrize("kind", ["dialogue", "continuity", "sequencing", "prose", "appearance"])
def test_markdown_review_prompt_and_exact_multiline_passage(review, kind):
    _, provider, _ = review
    feedback = FEEDBACK.replace("HIGH", "CHANGE") if kind == "prose" else FEEDBACK
    batch = run(review, complete(feedback, finish=None), kind)
    payload = provider.requests[0].payload()
    assert {"response_format", "max_completion_tokens", "max_tokens"}.isdisjoint(payload)
    assert "in Markdown" in payload["messages"][0]["content"]
    assert len(provider.requests) == 1
    row = batch["passes"][0]
    assert row["status"] == "completed"
    assert row["original_feedback"] == feedback
    finding, = row["findings"]
    assert finding["quote"] == PASSAGE and finding["location"] == "exact"
    assert finding["evidence"] == EVIDENCE and finding["evidence_verified"]
    assert finding["suggestion"] == "Put Ivo beside Mira."


def test_markdown_wrappers_numbered_headings_and_bold_labels(review):
    feedback = """~~~Markdown
# Review Findings
#### 1. Visibility
- **Priority:** **medium**

**Exact manuscript passage**
```text
Mira lowered the lantern.
The glass chimed.
```
##### Editorial Comment:
Clarify the light source.
**Supporting evidence**: “Ivo heard the glass chime.”
**Suggested fix: Mention the flame.**
~~~"""
    row = run(review, complete(feedback))["passes"][0]
    assert row["status"] == "completed"
    finding, = row["findings"]
    assert finding["priority"] == "MEDIUM"
    assert finding["quote"] == PASSAGE and finding["location"] == "exact"
    assert finding["evidence"] == EVIDENCE and finding["evidence_verified"]
    assert finding["suggestion"] == "Mention the flame."
    assert row["original_feedback"] == feedback


def test_invalid_finding_does_not_drop_other_findings_or_allow_unsafe_revision(review):
    service, provider, _ = review
    feedback = FEEDBACK + """## Finding 2
Priority: CRITICAL
### Passage
```text
## Finding 3
Priority: LOW
Passage: The tide turned.
Comment: The repetition draws attention.
Suggested fix: Use the phrase once.
## Finding 4
Priority: MEDIUM
Passage: Ivo walked into the sea.
Comment: The movement is abrupt.
Suggested fix: Add a cue.
## Finding 5
Priority: LOW
Comment: This comment has no passage.
Suggested fix: Add a cue.
"""
    batch = run(review, complete(feedback))
    row = batch["passes"][0]
    assert row["status"] == "completed_with_unparsed_feedback"
    assert row["original_feedback"] == feedback
    assert [item["location"] for item in row["findings"]] == ["exact", "ambiguous", "unverified"]
    for item in row["findings"][1:]:
        assert item["span"] is None
        with pytest.raises(WorkspaceError, match="current, exact and unique"):
            service.decide(batch["run_id"], item["id"], "selected")
    first = row["findings"][0]
    saved = service.decide(batch["run_id"], first["id"], "selected")
    assert saved["passes"][0]["findings"][0]["decision"] == "selected"
    assert len(provider.requests) == 1


@pytest.mark.parametrize(("feedback", "status"), [
    ("**No findings were found.**", "completed"),
    ("## No findings\n\nThe pacing might be uneven at the end.", "completed_with_unparsed_feedback"),
    ("I would tighten the lantern exchange.", "completed_with_unparsed_feedback"),
    ("", "completed_with_unparsed_feedback"),
])
def test_explicit_no_findings_is_distinct_from_unparsed_feedback(review, feedback, status):
    batch = run(review, complete(feedback))
    row = batch["passes"][0]
    assert row["status"] == status and row["findings"] == []
    assert row["original_feedback"] == feedback
    assert batch["retryable_passes"] == ([] if status == "completed" else ["continuity"])


@pytest.mark.parametrize("ending", ["length", "transport", "missing_terminal", "cancel"])
def test_partial_feedback_and_completed_findings_survive(review, ending):
    service, provider, preview = review
    cancel = Event()
    raw = FEEDBACK + "## Finding 2\nPriority: MEDIUM\nThey paused 🌊"

    def send(prepared):
        provider.requests.append(prepared)
        yield TextDelta(FEEDBACK)
        if ending == "cancel":
            cancel.set()
        yield TextDelta(raw[len(FEEDBACK):])
        if ending == "transport":
            raise ProviderError("Streaming connection failed.")
        if ending == "length":
            yield CompletionResult("incomplete", MODEL, MODEL, "length", None, "request-1", None)

    provider.stream_completion = send
    batch = list(service.stream(preview()["approval_id"], cancel))[-1][1]
    assert len(provider.requests) == 1
    row = batch["passes"][0]
    assert row["status"] == ("cancelled" if ending == "cancel" else "incomplete")
    assert len(row["findings"]) == 1
    assert row["original_feedback"] == raw
    assert service.public(service.read(batch["run_id"]))["passes"][0] == row


def test_feedback_cap_keeps_exact_prefix_and_reports_truncation(review):
    service, provider, preview = review
    raw = FEEDBACK + "\r\n## Additional feedback\r\n" + "波" * MAX_FEEDBACK_CHARS
    provider.events = [TextDelta(raw[:100]), *complete(raw[100:])]
    approval = preview()["approval_id"]
    batch = list(service.stream(approval))[-1][1]
    row = batch["passes"][0]
    assert row["status"] == "completed_with_unparsed_feedback"
    assert row["feedback_truncated"] is True
    assert row["original_feedback"] == raw[:MAX_FEEDBACK_CHARS]
    assert len(row["findings"]) == 1
    with pytest.raises(GenerationError, match="preview"):
        next(service.stream(approval))
    assert len(provider.requests) == 1


def test_previous_json_review_record_keeps_findings_and_decisions(workspace, review):
    service, provider, _ = review
    snapshot = service._snapshot(Workspace(workspace), CHAPTER, None)
    run_id = "a" * 32
    directory = workspace / "runs" / run_id
    directory.mkdir(parents=True)
    quote = "Mira lowered the lantern."
    start = snapshot.body.index(quote)
    (directory / "result.json").write_text(json.dumps({
        "schema_version": 1, "operation": "editorial_review", "run_id": run_id,
        "chapter_id": CHAPTER, "source": snapshot.binding(), "started_at": "2026-01-01",
        "status": "completed", "retry_of": None,
        "passes": [{
            "kind": "continuity", "status": "completed", "requested_model": MODEL,
            "settings": {"kind": "continuity", "model": MODEL, "structured": True},
            "findings": [{"id": "old-finding", "pass": "continuity", "decision": "manual",
                          "quote": quote, "priority": "HIGH", "reason": "Clarify the light source.",
                          "suggestion": "", "evidence": EVIDENCE, "evidence_verified": True,
                          "location": "exact", "span": [start, start + len(quote)]}],
        }],
    }), encoding="utf-8")
    saved = service.public(service.list(CHAPTER)[0])
    assert saved["revision_ready"] and not saved["stale"]
    row = saved["passes"][0]
    assert "original_feedback" not in row and row["settings"]["structured"]
    assert row["findings"][0]["decision"] == "manual"
    after = service.decide(run_id, "old-finding", "selected")
    assert after["passes"][0]["findings"][0]["decision"] == "selected"
    assert not provider.requests
