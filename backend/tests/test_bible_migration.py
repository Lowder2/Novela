import pytest

from app import bible_import as archive
from app import bible_migration as migration
from app import migration_review as drafts
from app.character_history import read_history
from app.character_profiles import EditProfile, ProfileChoice, profile_values_at, read_profile, save_profile
from app.context import build_context
from app.generation import DraftGeneration, GenerationError
from app.metadata import WorkspaceError
from app.migration_findings import parse_findings
from app.providers import CompletionResult, ModelInfo, ProviderError, TextDelta, TokenUsage
from app.settings import CompletionLimits
from app.workspace import Workspace
from test_api import api, request, stream_events
from test_bible_import import upload
from test_character_profiles import MIRA, profile_options
from test_generation import MODEL, MockVenice


def finish(text, *, status="completed"):
    return [TextDelta(text), CompletionResult(status, MODEL, MODEL, "stop", TokenUsage(110, 30), None, None)]


def packet(title, category, quote, *details, source="S1", match=None):
    entry = f"## Entry: {title}\n- Source: {source}\n- **Category:** {category}\n- Evidence: {quote}"
    if match:
        entry += f"\n- Match: {match}"
    return entry + "\n" + "\n".join(
        f"### {kind}: {label}\n- Value: {value}\n- Evidence: {evidence}\n- Assessment: {state}"
        for kind, label, value, evidence, state in details
    )


def configure(workspace):
    provider = MockVenice()
    provider.catalog = [ModelInfo(MODEL, context_capacity=32000,
                                  pricing_usd_per_million={"input": 1, "output": 2})]
    service = DraftGeneration(workspace, provider, CompletionLimits(True, 1500))
    service.refresh_models()
    return service, provider


def approve(service, provider, session, response, batch=0):
    provider.events = response
    preview = service.bible_migration.prepare(migration.BatchRequest(session=session, batch=batch, model=MODEL))
    result = list(service.bible_migration.stream(preview["approval_id"]))[-1][1]
    assert provider.requests[-1].payload() == preview["request_preview"]
    assert preview["request_preview"]["venice_parameters"]["include_venice_system_prompt"] is False
    assert "response_format" not in preview["request_preview"]
    return result, preview


def select(entry, detail, **options):
    return {"id": next(item["id"] for item in entry["details"] if item["label"] == detail), **options}


def test_single_character_review_uses_source_spans_and_dated_schema(workspace):
    work = Workspace(workspace)
    text = ("# Solenne\r\nSolenne is called Northwind.\r\nSolenne has two silver scales along her tail.\r\n"
            "Solenne is patient with apprentices.\r\nSolenne wears a slate coat at the gate.\r\n"
            "Solenne carries a brass survey tool at the gate.\r\nSolenne is Mira's apprentice at the gate.\r\n"
            "Solenne memorized the lighthouse signals.\r\n")
    raw = b"\xef\xbb\xbf" + text.encode()
    options = archive.ImportRequest(label="other", sources=[upload(raw)])
    session = migration.start(work, options)["session"]
    assert not archive.snapshots(work)["snapshots"]
    original = (workspace / MIRA).read_bytes()
    response = packet("Solenne", "character", "Solenne is called Northwind.",
                      ("Alias", "Northwind", "Northwind", "Solenne is called Northwind.", "new"),
                      ("Appearance", "Tail scales", "two silver scales", "Solenne has two silver scales along her tail.", "new"),
                      ("Personality", "Teaching", "patient with apprentices", "Solenne is patient with apprentices.", "new"),
                      ("Clothing", "Gate clothing", "a slate coat", "Solenne wears a slate coat at the gate.", "new"),
                      ("Equipment", "Survey tools", "a brass survey tool", "Solenne carries a brass survey tool at the gate.", "new"),
                      ("Relationship", "Apprenticeship", "Mira's apprentice", "Solenne is Mira's apprentice at the gate.", "new"),
                      ("Note", "Training", "memorized the lighthouse signals", "Solenne memorized the lighthouse signals.", "new"))
    service, provider = configure(workspace)
    result, preview = approve(service, provider, session, finish(response))
    assert result["status"] == "completed" and result["estimated_cost_usd"] == pytest.approx(.00017)
    assert preview["max_completion_tokens"] == 1500
    assert migration.raw_response(work, session, result["run_id"])["text"] == response
    assert (workspace / MIRA).read_bytes() == original
    with pytest.raises(GenerationError, match="preview"):
        list(service.bible_migration.stream(preview["approval_id"]))
    current = drafts.review(work, session)
    [entry] = current["entries"]
    other = next(item["id"] for item in current["characters"] if item["title"] == "Mira")
    for detail in entry["details"]:
        for citation in detail["citations"]:
            assert text[citation["start"]:citation["end"]] == citation["quote"]
    choices = [select(entry, "Northwind"), select(entry, "Tail scales", label="Caudal scales"),
               select(entry, "Teaching"), select(entry, "Gate clothing"),
               select(entry, "Survey tools", chapter="arrival", phase="ending"),
               select(entry, "Apprenticeship", chapter="arrival", phase="ending", other=other),
               select(entry, "Training", chapter="arrival")]
    decision = {"id": entry["id"], "title": entry["title"], "details": choices}
    with pytest.raises(WorkspaceError, match="canonical chapter"):
        drafts.commit(work, session, drafts.Commit(confirmation=current["confirmation"], entries=[decision]))
    choices[3].update(chapter="arrival", phase="opening")
    request = drafts.Commit(confirmation=current["confirmation"], entries=[decision])
    manifest = drafts.commit(work, session, request)
    [part] = manifest["parts"]
    doc = Workspace(workspace).read(part["path"])
    assert doc.metadata["status"] == "draft" and doc.metadata["aliases"] == ["Northwind"]
    assert "available_after" not in doc.metadata
    assert [(field.section, field.label, field.value) for field in read_profile(doc).fields] == [
        ("appearance", "Caudal scales", "two silver scales"), ("personality", "Teaching", "patient with apprentices")]
    state = read_history(doc)
    assert {item.kind: item.value for item in state.changes} == {
        "outfit": "a slate coat", "condition": "a brass survey tool", "relationship": "Mira's apprentice"}
    assert state.notes[0].import_evidence["citations"][0]["quote"] == "Solenne memorized the lighthouse signals."
    assert archive.original_bytes(work, manifest, 0) == raw
    assert drafts.commit(Workspace(workspace), session, request) == manifest
    assert migration.start(Workspace(workspace), options)["already_imported"]
    with pytest.raises(WorkspaceError, match="canon"):
        build_context(workspace, "lantern", model=MODEL, draft_mode="quick", instruction="Light the gate.",
                      context_paths=[doc.path])
    approval = dict(path=doc.path, sha256=doc.sha256, available_after=None)
    with pytest.raises(WorkspaceError, match="Explicitly choose"):
        archive.approve(work, archive.ReviewRequest(project_sha256=work.project.sha256, entries=[approval]))
    approval.update(availability_confirmed=True, available_after="lantern")
    archive.approve(work, archive.ReviewRequest(project_sha256=work.project.sha256, entries=[approval]))
    assert Workspace(workspace).read(doc.path).metadata["available_after"] == "lantern"
    field = read_profile(doc).fields[0]
    context = build_context(workspace, "crossing", model=MODEL, draft_mode="quick", instruction="Light the gate.",
                            context_paths=[doc.path], profiles=[ProfileChoice(path=doc.path, fields=[field.id])])
    assert "Caudal scales: two silver scales" in str(context["request_preview"])
    assert len(provider.requests) == 1 and (workspace / MIRA).read_bytes() == original


def test_marked_export_uses_local_boundaries_and_flags_existing_conflict(workspace):
    edit = profile_options(workspace)
    edit["profile"]["changes"] = []
    edit["profile"]["fields"].append({"id": "eyes", "group": "Face", "label": "Eye Colour",
                                      "visibility": "eligible", "value": "Brown"})
    save_profile(Workspace(workspace), EditProfile.model_validate(edit))
    work = Workspace(workspace)
    original = (workspace / MIRA).read_bytes()
    text = ("# Export\n\n## Mira\n**Type:** Character\nMira has green eyes.\nMira has a black braid.\n\n"
            "## Harbor style\nType: Writing Directive\nUse short sentences during a storm.\n")
    options = archive.ImportRequest(label="other", sources=[{"name": "Export", "pasted": text}])
    local, _ = archive.preview_import(work, options)
    assert [(row["title"], row["category"]) for row in local["parts"]] == [
        ("Introduction", None), ("Mira", "character"), ("Harbor style", "directive")]
    state = migration.start(work, options)
    assert [(unit["title"], unit["category"]) for unit in state["batches"][0]["units"]] == [
        ("", None), ("Mira", "character"), ("Harbor style", "directive")]
    session = state["session"]
    response = packet("Mira", "lore", "Mira has green eyes.",
                      ("Appearance", "Eyes", "green", "Mira has green eyes.", "new"),
                      ("Appearance", "Hairstyle", "black braid", "Mira has a black braid.", "new"), source="S2")
    response += "\n" + packet("Harbor style", "lore", "Use short sentences during a storm.",
                              ("Content", "Storm pacing", "Use short sentences during a storm.",
                               "Use short sentences during a storm.", "new"), source="S3")
    service, provider = configure(workspace)
    result, preview = approve(service, provider, session, finish(response))
    assert result["status"] == "completed"
    assert '"Brown"' in preview["request_preview"]["messages"][1]["content"]
    assert "Family secret" not in str(preview["request_preview"])
    current = drafts.review(work, session)
    mira, directive = current["entries"]
    assert mira["targets"][0]["path"] == MIRA
    assert {item["label"]: item["state"] for item in mira["details"]} == {"Eyes": "conflict", "Hairstyle": "established"}
    choice = {"id": mira["id"], "title": mira["title"], "target": mira["targets"][0]["id"],
              "details": [select(mira, "Eyes")]}
    rule = {"id": directive["id"], "title": directive["title"], "details": [select(directive, "Storm pacing")]}
    with pytest.raises(WorkspaceError, match="conflicting detail"):
        drafts.commit(work, session, drafts.Commit(confirmation=current["confirmation"], entries=[choice, rule]))
    choice["details"][0]["confirm_conflict"] = True
    manifest = drafts.commit(work, session, drafts.Commit(confirmation=current["confirmation"], entries=[choice, rule]))
    assert manifest["parts"][0]["action"] == "update" and "path" not in manifest["parts"][0]
    assert manifest["parts"][1]["path"].startswith("directives/")
    assert (workspace / MIRA).read_bytes() == original
    with pytest.raises(WorkspaceError, match="conflicting changes"):
        drafts.apply_update(work, manifest["id"], 0, drafts.ApplyUpdate(availability="arrival"))
    apply = drafts.ApplyUpdate(availability="arrival", approve_conflicts=True)
    assert drafts.apply_update(work, manifest["id"], 0, apply)["applied"]
    assert drafts.apply_update(Workspace(workspace), manifest["id"], 0, apply)["applied"]
    updated = Workspace(workspace)
    profile = read_profile(updated.read(MIRA))
    eyes = next(field for field in profile.fields if field.id == "eyes")
    assert eyes.value == "Brown" and eyes.visibility == "eligible"
    assert profile_values_at(updated, profile, -1)["eyes"] == "Brown"
    assert profile_values_at(updated, profile, 1)["eyes"] == "green"
    assert archive.snapshots(updated)["snapshots"][0]["parts"][0]["update_status"] == "applied"


def test_partial_batches_retry_only_incomplete_and_consolidate_identity(workspace):
    work = Workspace(workspace)
    text = "Solenne is Northwind.\nNorthwind is patient."
    options = archive.ImportRequest(label="other", sources=[
        {"name": "One", "pasted": text + "\n" + "a" * 5900},
        {"name": "Two", "pasted": "Northwind has silver eyes.\n" + "b" * 5900},
    ])
    plan = migration.start(work, options)
    assert len(plan["batches"]) == 2
    service, provider = configure(workspace)
    first = packet("Solenne", "character", "Solenne is Northwind.",
                   ("Alias", "Northwind", "Northwind", "Solenne is Northwind.", "new"),
                   ("Personality", "Disposition", "patient", "Northwind is patient.", "new"))
    second = packet("Northwind", "character", "Northwind has silver eyes.",
                    ("Appearance", "Eyes", "silver", "Northwind has silver eyes.", "new"), source="S2")
    approve(service, provider, plan["session"], finish(first))
    broken = second + "\n### Appearance: Age\n- Value: 18\n- Evidence: Northwind has silver eyes."
    result, _ = approve(service, provider, plan["session"], [TextDelta(broken), ProviderError("Interrupted")], batch=1)
    assert result["status"] == "partial" and result["rejected_findings"] == 1
    assert migration.raw_response(work, plan["session"], result["run_id"])["text"] == broken
    assert [batch["status"] for batch in migration.start(work, options)["batches"]] == ["completed", "partial"]
    with pytest.raises(WorkspaceError, match="already completed"):
        service.bible_migration.prepare(migration.BatchRequest(session=plan["session"], batch=0, model=MODEL))
    restarted = DraftGeneration(workspace, provider)
    restarted.refresh_models()
    result, _ = approve(restarted, provider, plan["session"], finish(second), batch=1)
    assert result["status"] == "completed" and len(provider.requests) == 3
    [entry] = drafts.review(work, plan["session"])["entries"]
    assert [item["label"] for item in entry["details"]] == ["Northwind", "Disposition", "Eyes"]
    assert next(item for item in entry["details"] if item["label"] == "Eyes")["value"] == "silver"


def test_parser_and_http_gate_preserve_offline_manual_import(workspace, api):
    port, provider = api
    headers = {"x-novela-workspace": "1"}
    base = "/api/bible-import"

    def call(path, data=None):
        return request(port, path, data, headers=headers)

    assert call("/api/workspaces", {"workspace_id": "1"})[0] == 200
    manual = {"label": "other", "sources": [{"name": "Manual", "pasted": "Local writing rules."}]}
    ai = {"label": "other", "sources": [{"name": "AI", "pasted": "Avery has copper spectacles."}]}
    assert call(base + "/preview", manual)[0] == 200
    status, plan, _ = call(base + "/analysis", ai)
    assert status == 200 and provider.catalog_reads == 0 and not provider.requests
    assert call("/api/models/refresh", {})[0] == 200
    options = {"session": plan["session"], "batch": 0, "model": MODEL}
    status, preview, _ = call(base + "/analysis/preview", options)
    assert status == 200 and not provider.requests
    provider.events = finish("This response has no structured findings.")
    status, body, _ = call(base + "/analysis/run", {"approval_id": preview["approval_id"]})
    assert status == 200 and stream_events(body)[-1][1]["status"] == "failed"
    run_id = stream_events(body)[-1][1]["run_id"]
    assert call("/api/generations/" + run_id)[0] == 404
    assert call("/api/generations/" + run_id + "/reject", {})[0] == 404
    assert call(base + "/analysis/" + plan["session"] + "/review")[1]["entries"] == []
    assert len(provider.requests) == 1
    malformed = "## Entry: Avery\n- Category: character\n- Evidence: A made-up line."
    assert parse_findings(malformed, [{"id": "S1", "source": 0, "text": ai["sources"][0]["pasted"]}], set()) == ([], 1)


def test_migration_preserves_markdown_in_exact_citations_and_rejects_inside_word_matches():
    quote = "Solenne is tired and holds **tide glass**"
    units = [{"id": "S1", "source": 0, "start": 5, "text": quote}]
    response = packet("Solenne", "character", quote,
                      ("Equipment", "Tool", "tide glass", quote, "new"),
                      ("Appearance", "Color", "red", quote, "new"))
    [entry], rejected = parse_findings(response, units, set())
    assert rejected == 1
    assert entry["evidence"] == {"source": 0, "start": 5, "end": 5 + len(quote), "quote": quote}
    [detail] = entry["details"]
    assert detail["value"] == "tide glass" and detail["evidence"] == entry["evidence"]


def test_migration_accepts_wrapped_quotes_and_values():
    quote = "Solenne's **tide glass** glows."
    units = [{"id": "S1", "source": 0, "start": 0, "text": quote}]
    response = packet("Solenne", "character", f'> "{quote}"',
                      ("Equipment", "Tool", "_tide glass_", f'**{quote}**', "new"))
    [entry], rejected = parse_findings(response, units, set())
    assert rejected == 0
    assert entry["details"][0]["evidence"]["quote"] == quote
    assert entry["details"][0]["value"] == "tide glass"


def test_manual_matched_update_stays_archived_until_explicit_replacement(workspace):
    work = Workspace(workspace)
    original = (workspace / MIRA).read_bytes()
    options = archive.ImportRequest(label="other", require_availability=True, sources=[
        {"name": "Mira", "pasted": "# Mira\nType: Character\nMira is learning to sail.\n"},
    ])
    preview, _ = archive.preview_import(work, options)
    [row] = preview["parts"]
    part = archive.Part.model_validate({key: row[key] for key in archive.Part.model_fields})
    part.action = "update"
    part.existing_path = MIRA
    part.merged_body = "Mira is learning to sail.\n"
    options.parts = [part]
    preview, _ = archive.preview_import(work, options)
    manifest = archive.commit_import(work, archive.CommitRequest(**options.model_dump(), confirmation=preview["confirmation"]))
    assert manifest["parts"][0]["existing_path"] == MIRA and "path" not in manifest["parts"][0]
    assert (workspace / MIRA).read_bytes() == original
    assert archive.source_file(work, manifest["id"], "comparison-0.bin").read_bytes() == original
    selected = drafts.ApplyUpdate(availability="*", approve_conflicts=True, replacement_body=part.merged_body)
    drafts.apply_update(Workspace(workspace), manifest["id"], 0, selected)
    assert Workspace(workspace).read(MIRA).body == part.merged_body


def test_preview_rejects_changed_saved_comparison_before_provider_call(workspace):
    work = Workspace(workspace)
    session = migration.start(work, archive.ImportRequest(label="other", sources=[
        {"name": "Mira", "pasted": "Mira has hazel eyes."},
    ]))["session"]
    service, provider = configure(workspace)
    preview = service.bible_migration.prepare(migration.BatchRequest(session=session, batch=0, model=MODEL))
    path = workspace / MIRA
    path.write_bytes(path.read_bytes() + b"\nAnother local reference.\n")
    with pytest.raises(GenerationError, match="comparison changed"):
        list(service.bible_migration.stream(preview["approval_id"]))
    assert not provider.requests and migration.analysis_status(work, session)["batches"][0]["status"] == "pending"
