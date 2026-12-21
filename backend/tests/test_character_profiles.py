from hashlib import sha256
import json

import pytest

from app.character_analysis import TextAnalysis
from app.character_profiles import EditProfile, ProfileChoice, mapping_suggestions, profile_details, save_profile
from app.context import build_context
from app.editorial import PassSettings, ReviewOptions
from app.generation import DraftGeneration, GenerationError
from app.metadata import WorkspaceError
from app.providers import CompletionResult, ProviderError, TextDelta, TokenUsage
from app.workspace import Workspace
from conftest import update_metadata
from test_generation import MODEL, MockVenice

MIRA = "bible/characters/mira.md"


def profile_options(workspace):
    doc = Workspace(workspace).read(MIRA)
    return {"path": MIRA, "sha256": doc.sha256, "approve_reference": True,
            "writing_reference": "Keeps a brass tideglass handy.",
            "profile": {"fields": [
                {"id": "hair", "label": "Hairstyle", "group": "Face and hair", "value": "Black braid.", "visibility": "eligible"},
                {"id": "voice", "label": "Speech", "group": "Personality and voice", "value": "Speaks formally in court.",
                 "section": "personality", "visibility": "eligible"},
                {"id": "measure", "label": "Measurements", "group": "Body and measurements", "value": "Shoulder width: 17½ in."},
                {"id": "mark", "label": "Intimate markings", "group": "Adult anatomy", "value": "Small freckle; author wording."},
                {"id": "guild", "label": "Guild insignia", "group": "Worldbuilding", "value": "A brass swallow\nwith two stars.",
                 "future_property": {"units": "author defined"}},
                {"id": "private", "label": "Private note", "group": "Other", "value": "Family secret", "visibility": "private"},
            ], "outfits": [{"id": "fitting", "name": "Fitting", "description": "Half-finished velvet cloak."}],
                "changes": [{"field_id": "hair", "after_chapter": "lantern", "value": "Cropped undercut."}],
                "future_section": {"unicode": "🜃"}}}


def generate_preview(workspace, chapter="crossing", **choice):
    return build_context(workspace, chapter, instruction="Try the new cloak.", draft_mode="quick",
                         context_paths=[MIRA], **choice)


def test_profile_round_trip_compact_context_and_flashback(workspace):
    options = profile_options(workspace)
    original = Workspace(workspace).read(MIRA).body
    result = save_profile(Workspace(workspace), EditProfile.model_validate(options))
    reopened = profile_details(Workspace(workspace), MIRA)
    assert reopened == result
    assert result["original"] == original and result["reference_approved"]
    assert result["profile"]["future_section"] == {"unicode": "🜃"}
    assert result["profile"]["fields"][4]["value"] == "A brass swallow\nwith two stars."
    assert result["profile"]["fields"][4]["future_property"] == {"units": "author defined"}
    assert result["profile"]["fields"][3]["value"] == "Small freckle; author wording."
    court_preview = generate_preview(workspace)
    court = str(court_preview["request_preview"])
    fitting = str(generate_preview(workspace, profiles=[ProfileChoice(path=MIRA, fields=["measure"], outfit="fitting")])
                  ["request_preview"])
    assert "Speaks formally in court." in court and "Cropped undercut." in court
    assert "17½ in." in fitting and "velvet cloak" in fitting
    assert all(secret not in court for secret in ("17½ in.", "velvet cloak", "Small freckle", "Family secret", "future_property"))
    assert all(secret not in fitting for secret in ("Small freckle", "Family secret"))
    update_metadata(workspace, "chapters/crossing/manuscript.md", timeline_after="arrival")
    flashback = str(generate_preview(workspace)["request_preview"])
    assert "Black braid." in flashback and "Cropped undercut." not in flashback
    with pytest.raises(WorkspaceError, match="private"):
        generate_preview(workspace, profiles=[ProfileChoice(path=MIRA, fields=["private"])])
    with pytest.raises(WorkspaceError, match="selected characters"):
        build_context(workspace, "crossing", draft_mode="quick", instruction="Wait.", context_paths=[],
                      profiles=[ProfileChoice(path=MIRA, fields=["measure"])])
    empty = build_context(workspace, "crossing", draft_mode="quick", instruction="Wait.", context_paths=[])
    assert "Appearance" not in str(empty["request_preview"]) and "Speaks formally" not in str(empty["request_preview"])


def test_profile_edit_invalidates_draft_and_editorial_preview(workspace):
    options = profile_options(workspace)
    result = save_profile(Workspace(workspace), EditProfile.model_validate(options))
    provider = MockVenice()
    service = DraftGeneration(workspace, provider)
    draft = service.prepare("crossing", model=MODEL, draft_mode="quick", instruction="Ask at court.", context_paths=[MIRA])
    book = Workspace(workspace)
    editorial = service.editorial.prepare(ReviewOptions(chapter_id="crossing",
        manuscript_sha256=book.chapters["crossing"].sha256, project_sha256=book.project.sha256,
        passes=[PassSettings(kind="appearance", model=MODEL, context_paths=[MIRA], profiles=[
            ProfileChoice(path=MIRA, fields=["measure"])])]))
    text = str(editorial["passes"][0]["request_preview"])
    assert "17½ in." in text and "Family secret" not in text
    options["sha256"] = result["sha256"]
    options["profile"]["fields"][1]["visibility"] = "private"
    options["approve_reference"] = False
    assert not save_profile(Workspace(workspace), EditProfile.model_validate(options))["reference_approved"]
    with pytest.raises(GenerationError, match="sources changed"):
        list(service.stream(draft["approval_id"]))
    with pytest.raises(GenerationError):
        list(service.editorial.stream(editorial["approval_id"]))
    with pytest.raises(WorkspaceError, match="review the changed"):
        generate_preview(workspace)
    options["sha256"] = Workspace(workspace).read(MIRA).sha256
    options["writing_reference"] = "Speaks formally in court."
    options["approve_reference"] = True
    with pytest.raises(WorkspaceError, match="private"):
        save_profile(Workspace(workspace), EditProfile.model_validate(options))


def test_editorial_preview_and_retry_keep_effective_profile_choices(workspace):
    save_profile(Workspace(workspace), EditProfile.model_validate(profile_options(workspace)))
    provider = MockVenice()
    service = DraftGeneration(workspace, provider).editorial
    book = Workspace(workspace)
    choice = ProfileChoice(path=MIRA, fields=["measure"], outfit="fitting")
    shared = {"model": MODEL, "context_paths": [MIRA], "profiles": [choice]}
    selected = [
        PassSettings(kind="dialogue", **shared),
        PassSettings(kind="continuity", model=MODEL, context_paths=["bible/locations/harbor.md"]),
        PassSettings(kind="sequencing", model=MODEL),
        PassSettings(kind="appearance", **shared),
    ]
    options = ReviewOptions(chapter_id="crossing", manuscript_sha256=book.chapters["crossing"].sha256,
                            project_sha256=book.project.sha256, passes=selected)
    preview = service.prepare(options)
    payloads = [row["request_preview"] for row in preview["passes"]]
    evidence = [json.loads(payload["messages"][1]["content"])["evidence"] for payload in payloads]
    assert [row["sources"] for row in preview["passes"]] == [[MIRA], ["bible/locations/harbor.md"], [], [MIRA]]
    assert evidence[0] == evidence[3]
    assert "17½ in." in evidence[0][0]["text"] and "velvet cloak" in evidence[0][0]["text"]
    assert provider.requests == []

    fail_dialogue = True

    def stream(prepared):
        provider.requests.append(prepared)
        if fail_dialogue and prepared.payload()["messages"][0]["content"].startswith("Check dialogue"):
            raise ProviderError("Mock request failed.")
        yield TextDelta("No findings.")
        yield CompletionResult("completed", MODEL, MODEL, "stop", None, None, None)

    provider.stream_completion = stream
    batch = list(service.stream(preview["approval_id"]))[-1][1]
    assert [request.payload() for request in provider.requests] == payloads
    assert batch["retryable_passes"] == ["dialogue"]
    assert service.read(batch["run_id"])["passes"][0]["settings"]["profiles"] == [choice.model_dump()]
    retry = service.prepare(options.model_copy(update={
        "retry_batch_id": batch["run_id"],
        "passes": [PassSettings(kind="dialogue", model=MODEL, context_paths=["bible/locations/harbor.md"])],
    }))
    assert retry["passes"][0]["request_preview"] == payloads[0]
    fail_dialogue = False
    retried = list(service.stream(retry["approval_id"]))[-1][1]
    assert retried["status"] == "completed"
    assert provider.requests[-1].payload() == payloads[0]
    assert service.read(batch["run_id"])["passes"][0]["status"] == "failed"


def test_local_mapping_and_approved_selected_text_analysis(workspace, monkeypatch):
    path = workspace / MIRA
    body = "## Appearance\r\nTall, narrow shoulders.\r\n## Unmapped\r\nKeeps secrets.\r\n"
    update_metadata(workspace, MIRA)
    data = path.read_bytes()
    doc = Workspace(workspace).read(MIRA)
    path.write_bytes(data[:-len(doc.body.encode("utf-8"))] + body.encode("utf-8"))
    assert mapping_suggestions(body)[0]["value"] == "Tall, narrow shoulders."
    assert "Keeps secrets." in profile_details(Workspace(workspace), MIRA)["original"]
    provider = MockVenice()
    calls = []
    def stream(request):
        calls.append(request.payload())
        yield TextDelta(json.dumps({"proposals": [{"field": "Frame", "value": "Tall and narrow-shouldered",
            "evidence": "Tall, narrow shoulders.", "scope": "stable"}]}))
        yield CompletionResult("completed", MODEL, MODEL, "stop", TokenUsage(100, 20), None, None)
    monkeypatch.setattr(provider, "stream_completion", stream)
    service = DraftGeneration(workspace, provider)
    service.refresh_models()
    view = service.character_analysis.prepare_text(TextAnalysis(path=MIRA, model=MODEL, start=14, end=37))
    assert calls == [] and "Keeps secrets" not in str(view["request_preview"])
    events = list(service.character_analysis.stream(view["approval_id"]))
    assert len(calls) == 1 and events[-1][1]["proposals"][0]["scope"] == "stable"
    assert not service.list_candidates("crossing")
    assert sha256(path.read_bytes()).hexdigest() == Workspace(workspace).read(MIRA).sha256


def test_author_defined_attributes_reopen_and_keep_order_and_stable_references(workspace):
    options = profile_options(workspace)
    profile = options["profile"]
    markings = {
        "id": "tail-pattern", "group": "尾の特徴", "label": "尾紋 · Łuski", "visibility": "eligible",
        "value": "**Two silver rings**\n\n- Visible in moonlight\n- Faint indoors",
    }
    trait = {
        "id": "boundary", "group": "Przyjaźń", "label": "Granice osobiste", "visibility": "eligible",
        "value": "Asks before sharing a secret.\n\n*Stops when asked.*", "section": "personality",
    }
    profile["fields"].extend([markings, trait])
    profile["changes"].append({"field_id": markings["id"], "after_chapter": "lantern",
                               "value": "**One silver ring**\n\n- Upper ring faded"})
    first = save_profile(Workspace(workspace), EditProfile.model_validate(options))
    reopened = profile_details(Workspace(workspace), MIRA)
    assert reopened == first
    options["sha256"] = reopened["sha256"]
    profile = reopened["profile"]
    fields = profile["fields"]
    old_guild_field = fields[4].copy()
    fields[-2]["label"] = "月光の尾紋"
    fields.insert(0, fields.pop(-2))
    options["profile"] = profile

    for blank in ("label", "value"):
        original = fields[0][blank]
        fields[0][blank] = "  "
        with pytest.raises(WorkspaceError, match="group, label and value"):
            save_profile(Workspace(workspace), EditProfile.model_validate(options))
        fields[0][blank] = original

    save_profile(Workspace(workspace), EditProfile.model_validate(options))
    actual = profile_details(Workspace(workspace), MIRA)["profile"]
    assert actual["fields"][0] == markings | {"label": "月光の尾紋", "section": "appearance"}
    assert actual["fields"][-1] == trait
    assert next(field for field in actual["fields"] if field["id"] == "guild") == old_guild_field
    assert actual["changes"][-1]["field_id"] == markings["id"]

    for chapter, expected in (("lantern", markings["value"]), ("crossing", profile["changes"][-1]["value"])):
        doc = Workspace(workspace)
        draft = generate_preview(workspace, chapter)["request_preview"]
        provider = MockVenice()
        review = DraftGeneration(workspace, provider).editorial.prepare(ReviewOptions(
            chapter_id=chapter, manuscript_sha256=doc.chapters[chapter].sha256, project_sha256=doc.project.sha256,
            passes=[PassSettings(kind=kind, model=MODEL, context_paths=[MIRA]) for kind in ("appearance", "dialogue")],
        ))
        assert provider.requests == []
        for item in review["passes"]:
            text = json.loads(item["request_preview"]["messages"][1]["content"])["evidence"][0]["text"]
            assert f"月光の尾紋: {expected}" in text and trait["value"] in text
            assert text.index("月光の尾紋") < text.index("Hairstyle")
            assert "Family secret" not in text and "A brass swallow" not in text
        payload = draft["messages"][-1]["content"]
        assert json.dumps(expected, ensure_ascii=False)[1:-1] in payload
        assert json.dumps(trait["value"], ensure_ascii=False)[1:-1] in payload
        assert "Family secret" not in payload and "A brass swallow" not in payload
