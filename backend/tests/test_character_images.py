import base64
from hashlib import sha256
from io import BytesIO
from threading import Event
import json

import pytest

PIL = pytest.importorskip("PIL.Image")
from PIL.PngImagePlugin import PngInfo

from app.character_analysis import ApplyObservations, VisualAnalysis
from app.character_images import attach_image, image_bytes, list_images, remove_image
from app.character_profiles import EditProfile, profile_values_at, read_profile, save_profile
from app.generation import DraftGeneration, GenerationError
from app.metadata import WorkspaceError
from app.providers import CompletionResult, ModelInfo, ProviderError, TextDelta, TokenUsage
from app.settings import CompletionLimits
from app.workspace import Workspace
from conftest import update_metadata
from test_character_profiles import MIRA, profile_options
from test_generation import MODEL, MockVenice


def illustration(color, fmt="PNG", size=(48, 40)):
    image = PIL.new("RGB", size, "white")
    image.paste(color, (size[0] // 4, size[1] // 4, size[0] * 3 // 4, size[1] * 3 // 4))
    stream = BytesIO()
    if fmt == "PNG":
        metadata = PngInfo()
        metadata.add_text("Comment", "Fictional metadata marker")
        image.save(stream, format=fmt, pnginfo=metadata)
    else:
        image.save(stream, format=fmt)
    return stream.getvalue()


def upload(color="blue", fmt="PNG", size=(48, 40)):
    return {"name": "illustration." + fmt.lower(),
            "encoded": base64.b64encode(illustration(color, fmt, size)).decode("ascii")}


def catalog(*, vision=True, multiple=True, maximum=None, schema=True, capacity=16000):
    return ModelInfo(MODEL, context_capacity=capacity, metadata={"model_spec": {"capabilities": {
        "supportsVision": vision, "supportsMultipleImages": multiple, "supportsResponseSchema": schema,
        "maxImages": maximum,
    }}}, pricing_usd_per_million={"input": 1.0, "output": 2.0})


def attach(workspace, color="blue", fmt="PNG"):
    return attach_image(Workspace(workspace), MIRA, label="", **upload(color, fmt))


def completed(markdown, status="completed"):
    return [TextDelta(markdown), CompletionResult(
        status, MODEL, MODEL, "length" if status == "incomplete" else "stop",
        TokenUsage(prompt_tokens=421, completion_tokens=92, image_tokens=200), None, None,
    )]


def observation(field, value, evidence="Visible in the illustration", *, kind="Appearance", images="1", uncertain=False):
    return (f"### {kind}: {field}\n- **Value:** {value}\n- Images: {images}\n- Evidence: {evidence}\n"
            f"- Assessment: {'uncertain' if uncertain else 'certain'}\n")


@pytest.mark.parametrize("limits_enabled", [False, True])
def test_approved_multiple_views_classify_and_apply_without_overwriting(workspace, limits_enabled):
    update_metadata(workspace, "chapters/crossing/manuscript.md", canon_status="canonical")
    options = profile_options(workspace)
    options["profile"]["fields"].extend([
        {"id": "eyes", "label": "Eye Colour", "group": "Face and hair", "value": "Amber"},
        {"id": "tail-scales", "label": "Tail scales", "group": "Identifying details", "value": "Silver"},
    ])
    save_profile(Workspace(workspace), EditProfile.model_validate(options))
    provider = MockVenice()
    provider.catalog = [catalog(maximum=3, capacity=32000)]
    service = DraftGeneration(workspace, provider, CompletionLimits(limits_enabled, 900))
    front = attach(workspace)
    side = attach(workspace, "green", "JPEG")
    back = upload("black", "WEBP")
    assert provider.requests == [] and provider.catalog_reads == 0
    reopened = Workspace(workspace)
    assert list_images(reopened, MIRA) == [front, side]
    row, sent_bytes = image_bytes(reopened, MIRA, front["id"])
    assert row["sha256"] == sha256(sent_bytes).hexdigest()
    assert "Comment" not in PIL.open(BytesIO(sent_bytes)).info
    assert row["relative_path"].startswith(".novela-assets/characters/")
    assert not any(".novela-assets" in path for path in reopened.document_paths())

    service.refresh_models()
    view = service.character_analysis.prepare_visual(VisualAnalysis(
        path=MIRA, model=MODEL, images=[front["id"], side["id"]], uploads=[back],
        instruction="Focus on the eyes and silhouette.", state_chapter_id="lantern", max_completion_tokens=20_000,
    ))
    assert view["state_chapter_id"] == "lantern"
    assert view["estimated_image_tokens"] == 768
    assert view["estimated_input_tokens"] == view["estimated_text_tokens"] + 768
    limit = 900 if limits_enabled else 20_000
    assert view["max_completion_tokens"] == view["request_preview"]["max_completion_tokens"] == limit
    assert any("global completion ceiling" in warning for warning in view["warnings"]) == limits_enabled
    assert view["estimated_cost_usd"] == pytest.approx((view["estimated_input_tokens"] + 2 * limit) / 1_000_000)
    assert view["response_label"] == "Markdown" and "response_format" not in view["request_preview"]
    assert "Focus on the eyes" in str(view) and "Cropped undercut" in str(view) and "Family secret" not in str(view)
    assert view["image_limit"] == 3
    assert provider.requests == []
    provider.events = completed(
        observation("Eyes", "Teal", images="1, 2") +
        observation("TAIL-SCALES", "Silver.", images="1, 3") +
        observation("Facial freckles", "Sparse freckles across the nose") +
        observation("Pupils", "Possibly round", images="2", uncertain=True) +
        observation("Coat", "Blue coat", kind="Clothing", images="3") +
        observation("Boot color", "Brown boots", kind="Appearance", images="2") +
        observation("Face shape", "Oval", images="9") +
        observation("Age", "Exactly 22 years old") +
        observation("Arm length", "56 cm"),
        status="incomplete",
    )
    result = list(service.character_analysis.stream(view["approval_id"]))[-1][1]
    assert result["status"] == "incomplete" and result["estimated_cost_usd"] == pytest.approx(.000605)
    assert result["usage"]["image_tokens"] == 200
    assert result["state_chapter_id"] == "lantern"
    assert result["discarded"] == 3
    eyes, scales, freckles, pupils, coat, boots = result["proposals"]
    assert (eyes["field"], eyes["field_id"], eyes["assessment"]) == ("Eye Colour", "eyes", "conflict")
    assert (scales["field"], scales["field_id"], scales["assessment"]) == ("Tail scales", "tail-scales", "consistent")
    assert scales["group"] == "Identifying details"
    assert freckles["assessment"] == "new" and pupils["assessment"] == "uncertain"
    assert (coat["destination"], boots["destination"]) == ("outfit", "presentation")
    assert provider.catalog_reads == 2 and len(provider.requests) == 1
    payload = provider.requests[0].payload()
    assert payload["max_completion_tokens"] == limit
    assert payload["venice_parameters"]["include_venice_system_prompt"] is False
    parts = payload["messages"][1]["content"]
    for part, image in zip(parts[1:], view["images"], strict=True):
        url = part["image_url"]["url"]
        assert url.startswith("data:" + image["mime"] + ";base64,")
        assert sha256(base64.b64decode(url.split(",", 1)[1])).hexdigest() == image["sent_sha256"]
    directory = workspace / "runs" / result["run_id"]
    for path in directory.iterdir():
        assert b"data:image" not in path.read_bytes() and back["encoded"].encode() not in path.read_bytes()
        assert base64.b64encode(sent_bytes) not in path.read_bytes()
    assert list_images(reopened, MIRA) == [front, side]
    with pytest.raises(GenerationError, match="current character analysis"):
        list(service.character_analysis.stream(view["approval_id"]))

    apply = service.character_analysis.apply_visual
    before = reopened.resolve(MIRA).read_bytes()
    with pytest.raises(WorkspaceError, match="Explicitly approve"):
        apply(result["run_id"], ApplyObservations(decisions=[{"index": 0, "value": "Teal", "chapter_id": "crossing"}]))
    with pytest.raises(WorkspaceError, match="where the clothing"):
        apply(result["run_id"], ApplyObservations(decisions=[{"index": 4, "value": "Blue coat"}]))
    assert reopened.resolve(MIRA).read_bytes() == before
    saved = apply(result["run_id"], ApplyObservations(decisions=[
        {"index": 0, "value": "Deep teal", "chapter_id": "crossing", "approve_conflict": True},
        {"index": 2, "value": "Freckles across the nose"},
        {"index": 4, "value": "Blue coat", "chapter_id": "lantern"},
        {"index": 5, "value": "Brown boots", "chapter_id": "lantern", "phase": "ending"},
    ]))
    assert not saved["reference_approved"]
    profile = read_profile(Workspace(workspace).read(MIRA))
    assert profile_values_at(reopened, profile, 1)["eyes"] == "Amber"
    assert profile_values_at(reopened, profile, 2)["eyes"] == "Deep teal"
    assert profile.changes[0].value == "Cropped undercut."
    assert profile.changes[1].provenance["images"][0]["relative_path"] == front["relative_path"]
    new = profile.fields[-1]
    assert (new.label, new.value, new.visibility) == ("Facial freckles", "Freckles across the nose", "selected")
    assert [change["kind"] for change in saved["history"]["changes"]] == ["outfit", "presentation"]
    assert saved["history"]["changes"][0]["image_evidence"]["images"][0]["mime"] == "image/webp"
    assert not any("coat" in field.label.casefold() or "boots" in field.label.casefold() for field in profile.fields)
    with pytest.raises(GenerationError, match="sources changed"):
        apply(result["run_id"], ApplyObservations(decisions=[{"index": 2, "value": "Freckles"}]))

    provider.events = completed("A gull called.")
    draft = service.prepare("lantern", model=MODEL, draft_mode="quick", context_paths=[], instruction="Open the gate.")
    service.run(draft["approval_id"])
    assert len(provider.requests) == 2
    assert all(isinstance(m["content"], str) for m in provider.requests[1].payload()["messages"])


def test_single_upload_resized_preserves_original_and_populates_empty_profile(workspace):
    source = upload("red", size=(1400, 900))
    original = workspace.parent / "outside.png"
    original.write_bytes(base64.b64decode(source["encoded"]))
    provider = MockVenice()
    provider.catalog = [catalog(multiple=False)]
    service = DraftGeneration(workspace, provider)
    service.refresh_models()
    options = VisualAnalysis(path=MIRA, model=MODEL, uploads=[source])
    original_view = service.character_analysis.prepare_visual(options)
    assert original_view["request_preview"]["max_completion_tokens"] == 4096
    view = service.character_analysis.prepare_visual(VisualAnalysis(
        path=MIRA, model=MODEL, uploads=[source], resize_to=512, max_completion_tokens=4096,
    ))
    assert view["max_completion_tokens"] == 4096
    assert view["estimated_image_tokens"] < original_view["estimated_image_tokens"]
    assert view["estimated_cost_usd"] < original_view["estimated_cost_usd"]
    mime, sent = service.character_analysis.preview_visual_image(view["approval_id"], 0)
    assert mime == "image/png" and PIL.open(BytesIO(sent)).size == (512, 329)
    assert sha256(sent).hexdigest() == view["images"][0]["sent_sha256"]
    assert view["images"][0]["sha256"] != view["images"][0]["sent_sha256"]
    provider.events = completed(observation("Hairstyle", "Short curls") + observation("Coat", "Blue coat", kind="Clothing"))
    result = list(service.character_analysis.stream(view["approval_id"]))[-1][1]
    assert len(result["proposals"]) == 1
    saved = service.character_analysis.apply_visual(result["run_id"], ApplyObservations(
        decisions=[{"index": 0, "value": "Short curls"}],
    ))
    assert saved["profile"]["fields"][0]["label"] == "Hairstyle"
    assert saved["profile"]["fields"][0]["value"] == "Short curls"
    assert saved["profile"]["fields"][0]["provenance"]["images"][0]["sent_sha256"] == sha256(sent).hexdigest()
    assert list_images(Workspace(workspace), MIRA) == []
    assert original.read_bytes() == base64.b64decode(source["encoded"])


def test_disagreeing_views_and_duplicate_saved_keys_need_review(workspace):
    options = profile_options(workspace)
    options["profile"]["fields"].append(
        {"id": "hair-alt", "label": "Hair", "group": "Custom", "value": "Chestnut curls."},
    )
    save_profile(Workspace(workspace), EditProfile.model_validate(options))
    provider = MockVenice()
    provider.catalog = [catalog()]
    provider.events = completed(
        observation("Haircut", "Long braid", images="View 1 and View 2")
        + observation("Eye color", "Brown")
        + observation("Eyes", "Green", images="2")
        + observation("Pupils", "Round", "The eyes are covered", images="2").replace("certain", "obscured")
    )
    service = DraftGeneration(workspace, provider)
    service.refresh_models()
    options = VisualAnalysis(path=MIRA, model=MODEL, uploads=[upload(), upload("green")])
    view = service.character_analysis.prepare_visual(options)
    result = list(service.character_analysis.stream(view["approval_id"]))[-1][1]
    hair, brown, green, obscured = result["proposals"]
    assert hair["ambiguous"] and hair["assessment"] == "uncertain"
    assert all(item["competing_views"] and item["assessment"] == "uncertain" for item in (brown, green))
    assert not obscured["value"] and obscured["assessment"] == "uncertain"
    with pytest.raises(WorkspaceError, match="unambiguous"):
        service.character_analysis.apply_visual(result["run_id"], ApplyObservations(
            decisions=[{"index": 0, "value": "Long braid"}],
        ))
    with pytest.raises(WorkspaceError, match="one observation per appearance field"):
        service.character_analysis.apply_visual(result["run_id"], ApplyObservations(
            decisions=[{"index": 1, "value": "Brown"}, {"index": 2, "value": "Green"}],
        ))


def test_invalid_models_capacity_and_stale_approval(workspace):
    front = attach(workspace)
    side = attach(workspace, "green")
    provider = MockVenice()
    service = DraftGeneration(workspace, provider)
    options = VisualAnalysis(path=MIRA, model=MODEL, images=[front["id"], side["id"]])
    for metadata in (catalog(vision=False), catalog(multiple=False, maximum=10), catalog(maximum=1)):
        provider.catalog = [metadata]
        service.refresh_models()
        with pytest.raises(GenerationError, match="catalog-confirmed"):
            service.character_analysis.prepare_visual(options)
    provider.catalog = [catalog(capacity=1200)]
    service.refresh_models()
    with pytest.raises(GenerationError, match="capacity"):
        service.character_analysis.prepare_visual(options)
    provider.catalog = [catalog()]
    service.refresh_models()
    with pytest.raises(GenerationError, match="capacity"):
        service.character_analysis.prepare_visual(VisualAnalysis(
            path=MIRA, model=MODEL, images=[front["id"], side["id"]], max_completion_tokens=20_000,
        ))
    with pytest.raises(WorkspaceError, match="canonical chapter"):
        service.character_analysis.prepare_visual(options.model_copy(update={"state_chapter_id": "crossing"}))
    view = service.character_analysis.prepare_visual(options)
    provider.catalog = [catalog(multiple=False)]
    with pytest.raises(GenerationError, match="capabilities changed"):
        list(service.character_analysis.stream(view["approval_id"]))
    provider.catalog = [catalog(schema=False)]
    service.refresh_models()
    view = service.character_analysis.prepare_visual(options)
    provider.catalog = [catalog(schema=True)]
    provider.events = completed("No observations found.")
    assert list(service.character_analysis.stream(view["approval_id"]))[-1][1]["status"] == "completed"
    view = service.character_analysis.prepare_visual(options)
    remove_image(Workspace(workspace), MIRA, side["id"])
    with pytest.raises(GenerationError, match="sources changed"):
        list(service.character_analysis.stream(view["approval_id"]))
    assert len(provider.requests) == 1


@pytest.mark.parametrize("case", ["malformed", "unselected", "cancel", "provider_error"])
def test_visual_failures_are_visible_without_implicit_retries(workspace, case):
    provider = MockVenice()
    provider.catalog = [catalog()]
    service = DraftGeneration(workspace, provider)
    service.refresh_models()
    options = VisualAnalysis(path=MIRA, model=MODEL, uploads=[upload()])
    view = service.character_analysis.prepare_visual(options)
    if case == "malformed":
        provider.events = completed("Missing the observation format")
    elif case == "unselected":
        provider.events = completed(observation("Eye color", "Brown", images="3"))
    elif case == "provider_error":
        provider.events = [ProviderError("Provider reported rate limiting.", http_status=429)]
    cancelled = Event()
    events = service.character_analysis.stream(view["approval_id"], cancelled)
    assert next(events)[0] == "start"
    if case == "cancel":
        cancelled.set()
    result = list(events)[-1][1]
    assert result["status"] == ("cancelled" if case == "cancel" else "failed") and not result["proposals"]
    assert len(provider.requests) == (0 if case == "cancel" else 1)
    if case == "provider_error":
        assert result["error"]["http_status"] == 429


def test_invalid_visual_reference_bytes(workspace):
    root = Workspace(workspace)
    for value in (b"not an image", illustration("blue")[:-18], illustration("blue", "GIF")):
        with pytest.raises(WorkspaceError, match="valid, complete"):
            attach_image(root, MIRA, "picture.png", "", base64.b64encode(value).decode("ascii"))
    with pytest.raises(WorkspaceError, match="4096 pixels"):
        attach_image(root, MIRA, label="", **upload(size=(4097, 1)))
    assert list_images(root, MIRA) == []


def legacy_body(workspace, body):
    path = workspace / MIRA
    with path.open("a", encoding="utf-8") as entry:
        entry.write("\n" + body)


def visual_text(view):
    return view["request_preview"]["messages"][1]["content"][0]["text"]


def test_legacy_canon_is_sent_and_matching_fields_only_copy_saved_values(workspace):
    legacy_body(workspace, """
## Appearance
- **Eyes:** Grey.
- Tail scales: Silver
- Height: 160 cm
Her ears taper to points.
Her pupils are ringed in copper.
## Backstory
Unselected backstory marker.
""")
    provider = MockVenice()
    provider.catalog = [catalog()]
    service = DraftGeneration(workspace, provider)
    service.refresh_models()
    options = VisualAnalysis(path=MIRA, model=MODEL, uploads=[upload()], include_state=True)
    view = service.character_analysis.prepare_visual(options)
    outgoing = visual_text(view)
    assert all(value in outgoing for value in ("Grey.", "Silver", "160 cm", "Her ears taper to points."))
    assert "Unselected backstory marker." not in outgoing and "presentation: no" in outgoing
    assert '"source":"legacy"' in outgoing
    assert provider.requests == []

    provider.events = completed(
        observation("Eye color", "grey")
        + observation("Tail scales", "Gold")
        + observation("Ears", "Tapered", "Tapered outlines visible.")
          .replace("Assessment: certain", "Assessment: match") + "- Canon evidence: Her ears taper to points.\n"
        + observation("Pupils", "Round", "The pupil outline seems circular.")
        + observation("Jacket", "Blue jacket", kind="Clothing")
        + observation("Height", "165 cm")
        + "### Appearance: Horns\n- Value: Small\n- Images: 1",
        status="incomplete",
    )
    result = list(service.character_analysis.stream(view["approval_id"]))[-1][1]
    assert result["status"] == "incomplete" and len(provider.requests) == 1
    eyes, scales, ears, pupils = result["proposals"]
    assert (eyes["assessment"], eyes["canon_value"], eyes["field_id"]) == ("consistent", "Grey.", None)
    assert scales["assessment"] == "conflict" and scales["manual_review"]
    assert ears["assessment"] == "consistent" and ears["manual_review"]
    assert ears["legacy_evidence"] == "Her ears taper to points."
    assert pupils["assessment"] == "uncertain" and pupils["manual_review"]
    assert ["disabled" in row["reason"] for row in result["rejected"]] == [True, False, False]
    assert result["rejected"][-1]["original"] == "### Appearance: Horns\n- Value: Small\n- Images: 1"
    history = service.character_analysis.visual_history(MIRA)
    assert history[0]["rejected"] == result["rejected"]

    apply = service.character_analysis.apply_visual
    with pytest.raises(WorkspaceError, match="exact saved legacy value"):
        apply(result["run_id"], ApplyObservations(decisions=[{"index": 0, "value": "Green"}]))
    with pytest.raises(WorkspaceError, match="protected or unresolved"):
        apply(result["run_id"], ApplyObservations(decisions=[{"index": 1, "value": "Gold", "approve_conflict": True}]))
    saved = apply(result["run_id"], ApplyObservations(decisions=[{"index": 0, "value": "Grey."}]))
    assert saved["profile"]["fields"][0]["value"] == "Grey."
    assert "Tail scales: Silver" in saved["original"]


def test_archived_legacy_conflicts_and_locks_protect_structured_canon(workspace):
    legacy_body(workspace, "## Appearance\n### Eyes\nGrey\n- **Hair style:** Cropped undercut.\n"
                           "- Secret cheek mark: Family secret\n")
    options = profile_options(workspace)
    options["profile"]["fields"].extend([
        {"id": "iris", "label": "Eye color", "group": "Face and hair", "value": "Amber"},
        {"id": "scales", "label": "Glass scales", "group": "Custom", "value": "Pale blue", "locked": True},
        {"id": "secret-mark", "label": "Secret cheek mark", "group": "Custom", "visibility": "private", "value": "Family secret"},
    ])
    save_profile(Workspace(workspace), EditProfile.model_validate(options))
    provider = MockVenice()
    provider.catalog = [catalog()]
    service = DraftGeneration(workspace, provider)
    service.refresh_models()
    view = service.character_analysis.prepare_visual(VisualAnalysis(path=MIRA, model=MODEL, uploads=[upload()]))
    outgoing = visual_text(view)
    assert all(value in outgoing for value in ("Grey", "Amber", "Glass scales", '"locked":true'))
    assert "Family secret" not in outgoing and "Secret cheek mark" not in outgoing
    assert any("values disagree for: Eye color" in warning for warning in view["warnings"])

    provider.events = completed(
        observation("Iris colour", "Amber") + observation("Glass scales", "Red")
        + observation("Secret cheek mark", "Black star") + observation("Hair style", "Cropped undercut.")
    )
    result = list(service.character_analysis.stream(view["approval_id"]))[-1][1]
    eyes, scales, private, hair = result["proposals"]
    assert eyes["canon_discrepancy"] and eyes["assessment"] == "conflict"
    assert eyes["existing"] == ["Amber"] and eyes["legacy"] == ["Grey"]
    assert scales["locked"] and scales["assessment"] == "conflict"
    assert private["private_match"] and private["existing"] == []
    assert hair["assessment"] == "consistent"
    before = (workspace / MIRA).read_bytes()
    for index, value in enumerate(("Amber", "Red", "Black star", "Cropped undercut.")):
        with pytest.raises(WorkspaceError, match="protected|already matches"):
            service.character_analysis.apply_visual(result["run_id"], ApplyObservations(decisions=[
                {"index": index, "value": value, "chapter_id": "lantern", "approve_conflict": True},
            ]))
    assert (workspace / MIRA).read_bytes() == before


def test_visual_reasoning_effort_follows_catalog_and_requires_fresh_approval(workspace):
    provider = MockVenice()
    model = catalog()
    capabilities = model.metadata["model_spec"]["capabilities"]
    capabilities.update(supportsReasoningEffort=True, reasoningEffortOptions=["minimal", "high"])
    provider.catalog = [model]
    service = DraftGeneration(workspace, provider)
    service.refresh_models()
    options = VisualAnalysis(path=MIRA, model=MODEL, uploads=[upload(), upload("green")])
    without_effort = service.character_analysis.prepare_visual(options)
    assert "reasoning_effort" not in without_effort["request_preview"]
    with pytest.raises(GenerationError, match="reasoning effort advertised"):
        service.character_analysis.prepare_visual(options.model_copy(update={"reasoning_effort": "medium"}))
    options = options.model_copy(update={"reasoning_effort": "minimal"})
    view = service.character_analysis.prepare_visual(options)
    assert view["request_preview"]["reasoning_effort"] == "minimal"
    capabilities["reasoningEffortOptions"] = ["high"]
    with pytest.raises(GenerationError, match="capabilities changed"):
        list(service.character_analysis.stream(view["approval_id"]))
    assert provider.requests == []

    options = options.model_copy(update={"reasoning_effort": "high"})
    view = service.character_analysis.prepare_visual(options)
    provider.events = completed(
        observation("Hair style", "Short braid") + observation("Hairstyle", "Short braid", images="2")
        + observation("Saddle", "Leather saddle", kind="Appearance")
        + observation("Legs", "56 cm") + observation("Intimate anatomy", "Unsupported")
    )
    result = list(service.character_analysis.stream(view["approval_id"]))[-1][1]
    assert len(result["proposals"]) == len(provider.requests) == 1
    hair = result["proposals"][0]
    assert hair["field"] == "Hairstyle"
    assert [image["view"] for image in hair["images"]] == [1, 2]
    assert len(result["rejected"]) == 3
    assert provider.requests[0].payload()["reasoning_effort"] == "high"
    request = json.loads((workspace / "runs" / result["run_id"] / "request.json").read_bytes())
    assert request["binding"]["reasoning_effort"] == "high"
