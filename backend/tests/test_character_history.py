import json

import pytest

from app.bible import entry_id
from app.chapter_records import body_digest
from app.character_history import read_history
from app.character_profiles import Profile, read_profile, reference_is_approved, review_digest
from app.context import select_chapter_context
from app.metadata import WorkspaceError, new_markdown
from app.providers import CompletionResult, TextDelta
from app.workspace import Workspace
from conftest import update_metadata, write_document
from test_api import api, request, stream_events
from test_generation import MODEL

HEADERS = {"X-Novela-Workspace": "1"}
MIRA = "bible/characters/mira.md"
HELENA = "bible/characters/helena.md"


def fact(subject, destination, value, evidence, **fields):
    return {"category": "character", "subject": subject, "destination": destination, "fact": value,
            "evidence": evidence, "kind": "new", "entry_id": ""} | fields


def analyze(port, provider, workspace, chapter, facts, *, regenerate=False):
    doc = Workspace(workspace).chapters[chapter]
    reply = {"events": ["A character appears."], "ending_state": "The scene ends.", "unresolved": [],
             "lore_suggestions": facts}
    provider.events = [TextDelta(json.dumps(reply)), CompletionResult("completed", MODEL, MODEL, "stop", None, None, None)]
    route = f"/api/chapters/{chapter}/record"
    calls = len(provider.requests)
    status, preview, _ = request(port, route + "/preview", {
        "model": MODEL, "source_body_sha256": body_digest(doc.body), "regenerate": regenerate,
    }, headers=HEADERS)
    assert status == 200, preview
    assert "related_entry_id" in preview["request_preview"]["messages"][0]["content"]
    assert len(provider.requests) == calls
    _, events, _ = request(port, "/api/generations", {"approval_id": preview["approval_id"]}, headers=HEADERS)
    assert stream_events(events)[-1][1]["status"] == "completed"
    assert len(provider.requests) == calls + 1
    assert provider.requests[-1].payload() == preview["request_preview"]
    return request(port, route, headers=HEADERS)[1]


def save_facts(port, chapter, record, group, ids, status=200, reference_edits=()):
    code, result, _ = request(port, f"/api/chapters/{chapter}/record/characters", {
        "chapter_id": chapter, "summary_sha256": record["summary"]["sha256"],
        "suggestion_id": group["id"], "facts": ids, "reference_edits": list(reference_edits),
    }, headers=HEADERS)
    assert code == status, result
    return result


def character_text(workspace, chapter, *paths):
    sources, _, _ = select_chapter_context(Workspace(workspace), chapter, list(paths))
    return "\n".join(source.body for source in sources)


def test_saya_draft_uses_one_identity_and_regeneration_recognizes_selected_facts(api, workspace):
    port, provider = api
    request(port, "/api/workspaces", {"workspace_id": "1"})
    prose = ("Saya's black hair framed golden eyes and feline ears. "
             "She wore a red and white miko robe. She had wandered for years after training with a spear.\n")
    chapter = "lantern"
    source = Workspace(workspace).chapters[chapter]
    write_document(workspace, source.path, source.metadata, prose)
    first, second, third = prose.strip().split(". ")
    facts = [
        fact("Saya", "profile", "Black", first, label="Hair color"),
        fact("saya", "profile", "Golden", first, label="Eye color"),
        fact("Saya", "profile", "Feline ears", first, label="Ears"),
        fact("Saya", "outfit", "Red and white miko robe", second, label="Miko robes", phase="opening"),
        fact("Saya", "reference", "Wandered for years", third, note_category="background"),
        fact("Saya", "reference", "Trained with a spear", third, note_category="training"),
        fact("Saya", "condition", "Invented injury", "Not present.", label="Injury"),
    ]
    record = analyze(port, provider, workspace, chapter, facts)
    group, = record["suggestions"]
    assert record["omitted_lore_suggestions"] == 1
    assert [item["destination"] for item in group["facts"]] == [
        "profile", "profile", "profile", "outfit", "reference", "reference",
    ]
    ids = [item["index"] for item in group["facts"] if item["fact"] != "Wandered for years"]
    result = save_facts(port, chapter, record, group, ids)
    entry = result["entry"]
    assert entry["status"] == "draft"
    ws = Workspace(workspace)
    saved = ws.read(entry["path"])
    profile = read_profile(saved)
    assert reference_is_approved(saved, profile)
    assert {field.label: field.value for field in profile.fields} == {
        "Hair color": "Black", "Eye color": "Golden", "Ears": "Feline ears",
    }
    assert profile.fields[0].model_extra["provenance"]["evidence"] == first
    history = read_history(saved)
    assert history.changes[0].outfit_id == profile.outfits[0].id
    assert [note.value for note in history.notes] == ["Trained with a spear"]
    assert history.notes[0].source_body_sha256 == body_digest(ws.chapters[chapter].body)
    with pytest.raises(WorkspaceError, match="status must be canon"):
        character_text(workspace, "crossing", entry["path"])
    regenerated = analyze(port, provider, workspace, chapter, facts, regenerate=True)
    group, = regenerated["suggestions"]
    assert regenerated["known_lore_facts"] == 5
    assert group["target_path"] == entry["path"]
    pending, = group["facts"]
    assert pending["fact"] == "Wandered for years"
    save_facts(port, chapter, regenerated, group, [pending["index"]], reference_edits=[
        {"index": pending["index"], "value": "Years of wandering preceded her arrival"},
    ])
    repeated = analyze(port, provider, workspace, chapter, facts, regenerate=True)
    assert repeated["known_lore_facts"] == 6 and not repeated["suggestions"]
    assert sum(path.startswith("bible/characters/") for path in Workspace(workspace).document_paths()) == 2
    code, _, _ = request(port, "/api/bible/" + entry["path"], {
        "sha256": Workspace(workspace).read(entry["path"]).sha256, "status": "canon",
    }, method="PUT", headers=HEADERS)
    assert code == 200
    with pytest.raises(WorkspaceError, match="not eligible"):
        character_text(workspace, "arrival", entry["path"])
    latest = character_text(workspace, "crossing", entry["path"])
    assert "Eye color: Golden" in latest and "Red and white miko robe" in latest
    assert "Trained with a spear" in latest and "Years of wandering" in latest


def seed_helena(workspace):
    profile = Profile.model_validate({
        "fields": [
            {"id": "eyes", "group": "Face and hair", "label": "Eye color", "value": "Amber", "visibility": "eligible"},
            {"id": "voice", "group": "Personality and voice", "label": "Speech", "value": "Measured",
             "section": "personality", "visibility": "eligible"},
            {"id": "secret", "group": "Personality in context", "label": "Fears", "value": "Private lantern vow",
             "section": "personality", "visibility": "private"},
            {"id": "optional", "group": "Face and hair", "label": "Lashes", "value": "Selection-only lashes"},
        ],
        "outfits": [
            {"id": "formal", "name": "Formal vestments", "description": "Grand Priestess court vestments"},
            {"id": "travel", "name": "Traveling clothes", "description": "Practical traveling clothes", "available_after": "lantern"},
        ],
        "changes": [{"field_id": "voice", "after_chapter": "lantern", "value": "Measured, now with plain words"}],
    })
    history = {
        "changes": [
            {"id": "vestments", "chapter_id": "arrival", "phase": "opening", "kind": "outfit", "outfit_id": "formal"},
            {"id": "trust", "chapter_id": "arrival", "phase": "opening", "kind": "relationship", "label": "Trust",
             "value": "Helena doubts the courier", "other_path": MIRA},
        ],
    }
    (workspace / HELENA).write_bytes(new_markdown({
        "title": "Helena", "aliases": ["High Priestess"], "status": "canon",
        "profile_version": 1, "character_profile": profile.model_dump(), "profile_review": review_digest(profile, ""),
        "character_history": history,
    }))
    return profile


def test_existing_changes_use_chapter_phases_and_shared_draft_review_context(api, workspace):
    port, provider = api
    request(port, "/api/workspaces", {"workspace_id": "1"})
    profile = seed_helena(workspace)
    update_metadata(workspace, MIRA, character_history={"changes": [{
        "id": "professional-trust", "chapter_id": "arrival", "phase": "opening",
        "kind": "relationship", "label": "Trust", "other_path": HELENA, "value": "Mira waits for proof",
    }]})
    chapter = "lantern"
    source = Workspace(workspace).chapters[chapter]
    first = "The High Priestess traded her vestments for practical traveling clothes."
    second = "After Mira saved the dispatch, Helena trusted her judgment."
    third = "Helena's natural eyes were blue."
    fourth = "Helena revealed she learned ward magic from the archivist."
    write_document(workspace, source.path, source.metadata, "\n".join([first, second, third, fourth]) + "\n")
    target = {"kind": "addition", "entry_id": entry_id(HELENA)}
    facts = [
        fact("High Priestess", "outfit", "Practical traveling clothes", first, label="Travel", **target),
        fact("Helena", "relationship", "Helena trusts Mira's judgment", second,
             label="Trust", related_entry_id=entry_id(MIRA), **target),
        fact("Helena", "profile", "Blue", third, label="Eye color", **target),
        fact("Helena", "reference", "Trained in ward magic", fourth, note_category="training", **target),
    ]
    record = analyze(port, provider, workspace, chapter, facts)
    group, = record["suggestions"]
    assert group["subject"] == "Helena" and group["target_path"] == HELENA
    discrepancy = next(item for item in group["facts"] if item.get("kind") == "conflict")
    assert discrepancy["destination"] == "discrepancy" and discrepancy["evidence"] == third
    save_facts(port, chapter, record, group, [discrepancy["index"]], status=422)
    assert "Grand Priestess court vestments" in character_text(workspace, "crossing", HELENA)
    ids = [item["index"] for item in group["facts"] if "kind" not in item]
    save_facts(port, chapter, record, group, ids)
    saved = Workspace(workspace).read(HELENA)
    assert read_profile(saved) == profile and reference_is_approved(saved, profile)
    earlier = character_text(workspace, "lantern", HELENA)
    later = character_text(workspace, "crossing", HELENA)
    assert "Eye color: Amber" in earlier and "Grand Priestess court vestments" in earlier
    assert "Helena doubts the courier" in earlier
    assert "Practical traveling clothes" not in earlier and "ward magic" not in earlier
    assert "Practical traveling clothes" in later and "Grand Priestess court vestments" not in later
    assert "Toward Mira" in later and "Helena trusts Mira's judgment" in later
    assert "From Mira \u00b7 Trust: Mira waits for proof" in later
    assert "Measured, now with plain words" in later and "Trained in ward magic" in later
    assert "Private lantern vow" not in later and "Selection-only lashes" not in later
    mira = character_text(workspace, "crossing", MIRA)
    assert "From Helena" in mira and "Toward Helena" in mira
    assert "Mira waits for proof" in mira and "Helena trusts Mira's judgment" in mira
    assert "Helena doubts the courier" in character_text(workspace, "lantern", MIRA)
    flashback = Workspace(workspace).insert_chapter("Earlier harbor visit", 3)
    update_metadata(workspace, f"chapters/{flashback}/manuscript.md", timeline_after="arrival")
    assert character_text(workspace, flashback, HELENA) == earlier
    update_metadata(workspace, "chapters/crossing/manuscript.md", canon_status="canonical")
    anchor = Workspace(workspace).insert_chapter("Before the court visit", 0)
    update_metadata(workspace, f"chapters/{flashback}/manuscript.md", timeline_after=anchor)
    future = Workspace(workspace).insert_chapter("Return to the harbor", len(Workspace(workspace).order))
    details = Workspace(workspace).read(HELENA)
    history = read_history(details).model_dump()
    history["changes"].append({"id": "flashback-clothing", "chapter_id": flashback, "phase": "ending",
                               "kind": "outfit", "label": "Old clothing", "value": "Earlier disguise"})
    # Anchor the flashback before the later outfit even though it appears afterward in reading order.
    update_metadata(workspace, details.path, character_history=history)
    assert "Earlier disguise" not in character_text(workspace, "crossing", HELENA)
    assert "Traveling clothes" in character_text(workspace, future, HELENA)
    assert "Earlier disguise" not in character_text(workspace, future, HELENA)
    current = Workspace(workspace)
    review_status, review, _ = request(port, "/api/reviews/preview", {
        "chapter_id": "crossing", "project_sha256": current.project.sha256,
        "manuscript_sha256": current.chapters["crossing"].sha256,
        "passes": [{"kind": "appearance", "model": MODEL, "context_paths": [HELENA]},
                   {"kind": "dialogue", "model": MODEL, "context_paths": [HELENA]}],
    }, headers=HEADERS)
    assert review_status == 200, review
    for rendered in review["passes"]:
        payload = rendered["request_preview"]["messages"]
        assert json.loads(payload[1]["content"])["evidence"] == [{"source": HELENA, "text": later}]
        assert rendered["source_tokens"][0]["estimated_tokens"] > 0
    assert "permanent features" in review["passes"][0]["request_preview"]["messages"][0]["content"]
    assert "temporary reactions" in review["passes"][1]["request_preview"]["messages"][0]["content"]
    repeated = analyze(port, provider, workspace, chapter, facts, regenerate=True)
    assert repeated["known_lore_facts"] == 3 and repeated["suggestions"][0]["facts"][0]["destination"] == "discrepancy"
    assert len(read_history(Workspace(workspace).read(HELENA)).changes) == 5


def test_linked_reference_canon_boundary_and_manual_opening_override(api, workspace):
    port, _ = api
    request(port, "/api/workspaces", {"workspace_id": "1"})
    seed_helena(workspace)
    write_document(workspace, "bible/lore/helena-archive.md", {
        "title": "Archive discovery", "status": "canon", "updates_entry": HELENA,
        "source_chapter": "lantern", "source_summary_sha256": "a" * 64, "available_after": "lantern",
    }, "A map lies under the archive steps.\n")
    detail_route = f"/api/character-profile/{HELENA}?chapter_id=lantern"
    status, view, _ = request(port, detail_route, headers=HEADERS)
    assert status == 200 and view["linked_notes"][0]["source_chapter"] == "lantern"
    assert view["chapter_state"]["opening"][0]["outfit_id"] == "formal"
    history = view["history"]
    history["changes"].append({"id": "travel-at-start", "kind": "outfit", "phase": "opening",
                               "chapter_id": "lantern", "outfit_id": "travel"})
    status, view, _ = request(port, "/api/character-profile", {
        "path": HELENA, "sha256": view["sha256"], "profile": None, "history": history, "chapter_id": "lantern",
    }, method="PUT", headers=HEADERS)
    assert status == 200, view
    assert view["reference_approved"]
    assert view["chapter_state"]["opening"][0]["outfit_id"] == "travel"
    assert "Practical traveling clothes" in character_text(workspace, "lantern", HELENA)
    assert "archive steps" not in character_text(workspace, "lantern", HELENA)
    assert "archive steps" in character_text(workspace, "crossing", HELENA)
    source = Workspace(workspace).chapters["lantern"]
    update_metadata(workspace, source.path, canon_status="noncanonical")
    assert "archive steps" not in character_text(workspace, "crossing", HELENA)
    assert "Grand Priestess court vestments" in character_text(workspace, "crossing", HELENA)


def test_unknown_character_match_is_review_only_and_keeps_recap(api, workspace):
    port, provider = api
    request(port, "/api/workspaces", {"workspace_id": "1"})
    seed_helena(workspace)
    chapter = "lantern"
    source = Workspace(workspace).chapters[chapter]
    evidence = "The navigator trained with the tide pilots."
    write_document(workspace, source.path, source.metadata, evidence + "\n")
    suggestions = [
        fact("The Navigator", "reference", "Trained with the tide pilots", evidence,
             kind="addition", entry_id=entry_id(HELENA), note_category="training"),
        fact("Helena", "relationship", "Trusts an unknown character", evidence, label="Trust",
             entry_id=entry_id(HELENA), kind="addition", related_entry_id="a" * 24),
        fact("The Navigator", "incidental", "Passed the doorway", evidence),
    ]
    record = analyze(port, provider, workspace, chapter, suggestions)
    assert record["summary"] and record["omitted_lore_suggestions"] == 1
    group, = record["suggestions"]
    item, = group["facts"]
    assert item["kind"] == "ambiguous"
    assert group["matches"][0]["path"] == HELENA
    save_facts(port, chapter, record, group, [item["index"]], status=422)
    assert not read_history(Workspace(workspace).read(HELENA)).notes
