import base64
from pathlib import Path

import pytest
from http.client import HTTPConnection

from test_api import api, request

from app import bible_import
from app.bible_import import CommitRequest, ImportRequest, Part
from app.context import build_context
from app.metadata import WorkspaceError
from app.workspace import Workspace

PAIGE = b"\xef\xbb\xbf# Characters\r\n## Ma\xc3\xabra (Warden)\r\n### Appearance\r\nAdult tailoring note: private fitting requested.\r\n## Ma\xc3\xabra (Warden)\r\nCarries a key.\r\n# Unknown heading\r\nPreserve this.\r\n"
WORKING = "# Characters\n## Maûra (Warden)\nCarries a bell.\n"


def upload(data, name="original.md", **options):
    return {"name": name, "encoded": base64.b64encode(data).decode("ascii"), **options}


def plan(root, label, sources, assign=True):
    work = Workspace(root)
    request = ImportRequest(label=label, sources=sources)
    preview, _ = bible_import.preview_import(work, request)
    parts = []
    for row in preview["parts"]:
        part = {key: row[key] for key in Part.model_fields}
        if assign and part["category"] == "character":
            part["action"] = "separate"
        parts.append(part)
    request = ImportRequest(label=label, sources=sources, parts=parts)
    preview, _ = bible_import.preview_import(work, request)
    return CommitRequest(**request.model_dump(), confirmation=preview["confirmation"])


def fixture_import(root, label="paige", sources=None):
    options = plan(root, label, sources or [upload(PAIGE)])
    return bible_import.commit_import(Workspace(root), options), options


def context(root, *paths):
    return build_context(root, "lantern", model="fake", draft_mode="quick", instruction="Open the gate.",
                         context_paths=list(paths))["request_preview"]["messages"]


def test_archive_resumes_without_replacing_saved_entries(workspace, monkeypatch):
    options = plan(workspace, "paige", [upload(PAIGE), upload(b"Caf\xe9\r\n", "memo.txt", encoding="windows-1252"),
                                      upload(b"\x00\xff", "unknown.bin", preserve_raw=True)])
    original_entry = workspace / "bible/characters/mira.md"
    saved = original_entry.read_bytes()
    real_save = bible_import._save

    def fail_publish(path, data):
        if path.name == "manifest.json":
            raise OSError("simulated interruption")
        real_save(path, data)

    with monkeypatch.context() as patch:
        patch.setattr(bible_import, "_save", fail_publish)
        with pytest.raises(OSError, match="interruption"):
            bible_import.commit_import(Workspace(workspace), options)
    status = bible_import.snapshots(Workspace(workspace))
    assert not status["snapshots"] and len(status["pending"]) == 1
    assert not any("import-" in path for path in Workspace(workspace).document_paths())
    assert original_entry.read_bytes() == saved

    manifest = bible_import.resume_import(Workspace(workspace), status["pending"][0])
    again = bible_import.commit_import(Workspace(workspace), options)
    assert manifest == again and original_entry.read_bytes() == saved
    book = Workspace(workspace)
    assert [bible_import.original_bytes(book, manifest, index) for index in range(3)] == [
        PAIGE, b"Caf\xe9\r\n", b"\x00\xff"]
    assert [bible_import.original_text(book, manifest, index) for index in (1, 2)] == ["Café\r\n", None]
    paths = [part["path"] for part in manifest["parts"] if "path" in part]
    assert len(paths) == 2
    assert "### Appearance\r\nAdult tailoring note" in book.read(paths[0]).body
    text = bible_import.original_text(book, manifest, 0)
    assert "".join(text[part["start"]:part["end"]] for part in manifest["parts"] if part["source"] == 0) == text
    with pytest.raises(WorkspaceError, match="status must be canon"):
        context(workspace, paths[0])
    with pytest.raises(WorkspaceError):
        book.author_document(".novela-sources/manifest.md")


def test_reconcile_review_and_transfer_remain_explicit(workspace, api, monkeypatch):
    port, provider = api
    calls = []

    def offline(*_args, **_kwargs):
        calls.append("provider")
        raise AssertionError("Import must stay offline")

    monkeypatch.setattr(provider, "list_models", offline)
    monkeypatch.setattr(provider, "stream_completion", offline)
    assert request(port, "/api/workspaces", {"workspace_id": "1"})[0] == 200
    headers = {"x-novela-workspace": "1"}
    first, options = fixture_import(workspace)
    status, body, _ = request(port, "/api/bible-import/commit", options.model_dump(), headers=headers)
    assert status == 200 and body["id"] == first["id"]
    second, _ = fixture_import(workspace, "working", [{"name": "Reference", "pasted": WORKING}])
    third, _ = fixture_import(workspace, "paige", [upload(PAIGE.replace(b"key", b"map"))])
    first_path = next(part["path"] for part in first["parts"] if "path" in part)
    second_path = next(part["path"] for part in second["parts"] if "path" in part)

    def authority(operation, data):
        project_hash = Workspace(workspace).project.sha256
        status, body, _ = request(port, "/api/bible-import/" + operation, data | {"project_sha256": project_hash},
                                  headers=headers)
        assert status == 200, body

    def approve(path):
        book = Workspace(workspace)
        return request(port, "/api/bible-import/approve", {
            "project_sha256": book.project.sha256, "entries": [{"path": path, "sha256": book.read(path).sha256}],
        }, headers=headers)[0]

    authority("baseline", {"baseline": first["id"], "confirmed": True})
    assert approve(second_path) == 422
    assert approve(first_path) == 200
    assert "Adult tailoring" in str(context(workspace, first_path))
    status, body, _ = request(port, "/api/bible-import/compare/" + second["id"], headers=headers)
    assert status == 200 and body["rows"][0]["state"] == "uncertain"
    conn = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request("GET", f"/api/bible-import/original/{first['id']}/0?download=true", headers=headers)
        assert conn.getresponse().read() == PAIGE
    finally:
        conn.close()
    assert request(port, "/api/bible/" + first_path, headers=headers)[1]["source"]["snapshot"] == first["id"]
    authority("baseline", {"baseline": third["id"], "confirmed": True})
    with pytest.raises(WorkspaceError, match="selected Paige baseline"):
        context(workspace, first_path)
    authority("transfer", {"baseline": third["id"], "confirmed": True})
    with pytest.raises(WorkspaceError, match="selected Paige baseline"):
        context(workspace, first_path)
    assert Workspace(workspace).read(second_path).metadata["status"] == "draft"
    assert approve(second_path) == 200
    assert "Carries a bell" in str(context(workspace, second_path))
    assert "Carries a bell" not in str(context(workspace))
    assert calls == []


def test_preview_binding_and_legacy_encoding(workspace):
    info, _ = bible_import.preview_import(Workspace(workspace),
        ImportRequest(label="other", sources=[upload(b"Caf\xe9", "memo.txt")]))
    assert info["sources"][0]["windows_sample"] == "Café"
    assert "Decoding failed" in info["sources"][0]["issue"]
    options = plan(workspace, "paige", [upload(PAIGE)])
    book = Workspace(workspace)
    book.update_project({"title": "New project title"})
    with pytest.raises(WorkspaceError, match="preview changed"):
        bible_import.commit_import(Workspace(workspace), options)
    assert not (Path(workspace) / ".novela-sources").exists()


def test_interrupted_import_can_roll_back_and_retry_against_new_project(workspace, monkeypatch):
    options = plan(workspace, "paige", [upload(PAIGE)])
    real_save = bible_import._save

    def interrupted(path, data):
        if path.name == "manifest.json":
            raise OSError("simulated interruption")
        real_save(path, data)

    with monkeypatch.context() as patch:
        patch.setattr(bible_import, "_save", interrupted)
        with pytest.raises(OSError):
            bible_import.commit_import(Workspace(workspace), options)
    work = Workspace(workspace)
    snapshot, = bible_import.snapshots(work)["pending"]
    work.update_project({"title": "Updated title"})
    work = Workspace(workspace)
    with pytest.raises(WorkspaceError, match="Project metadata changed"):
        bible_import.resume_import(work, snapshot)
    bible_import.rollback_import(work, snapshot)
    assert bible_import.snapshots(work)["pending"] == []
    assert bible_import.source_file(work, snapshot, "original-0.bin").read_bytes() == PAIGE
    manifest, _ = fixture_import(workspace)
    assert manifest["id"] == snapshot
    assert len([path for path in work.document_paths() if "import-" in path]) == 2


def test_heading_split_keeps_title_punctuation_and_leaves_contents_unassigned(workspace):
    source = {"name": "Pasted", "pasted": "# Characters\n## Contents\n1. Captain C#\n## Captain C#\n### Personality\nDry wit.\n"}
    preview, _ = bible_import.preview_import(Workspace(workspace), ImportRequest(label="other", sources=[source]))
    characters = [row for row in preview["parts"] if row["category"] == "character"]
    assert [row["title"] for row in characters] == ["Captain C#"]
    assert "### Personality" in characters[0]["text"]
