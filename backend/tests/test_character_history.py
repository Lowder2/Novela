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
        fact("Saya", "profile", "Black", first, entry_id=None, label="Hair color",
             group="Face and hair", section="appearance", classification="new",
             field_id=None, related_entry_id=None, note_category=None, phase=None, match_ambiguous=False),
        fact("saya", "profile", "", first, label="Eye color") | {"value": "Golden"},
        fact("Saya", "profile", "Feline ears", first, label="Ears"),
        fact("Saya", "outfit", "Red and white miko robe", second, label="Miko robes", phase="opening"),
        fact("Saya", "reference", "Wandered for years", third, note_category="background"),
        fact("Saya", "reference", "Trained with a spear", third, note_category="training"),
        fact("Saya", "condition", "Invented injury", "Not present.", label="Injury"),
        fact("Saya", "profile", "Amber", first, label="Eye color") | {"value": "Green"},
    ]
    record = analyze(port, provider, workspace, chapter, facts)
    group, = record["suggestions"]
    assert record["omitted_lore_suggestions"] == 2 and record["unmatched_lore_evidence"] == 1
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


def test_planned_insertion_resolves_summary_outfit_and_continuity_at_its_position(api, workspace):
    port, provider = api
    assert request(port, "/api/workspaces", {"workspace_id": "1"})[0] == 200
    seed_helena(workspace)
    chapter = Workspace(workspace).chapters["lantern"]
    prose = "Helena promised to return at sunset."
    write_document(workspace, chapter.path, chapter.metadata, prose)
    recap = "chapters/lantern/summary.md"
    # A stale predecessor should appear as an issue even when an older recap exists.
    write_document(workspace, recap, {"source_body_sha256": "0" * 64}, "Helena made a promise.")
    earlier = Workspace(workspace).chapters["arrival"]
    write_document(workspace, "chapters/arrival/summary.md", {"source_body_sha256": body_digest(earlier.body)}, "Helena arrived.")
    available = "bible/lore/lantern-discovery.md"
    write_document(workspace, available, {"title": "Lantern discovery", "status": "canon", "available_after": "lantern"},
                   "The harbor lantern is hollow.")
    detail_route = "/api/chapters/lantern/continuity"
    status, _, _ = request(port, detail_route, {
        "sha256": None, "source_body_sha256": body_digest(Workspace(workspace).chapters["lantern"].body),
        "selection": [0, len(prose)], "detail": {"kind": "promise", "evidence": prose, "subjects": ["Helena"]},
    }, method="PUT", headers=HEADERS)
    assert status == 200
    current = Workspace(workspace)
    before = current.order.index("lantern")
    after = before + 1

    def query(position):
        return f"new_chapter_position={position}&project_sha256={current.project.sha256}"

    def listing(position):
        status, result, _ = request(port, f"/api/documents?chapter_id=crossing&{query(position)}", headers=HEADERS)
        assert status == 200
        return result["previous_summary"], {row["path"]: row for row in result["documents"]}

    previous, early = listing(before)
    assert previous["chapter_id"] == "arrival" and previous["issue"] is None
    previous, late = listing(after)
    assert previous["chapter_id"] == "lantern" and "stale" in previous["issue"]
    assert early[available]["issue"] and late[available]["issue"] is None
    assert "now with plain words" not in early[HELENA]["profile_context"]["text"]
    assert "now with plain words" in late[HELENA]["profile_context"]["text"]
    for position, eligible in [(before, False), (after, True)]:
        response = request(port, f"/api/chapters/crossing/continuity?{query(position)}",
                           {"instruction": "Helena returns.", "summaries": []}, headers=HEADERS)
        assert response[0] == 200 and response[1]["records"][0]["eligible"] is eligible
    row = response[1]["records"][0]
    choice = {key: row[key] for key in ("chapter_id", "id", "sha256", "source_body_sha256")} | {"excerpt": "quote"}
    options = {"model": MODEL, "instruction": "Helena returns.", "project_sha256": current.project.sha256,
               "context_paths": [HELENA], "profiles": [{"path": HELENA, "outfit": "travel"}]}
    assert request(port, "/api/context/preview", options | {"new_chapter_position": before}, headers=HEADERS)[0] == 422
    status, preview, _ = request(port, "/api/context/preview", options | {"new_chapter_position": after,
                                "continuity": [choice]}, headers=HEADERS)
    assert status == 200 and preview["timeline_after"] == "lantern"
    text = json.dumps(preview["request_preview"]["messages"])
    assert "Practical traveling clothes" in text and prose in text and "Private lantern vow" not in text
    assert Workspace(workspace).order == current.order and not provider.requests


def attribute(subject, section, group, label, value, evidence, **fields):
    return {"category": "character", "subject": subject, "destination": "profile", "kind": "new",
            "entry_id": "", "section": section, "group": group, "label": label, "value": value,
            "evidence": evidence} | fields


def test_finish_chapter_prepopulates_only_selected_custom_attributes(api, workspace):
    port, provider = api
    request(port, "/api/workspaces", {"workspace_id": "1"})
    chapter = "lantern"
    source = Workspace(workspace).chapters[chapter]
    markings = "Neri had two silver rings on the tip of her tail."
    eyes = "Neri's eyes were gold."
    trait = "Neri never named a source, even when offered a pardon."
    write_document(workspace, source.path, source.metadata, "\n".join((markings, eyes, trait)) + "\n")
    facts = [
        attribute("Neri", "appearance", "Tail details", "Tail bands", "Two silver rings at the tip", markings),
        attribute("Neri", "appearance", "Face and hair", "Eyes", "Gold", eyes),
        attribute("Neri", "appearance", "Face", "Eye Colour", "Gold", eyes),
        attribute("Neri", "personality", "Professional ethics", "Source protection", "Never names a source", trait),
        attribute("Neri", "appearance", "Build", "Stature", "Tall", "Neri stood tall."),
        attribute("Neri", "appearance", " ", "Unspecified detail", "Tall", markings),
    ]
    record = analyze(port, provider, workspace, chapter, facts)
    group, = record["suggestions"]
    assert record["known_lore_facts"] == 1
    assert record["omitted_lore_suggestions"] == 2
    assert [item["label"] for item in group["facts"]] == ["Tail bands", "Eye color", "Source protection"]
    selected = [item["index"] for item in group["facts"] if item["label"] != "Eye color"]
    result = save_facts(port, chapter, record, group, selected)
    entry = result["entry"]
    assert entry["status"] == "draft"
    profile = read_profile(Workspace(workspace).read(entry["path"]))
    assert [(field.section, field.group, field.label, field.value) for field in profile.fields] == [
        ("appearance", "Tail details", "Tail bands", "Two silver rings at the tip"),
        ("personality", "Professional ethics", "Source protection", "Never names a source"),
    ]
    assert [field.model_extra["provenance"]["evidence"] for field in profile.fields] == [markings, trait]


def test_finish_chapter_profile_additions_and_corrections_require_editor_save(api, workspace):
    port, provider = api
    request(port, "/api/workspaces", {"workspace_id": "1"})
    before = seed_helena(workspace)
    chapter = "lantern"
    source = Workspace(workspace).chapters[chapter]
    eyes = "Helena's natural eyes were blue."
    speaking = "Helena always spoke in measured phrases, pausing between clauses."
    custom = "Helena had a silver crescent embedded in her left thumbnail."
    lashes = "Helena's lashes were grey."
    prose = "\n".join((eyes, speaking, custom, lashes)) + "\n"
    write_document(workspace, source.path, source.metadata, prose)
    identity = {"entry_id": entry_id(HELENA), "kind": "addition"}
    facts = [
        attribute("Helena", "appearance", "Face", "Eye Colour", "Blue", eyes, **identity),
        attribute("Helena", "appearance", "Face", "Eyes", "Blue", eyes, **identity),
        attribute("Helena", "personality", "Dialogue", "Phrasing", "Measured, with pauses between clauses", speaking,
                  field_id="voice", classification="refinement", **identity),
        attribute("Helena", "appearance", "Hands", "Thumbnail inlay", "Silver crescent in left thumbnail", custom, **identity),
        attribute("Helena", "appearance", "Face", "Lashes", "Grey", lashes, field_id="optional", **identity),
        attribute("Helena", "appearance", "Face", "Lashes", "Grey", lashes, **identity),
    ]
    record = analyze(port, provider, workspace, chapter, facts)
    comparison = json.loads(provider.requests[-1].payload()["messages"][2]["content"])["story_bible"]
    row = next(item for item in comparison if item["entry_id"] == identity["entry_id"])
    assert {field["id"]: field["value"] for field in row["profile_fields"]} == {"eyes": "Amber", "voice": "Measured"}
    assert "Selection-only lashes" not in row["established_content"]
    assert "Private lantern vow" not in row["established_content"]
    assert record["known_lore_facts"] == 1 and record["omitted_lore_suggestions"] == 1
    group, = record["suggestions"]
    correction, voice, addition, lashes_correction = group["facts"]
    assert (correction["destination"], correction["label"], correction["field_id"]) == ("discrepancy", "Eye color", "eyes")
    assert (voice["destination"], voice["label"], voice["field_id"]) == ("discrepancy", "Speech", "voice")
    assert (correction["classification"], correction["existing_value"]) == ("conflict", "Amber")
    assert (voice["classification"], voice["existing_value"]) == ("refinement", "Measured")
    assert addition["destination"] == "profile" and addition["group"] == "Hands"
    assert addition["classification"] == "new"
    assert lashes_correction["field_id"] == "optional" and lashes_correction["destination"] == "discrepancy"
    original = (workspace / HELENA).read_bytes()
    for item in group["facts"]:
        save_facts(port, chapter, record, group, [item["index"]], status=422)
    status, details, _ = request(port, f"/api/character-profile/{HELENA}?chapter_id={chapter}", headers=HEADERS)
    assert status == 200
    review = details["chapter_profile_review"]
    assert review["stale"] is False and review["facts"] == group["facts"]
    assert [item["evidence"] for item in review["facts"]] == [eyes, speaking, custom, lashes]
    assert (workspace / HELENA).read_bytes() == original

    proposed = details["profile"]
    proposed["fields"][0]["value"] = correction["fact"]
    proposed["fields"][3]["value"] = lashes_correction["fact"]
    proposed["fields"].append({"id": "thumbnail-inlay", "group": addition["group"], "label": addition["label"],
                               "section": addition["section"], "value": addition["fact"], "visibility": "selected"})
    editor_save = {"path": HELENA, "sha256": details["sha256"], "chapter_id": chapter, "profile": proposed,
                   "chapter_review_sha256": review["summary_sha256"]}
    write_document(workspace, source.path, source.metadata, prose + "A bell rang.\n")
    status, _, _ = request(port, "/api/character-profile", editor_save, method="PUT", headers=HEADERS)
    assert status == 409
    assert (workspace / HELENA).read_bytes() == original
    write_document(workspace, source.path, source.metadata, prose)
    status, _, _ = request(port, "/api/character-profile", editor_save, method="PUT", headers=HEADERS)
    assert status == 200
    profile = read_profile(Workspace(workspace).read(HELENA))
    assert profile.fields[0] == before.fields[0].model_copy(update={"value": "Blue"})
    assert profile.fields[1:3] == before.fields[1:3]
    assert profile.fields[3] == before.fields[3].model_copy(update={"value": "Grey"})
    assert profile.fields[-1].visibility == "selected"
    assert profile.changes == before.changes


def test_finish_chapter_flags_duplicate_matches_and_keeps_outfits_out_of_profile(api, workspace):
    port, provider = api
    request(port, "/api/workspaces", {"workspace_id": "1"})
    profile = seed_helena(workspace)
    profile.fields.append(profile.fields[0].model_copy(update={"id": "eye-copy", "label": "Eye-Colour"}))
    update_metadata(workspace, HELENA, character_profile=profile.model_dump(), profile_review=review_digest(profile, ""))
    chapter = "lantern"
    source = Workspace(workspace).chapters[chapter]
    eyes = "Helena's natural eyes were blue."
    outfit = "Helena pulled on a traveling cloak before she left the archive."
    write_document(workspace, source.path, source.metadata, f"{eyes}\n{outfit}\n")
    target = {"entry_id": entry_id(HELENA), "kind": "addition"}
    facts = [
        attribute("Helena", "appearance", "Face", "Eyes", "Blue", eyes, field_id="eyes", **target),
        attribute("Helena", "appearance", "Face", "Eyes", "Blue", eyes, field_id="nonexistent", **target),
        attribute("Helena", "appearance", "Face", "Eyes", "Blue", eyes, field_id="eyes",
                  entry_id=entry_id(MIRA), kind="addition"),
        attribute("Helena", "appearance", "Face", "Eyes", "Blue", eyes, entry_id="f" * 24, kind="addition"),
        attribute("Helena", "appearance", "Presentation", "Clothing", "Traveling cloak", outfit,
                  classification="chapter_state", **target),
    ]
    record = analyze(port, provider, workspace, chapter, facts)
    group, = record["suggestions"]
    ambiguity, chapter_state = group["facts"]
    assert record["omitted_lore_suggestions"] == 3
    assert ambiguity["match_ambiguous"] is True and "field_id" not in ambiguity
    assert (chapter_state["destination"], chapter_state["classification"]) == ("outfit", "chapter_state")
    save_facts(port, chapter, record, group, [ambiguity["index"]], status=422)

    dismissal = f"/api/chapters/{chapter}/record/profile-proposals/{ambiguity['index']}/dismiss"
    before = (workspace / HELENA).read_bytes()
    assert request(port, dismissal, {"sha256": "f" * 64}, headers=HEADERS)[0] == 422
    assert request(port, dismissal, {"sha256": record["summary"]["sha256"]}, headers=HEADERS)[0] == 200
    assert (workspace / HELENA).read_bytes() == before
    record = request(port, f"/api/chapters/{chapter}/record", headers=HEADERS)[1]
    group, = record["suggestions"]
    assert group["facts"] == [chapter_state]
    save_facts(port, chapter, record, group, [chapter_state["index"]])
    saved = Workspace(workspace).read(HELENA)
    assert read_profile(saved) == profile
    assert read_history(saved).changes[-1].value == "Traveling cloak"
    repeated = analyze(port, provider, workspace, chapter, facts, regenerate=True)
    assert repeated["known_lore_facts"] == 1
    assert repeated["suggestions"][0]["facts"][0]["match_ambiguous"] is True


def test_finish_chapter_uses_timeline_profile_values_and_invalidates_changed_refs(api, workspace):
    port, provider = api
    request(port, "/api/workspaces", {"workspace_id": "1"})
    seed_helena(workspace)
    chapter = "crossing"
    source = Workspace(workspace).chapters[chapter]
    speech = "As before, Helena spoke in measured, plain words."
    conflicting_speech = "Helena corrected the record: she had always spoken in measured phrases without using plain words."
    eyes = "Helena's natural eyes were blue."
    write_document(workspace, source.path, source.metadata | {"timeline_after": "lantern"},
                   f"{speech}\n{conflicting_speech}\n{eyes}\n")
    target = {"entry_id": entry_id(HELENA), "kind": "addition"}
    facts = [
        attribute("Helena", "personality", "Personality and voice", "Speech", "Measured, now with plain words", speech,
                  field_id="voice", **target),
        attribute("Helena", "personality", "Personality and voice", "Speech", "Measured", conflicting_speech,
                  field_id="voice", **target),
        attribute("Helena", "appearance", "Face and hair", "Eye color", "Blue", eyes, **target),
    ]
    record = analyze(port, provider, workspace, chapter, facts)
    assert record["known_lore_facts"] == 1
    group, = record["suggestions"]
    voice_conflict, eye_conflict = group["facts"]
    assert voice_conflict["classification"] == eye_conflict["classification"] == "conflict"
    assert voice_conflict["existing_value"] == "Measured, now with plain words"
    comparison = json.loads(provider.requests[-1].payload()["messages"][2]["content"])["story_bible"]
    row = next(item for item in comparison if item["entry_id"] == target["entry_id"])
    assert next(field for field in row["profile_fields"] if field["id"] == "voice")["value"] == "Measured, now with plain words"

    detail_route = f"/api/character-profile/{HELENA}?chapter_id={chapter}"
    details = request(port, detail_route, headers=HEADERS)[1]
    assert details["chapter_profile_review"]["stale"] is False
    update_metadata(workspace, HELENA, aliases=["High Priestess", "Archivist"])
    assert request(port, detail_route, headers=HEADERS)[1]["chapter_profile_review"]["stale"] is True
    old_edit = {"path": HELENA, "sha256": details["sha256"], "chapter_id": chapter, "profile": details["profile"]}
    assert request(port, "/api/character-profile", old_edit, method="PUT", headers=HEADERS)[0] == 422
    old_edit["chapter_review_sha256"] = record["summary"]["sha256"]
    assert request(port, "/api/character-profile", old_edit, method="PUT", headers=HEADERS)[0] == 409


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
