import base64
import json
from hashlib import sha256
from io import BytesIO
from threading import Event

import pytest

PIL = pytest.importorskip("PIL.Image")
from PIL.PngImagePlugin import PngInfo

from app.character_analysis import AdoptObservations, VisualAnalysis, VisualReview
from app.character_images import attach_image, image_bytes, list_images, remove_image
from app.generation import DraftGeneration, GenerationError
from app.metadata import WorkspaceError
from app.providers import CompletionResult, ModelInfo, ProviderError, TextDelta, TokenUsage
from app.settings import CompletionLimits
from app.workspace import Workspace
from test_character_profiles import MIRA, profile_options
from test_generation import MODEL, MockVenice

from app.character_profiles import EditProfile, save_profile


def illustration(color, fmt="PNG"):
    image = PIL.new("RGB", (20, 16), color)
    stream = BytesIO()
    if fmt == "PNG":
        metadata = PngInfo()
        metadata.add_text("Comment", "Fictional metadata marker")
        image.save(stream, format=fmt, pnginfo=metadata)
    else:
        image.save(stream, format=fmt, comment=b"Fictional metadata marker")
    return stream.getvalue()


def catalog(*, vision=True, multiple=True, schema=True):
    return ModelInfo(MODEL, context_capacity=16000, metadata={"model_spec": {"capabilities": {
        "supportsVision": vision, "supportsMultipleImages": multiple, "supportsResponseSchema": schema,
    }}}, pricing_usd_per_million={"input": 1.0, "output": 2.0})


def attach(workspace, color="blue", fmt="PNG", label="Front"):
    raw = illustration(color, fmt)
    name = "illustration." + ("png" if fmt == "PNG" else "jpg")
    row = attach_image(Workspace(workspace), MIRA, name, label, base64.b64encode(raw).decode("ascii"))
    return row, raw


def completed(proposals):
    return [TextDelta(json.dumps({"proposals": proposals})),
            CompletionResult("completed", MODEL, MODEL, "stop", TokenUsage(421, 92), None, None)]


def observation(identifier, field, value, evidence, visibility="visible"):
    return {"field": field, "image_id": identifier, "value": value, "evidence": evidence, "visibility": visibility}


@pytest.mark.parametrize("limits_enabled", [False, True])
def test_approved_image_batch_compare_adopt_and_later_text_only(workspace, limits_enabled):
    save_profile(Workspace(workspace), EditProfile.model_validate(profile_options(workspace)))
    provider = MockVenice()
    provider.catalog = [catalog()]
    service = DraftGeneration(workspace, provider, CompletionLimits(limits_enabled, 1500))
    front, original = attach(workspace)
    side, _ = attach(workspace, "green", "JPEG", "Side")
    assert provider.requests == [] and provider.catalog_reads == 0
    reopened = Workspace(workspace)
    assert list_images(reopened, MIRA) == [front, side]
    row, sent_bytes = image_bytes(reopened, MIRA, front["id"])
    assert row["sha256"] == sha256(sent_bytes).hexdigest() and sent_bytes != original
    assert PIL.open(BytesIO(sent_bytes)).getpixel((4, 6)) == (0, 0, 255)
    assert "Comment" not in PIL.open(BytesIO(sent_bytes)).info
    assert not any(".novela-assets" in path for path in reopened.document_paths())
    with pytest.raises(WorkspaceError):
        reopened.author_document(".novela-assets/characters/notes.md")

    service.refresh_models()
    options = VisualAnalysis(path=MIRA, model=MODEL, images=[side["id"], front["id"]], compare_fields=["hair"])
    view = service.character_analysis.prepare_visual(options)
    assert view["estimated_cost_usd"] is None and "unknown" in view["warning"]
    assert view["max_cost_usd"] is None
    assert view["max_completion_tokens"] == (1500 if limits_enabled else None)
    assert view["estimated_input_tokens"] < 1400
    assert view["images"] == [side, front] and view["structured"]
    assert "data:image" not in str(view) and "Black braid" in str(view) and "Family secret" not in str(view)
    assert provider.requests == []
    provider.events = completed([
        observation(side["id"], "Eye color", "Possibly green", "Cool green highlight", "uncertain"),
        observation(front["id"], "Eye color", "Blue", "Blue pupil surround"),
        observation(front["id"], "Scars", "", "The fringe obscures the forehead", "obscured"),
    ])
    events = list(service.character_analysis.stream(view["approval_id"]))
    result = events[-1][1]
    assert result["status"] == "completed" and result["estimated_cost_usd"] == pytest.approx(.000605)
    assert [row["value"] for row in result["proposals"]] == ["Possibly green", "Blue", ""]
    assert provider.catalog_reads == 2 and len(provider.requests) == 1
    payload = provider.requests[0].payload()
    assert "max_tokens" not in payload
    if limits_enabled:
        assert payload["max_completion_tokens"] == view["request_preview"]["max_completion_tokens"] == 1500
    else:
        assert "max_completion_tokens" not in payload and "max_completion_tokens" not in view["request_preview"]
    assert payload["venice_parameters"]["include_venice_system_prompt"] is False
    assert payload["response_format"]["type"] == "json_schema"
    parts = payload["messages"][1]["content"]
    for part, image in zip(parts[1:], [side, front], strict=True):
        url = part["image_url"]["url"]
        assert url.startswith("data:" + image["mime"] + ";base64,")
        assert sha256(base64.b64decode(url.split(",", 1)[1])).hexdigest() == image["sha256"]
    directory = workspace / "runs" / result["run_id"]
    for path in directory.iterdir():
        assert b"data:image" not in path.read_bytes()
        assert base64.b64encode(sent_bytes) not in path.read_bytes()
    with pytest.raises(GenerationError, match="current character analysis"):
        list(service.character_analysis.stream(view["approval_id"]))

    character_before = reopened.resolve(MIRA).read_bytes()
    with pytest.raises(WorkspaceError, match="obscured"):
        service.character_analysis.review_visual(result["run_id"], VisualReview(decisions=[{"index": 2, "action": "proposed"}]))
    updated = service.character_analysis.review_visual(result["run_id"], VisualReview(decisions=[
        {"index": 0, "action": "variant"}, {"index": 1, "action": "keep"}, {"index": 2, "action": "dismiss"},
    ]))
    assert updated["proposals"][0]["review"]["image_sha256"] == side["sha256"]
    assert reopened.resolve(MIRA).read_bytes() == character_before
    assert service.character_analysis.visual_history(MIRA)[0]["proposals"][1]["review"]["decision"] == "keep"
    updated_profile = service.character_analysis.adopt_visual(result["run_id"], AdoptObservations(indices=[0]))
    assert updated_profile["profile"]["outfits"][-1]["visibility"] == "selected"
    assert updated_profile["profile"]["outfits"][-1]["provenance"]["image_id"] == side["id"]
    assert not updated_profile["reference_approved"]
    with pytest.raises(GenerationError, match="sources changed"):
        service.character_analysis.adopt_visual(result["run_id"], AdoptObservations(indices=[0]))
    provider.events = [TextDelta("A gull called."), CompletionResult("completed", MODEL, MODEL, "stop", None, None, None)]
    draft = service.prepare("lantern", model=MODEL, draft_mode="quick", context_paths=[], instruction="Open the gate.")
    service.run(draft["approval_id"])
    assert len(provider.requests) == 2
    assert all(isinstance(m["content"], str) for m in provider.requests[1].payload()["messages"])
    assert "image_url" not in str(draft["request_preview"])


def test_vision_limits_schema_fallback_staleness_and_removal(workspace):
    original_file = workspace.parent / "outside.png"
    original_file.write_bytes(illustration("red"))
    front, _ = attach(workspace)
    side, _ = attach(workspace, "green", label="Side")
    provider = MockVenice()
    provider.catalog = [catalog(vision=False)]
    service = DraftGeneration(workspace, provider)
    options = VisualAnalysis(path=MIRA, model=MODEL, images=[front["id"]])
    service.refresh_models()
    with pytest.raises(GenerationError, match="catalog-confirmed"):
        service.character_analysis.prepare_visual(options)
    provider.catalog = [catalog(multiple=False, schema=False)]
    service.refresh_models()
    with pytest.raises(GenerationError, match="image count"):
        service.character_analysis.prepare_visual(options.model_copy(update={"images": [front["id"], side["id"]]}))
    view = service.character_analysis.prepare_visual(options)
    assert not view["structured"] and "response_format" not in view["request_preview"]
    remove_image(Workspace(workspace), MIRA, front["id"])
    with pytest.raises(GenerationError, match="sources changed"):
        list(service.character_analysis.stream(view["approval_id"]))
    assert original_file.read_bytes() == illustration("red") and not provider.requests
    options = options.model_copy(update={"images": [side["id"]]})
    view = service.character_analysis.prepare_visual(options)
    provider.catalog = [catalog(schema=True)]
    with pytest.raises(GenerationError, match="capabilities changed"):
        list(service.character_analysis.stream(view["approval_id"]))
    assert not provider.requests
    service.refresh_models()
    provider.events = completed([observation(side["id"], "Hairstyle", "Short curls", "Curls by the ear")])
    view = service.character_analysis.prepare_visual(options)
    result = list(service.character_analysis.stream(view["approval_id"]))[-1][1]
    assert len(provider.requests) == 1
    remove_image(Workspace(workspace), MIRA, side["id"])
    with pytest.raises(GenerationError, match="sources changed"):
        service.character_analysis.review_visual(result["run_id"], VisualReview(decisions=[{"index": 0, "action": "keep"}]))


@pytest.mark.parametrize("case", ["malformed", "unselected", "obscured", "measurement", "cancel", "provider_error"])
def test_visual_failures_are_visible_without_implicit_retries(workspace, case):
    row, _ = attach(workspace)
    provider = MockVenice()
    provider.catalog = [catalog(schema=False)]
    service = DraftGeneration(workspace, provider)
    service.refresh_models()
    options = VisualAnalysis(path=MIRA, model=MODEL, images=[row["id"]])
    view = service.character_analysis.prepare_visual(options)
    expected = "failed"
    if case == "malformed":
        provider.events = [TextDelta("not JSON"), *completed([])[1:]]
    elif case == "unselected":
        provider.events = completed([observation("unknown", "Eye color", "Brown", "Visible color")])
    elif case == "obscured":
        provider.events = completed([observation(row["id"], "Eye color", "Brown", "Eyes hidden", "obscured")])
    elif case == "measurement":
        provider.events = completed([observation(row["id"], "Proportions", "Waist: 75 cm", "Estimated by the pose")])
    elif case == "provider_error":
        provider.events = [ProviderError("Provider reported rate limiting.", http_status=429)]
    elif case == "cancel":
        provider.events = completed([])
        expected = "cancelled"
    cancelled = Event()
    events = service.character_analysis.stream(view["approval_id"], cancelled)
    assert next(events)[0] == "start"
    if case == "cancel":
        cancelled.set()
    result = list(events)[-1][1]
    assert result["status"] == expected and not result["proposals"]
    assert len(provider.requests) == (0 if case == "cancel" else 1)
    if case == "provider_error":
        assert result["error"]["http_status"] == 429
    assert b"data:image" not in (workspace / "runs" / result["run_id"] / "request.json").read_bytes()


def test_invalid_visual_reference_bytes(workspace):
    root = Workspace(workspace)
    for value in (b"not an image", illustration("blue")[:-18]):
        with pytest.raises(WorkspaceError, match="valid, complete"):
            attach_image(root, MIRA, "picture.png", "", base64.b64encode(value).decode("ascii"))
    image = PIL.new("RGB", (4097, 1))
    data = BytesIO()
    image.save(data, format="PNG")
    with pytest.raises(WorkspaceError, match="4096 pixels"):
        attach_image(root, MIRA, "large.png", "", base64.b64encode(data.getvalue()).decode("ascii"))
    assert list_images(root, MIRA) == []
