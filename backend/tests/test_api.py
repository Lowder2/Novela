import json
import shutil
import socket
from http.client import HTTPConnection
from threading import Event, Thread
from time import monotonic, sleep

import pytest

from conftest import update_metadata
from test_generation import CHAPTER, MODEL, MockVenice

pytest.importorskip("fastapi")
uvicorn = pytest.importorskip("uvicorn")

from app.main import create_app
from app.providers import CompletionResult, TextDelta
from app.workspace import Workspace


@pytest.fixture
def api(workspace, tmp_path):
    second = tmp_path / "other-novel"
    shutil.copytree(workspace, second)
    update_metadata(second, "project.md", id="other", title="Other Harbor")
    provider = MockVenice()
    app = create_app([workspace, second], provider=provider)
    server = uvicorn.Server(uvicorn.Config(app, log_level="error", ws="none"))
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = monotonic() + 5
            while not server.started and thread.is_alive() and monotonic() < deadline:
                sleep(0.01)
            assert server.started
            yield port, provider
        finally:
            server.should_exit = True
            thread.join(5)
            assert not thread.is_alive()


def request(port, path, data=None, *, method=None, headers=None):
    headers = dict(headers or {})
    if data is not None:
        headers.setdefault("Content-Type", "application/json")
    connection = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request(method or ("GET" if data is None else "POST"), path,
                           body=json.dumps(data) if data is not None else None, headers=headers)
        response = connection.getresponse()
        content = response.read().decode("utf-8")
        if response.headers.get_content_type() == "application/json":
            content = json.loads(content)
        return response.status, content, response.headers
    finally:
        connection.close()


def preview(port):
    status, body, _ = request(port, "/api/context/preview", {"chapter_id": CHAPTER, "model": MODEL})
    assert status == 200
    return body


def stream_events(body):
    events = []
    for event in body.strip().split("\n\n"):
        name, data = event.split("\n", 1)
        events.append((name.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    return events


def generate(port):
    draft = preview(port)
    status, body, headers = request(port, "/api/generations", {"approval_id": draft["approval_id"]})
    assert status == 200
    assert headers.get_content_type() == "text/event-stream"
    events = stream_events(body)
    assert [kind for kind, _ in events] == ["start", "delta", "delta", "done"]
    assert events[0][1]["run_id"] == events[-1][1]["run_id"]
    return events[-1][1]["run_id"], draft["request_preview"]


def test_save_chapter_preserves_other_metadata_and_updates_preview(api, workspace):
    port, provider = api
    request(port, "/api/workspaces", {"workspace_id": "1"})
    path = f"/api/chapters/{CHAPTER}"
    headers = {"X-Novela-Workspace": "1"}
    manuscript = workspace / "chapters" / CHAPTER / "manuscript.md"
    manuscript.write_bytes(
        b"\xef\xbb\xbf---\r\nid: lantern\r\ntitle: A Lantern\r\nstatus: draft\r\ncanon_status: canonical\r\n"
        b"context:\r\n- bible/locations/harbor.md\r\n# Author metadata\r\ncustom: {edition: 2}\r\n---\r\nOriginal.\r\n"
    )
    original = manuscript.read_bytes()
    first = request(port, path)[1]["manuscript"]
    old_preview = preview(port)
    prose_edit = {"sha256": first["sha256"], "body": "Mira saw a light.\r\n"}
    assert request(port, path, prose_edit, method="PUT")[0] == 409
    assert request(port, path, prose_edit, method="PUT", headers={**headers, "Origin": "http://elsewhere.local"})[0] == 403
    assert request(port, path, prose_edit, method="PUT", headers={**headers, "Content-Type": "text/plain"})[0] == 415
    status, saved, _ = request(port, path, prose_edit, method="PUT", headers=headers)
    assert status == 200
    assert manuscript.read_bytes() == original.replace(b"Original.\r\n", b"Mira saw a light.\r\n")

    edit = {"sha256": saved["manuscript"]["sha256"], "context": ["bible/characters/mira.md", "bible/locations/harbor.md"]}
    status, saved, _ = request(port, path, edit, method="PUT", headers=headers)
    assert status == 200
    assert saved["manuscript"]["metadata"] == {**first["metadata"], "context": edit["context"]}
    assert manuscript.read_bytes() == original.replace(
        b"- bible/locations/harbor.md", b"  [bible/characters/mira.md, bible/locations/harbor.md]",
    ).replace(b"Original.\r\n", b"Mira saw a light.\r\n")
    assert request(port, path, edit, method="PUT", headers=headers)[0] == 409
    status, stream, _ = request(port, "/api/generations", {"approval_id": old_preview["approval_id"]})
    assert status == 200 and stream_events(stream)[0][0] == "error"
    assert [source["path"] for source in preview(port)["manifest"] if source["section"] == "references"] == edit["context"]
    assert not provider.requests
    edit = {"sha256": saved["manuscript"]["sha256"], "context": [], "body": ""}
    status, cleared, _ = request(port, path, edit, method="PUT", headers=headers)
    assert status == 200
    assert cleared["manuscript"]["metadata"]["context"] == []
    assert cleared["manuscript"]["body"] == ""
    assert b"# Author metadata\r\ncustom: {edition: 2}\r\n" in manuscript.read_bytes()


@pytest.mark.parametrize("context", [["../outside.md"], ["bible/lore/later-discovery.md"], ["bible/missing.md"]])
def test_save_chapter_rejects_invalid_context_without_partial_write(api, workspace, context):
    port, _ = api
    request(port, "/api/workspaces", {"workspace_id": "1"})
    path = f"/api/chapters/{CHAPTER}"
    manuscript = workspace / "chapters" / CHAPTER / "manuscript.md"
    original = manuscript.read_bytes()
    chapter = request(port, path)[1]["manuscript"]
    edit = {"sha256": chapter["sha256"], "body": "New prose.", "context": context}
    assert request(port, path, edit, method="PUT", headers={"X-Novela-Workspace": "1"})[0] == 422
    assert manuscript.read_bytes() == original


def test_save_chapter_rejects_locked_and_stale_workspace(api, workspace):
    port, _ = api
    request(port, "/api/workspaces", {"workspace_id": "1"})
    path = f"/api/chapters/{CHAPTER}"
    relative = f"chapters/{CHAPTER}/manuscript.md"
    update_metadata(workspace, relative, status=" Locked ")
    base = request(port, path)[1]["manuscript"]
    headers = {"X-Novela-Workspace": "1"}
    edit = {"sha256": base["sha256"], "body": "New prose."}
    status, error, _ = request(port, path, edit, method="PUT", headers=headers)
    assert status == 409 and "locked" in error["detail"]
    request(port, "/api/workspaces", {"workspace_id": "2"})
    status, error, _ = request(port, path, edit, method="PUT", headers=headers)
    assert status == 409 and "workspace changed" in error["detail"]
    assert request(port, path)[1]["manuscript"]["body"] != edit["body"]


def test_workspace_to_accepted_draft_through_http(api, workspace):
    port, provider = api
    assert request(port, "/api/project")[0] == 409
    status, listing, headers = request(port, "/api/workspaces")
    assert status == 200
    assert listing == {
        "active_workspace_id": None,
        "can_create": False,
        "workspaces": [{"id": "1", "name": "novel"}, {"id": "2", "name": "other-novel"}],
    }
    assert headers["Cache-Control"] == "no-store"
    assert request(port, "/api/workspaces", {"workspace_id": "1"})[0] == 200
    assert request(port, "/api/project")[1]["chapters"][1]["id"] == CHAPTER
    assert request(port, f"/api/chapters/{CHAPTER}")[1]["outline"]["metadata"]["status"] == "approved"
    assert request(port, "/api/models/refresh", {})[1]["models"][0]["id"] == MODEL
    manuscript = workspace / "chapters" / CHAPTER / "manuscript.md"
    original = manuscript.read_bytes()
    run_id, expected_payload = generate(port)
    assert provider.requests[0].payload() == expected_payload
    assert manuscript.read_bytes() == original
    status, review, _ = request(port, f"/api/generations/{run_id}")
    assert status == 200
    assert review["result"]["status"] == "completed"
    assert review["candidate"] == "A lantern swung.\nMira followed its light.\n"
    assert request(port, f"/api/generations/{run_id}/accept", {})[0] == 200
    after = request(port, f"/api/chapters/{CHAPTER}")[1]["manuscript"]
    assert after["body"] == review["candidate"]
    assert after["metadata"]["canon_status"] == "canonical"
    assert (workspace / "runs" / run_id / "previous.md").read_bytes() == original
    original_chapter_body = b"<!-- Empty author manuscript:"
    assert manuscript.read_bytes().startswith(original.split(original_chapter_body)[0].rstrip(b"\r\n"))
    assert request(port, f"/api/generations/{run_id}/accept", {})[0] == 409
    assert request(port, "/api/workspaces", {"workspace_id": "2"})[0] == 200
    assert request(port, "/api/project")[1]["id"] == "other"
    assert request(port, f"/api/generations/{run_id}")[0] == 404
    assert request(port, f"/api/generations/{run_id}/accept", {})[0] == 404
    copied_run = workspace.parent / "other-novel" / "runs" / run_id
    shutil.copytree(workspace / "runs" / run_id, copied_run)
    status, error, _ = request(port, f"/api/generations/{run_id}/accept", {})
    assert status == 409 and "Project metadata changed" in error["detail"]


@pytest.mark.parametrize(("change", "reason"), [("lock", "locked"), ("edit", "changed")])
def test_accept_rejects_locked_and_stale_manuscripts(api, workspace, change, reason):
    port, _ = api
    request(port, "/api/workspaces", {"workspace_id": "1"})
    run_id, _ = generate(port)
    path = workspace / "chapters" / CHAPTER / "manuscript.md"
    if change == "lock":
        update_metadata(workspace, f"chapters/{CHAPTER}/manuscript.md", status="locked")
    else:
        path.write_bytes(path.read_bytes() + b"\nAn author edit.\n")
    original = path.read_bytes()
    status, response, _ = request(port, f"/api/generations/{run_id}/accept", {})
    assert status == 409 and reason in response["detail"]
    assert path.read_bytes() == original
    assert not (workspace / "runs" / run_id / "previous.md").exists()


def test_scoped_requests_reject_stale_workspace_selection(api):
    port, _ = api
    assert request(port, "/api/workspaces", {"workspace_id": "1"})[0] == 200
    headers = {"X-Novela-Workspace": "1"}
    assert request(port, "/api/project", headers=headers)[0] == 200
    draft = preview(port)
    assert request(port, "/api/workspaces", {"workspace_id": "2"})[0] == 200
    for path, body in (
        ("/api/project", None),
        (f"/api/chapters/{CHAPTER}", None),
        ("/api/models/refresh", {}),
        ("/api/context/preview", {"chapter_id": CHAPTER, "model": MODEL}),
        ("/api/generations", {"approval_id": draft["approval_id"]}),
        ("/api/generations/unused", None),
        ("/api/generations/unused/accept", {}),
    ):
        status, result, _ = request(port, path, body, headers=headers)
        assert status == 409
        assert "active workspace changed" in result["detail"]


def test_api_rejects_unconfigured_roots_cross_origin_and_non_json(api):
    port, provider = api
    status, _, _ = request(port, "/api/workspaces", headers={"Host": "untrusted.invalid"})
    assert status == 400
    assert request(port, "/api/workspaces", {"workspace_id": "1"},
                   headers={"Origin": "http://untrusted.invalid"})[0] == 403
    assert request(port, "/api/workspaces", {"workspace_id": "1"},
                   headers={"Content-Type": "text/plain"})[0] == 415
    assert request(port, "/api/workspaces", {"workspace_id": "unexpected-location"})[0] == 404
    assert request(port, "/api/workspaces", {"workspace_id": "1"},
                   headers={"Origin": f"http://127.0.0.1:{port}"})[0] == 200
    approval = preview(port)["approval_id"]
    assert request(port, "/api/workspaces", {"workspace_id": "2"})[0] == 200
    _, body, _ = request(port, "/api/generations", {"approval_id": approval})
    assert stream_events(body)[0][0] == "error"
    assert provider.requests == []
    assert provider.catalog_reads == 0


def test_generation_sends_deltas_before_finishing_and_blocks_switch(api, monkeypatch):
    port, provider = api
    allow_finish = Event()

    def stream(_request):
        yield TextDelta("The harbor.")
        assert allow_finish.wait(5)
        yield CompletionResult("incomplete", MODEL, MODEL, "length", None, None, None)

    monkeypatch.setattr(provider, "stream_completion", stream)
    request(port, "/api/workspaces", {"workspace_id": "1"})
    approval = preview(port)["approval_id"]
    connection = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request("POST", "/api/generations", json.dumps({"approval_id": approval}),
                           headers={"Content-Type": "application/json"})
        response = connection.getresponse()
        assert response.readline() == b"event: start\n"
        run_id = json.loads(response.readline().removeprefix(b"data: "))["run_id"]
        assert response.readline() == b"\n"
        assert response.readline() == b"event: delta\n"
        assert json.loads(response.readline().removeprefix(b"data: "))["text"] == "The harbor."
        assert request(port, "/api/workspaces", {"workspace_id": "2"})[0] == 409
        assert request(port, f"/api/generations/{run_id}")[1]["candidate"] == "The harbor."
        allow_finish.set()
        assert stream_events(response.read().decode("utf-8"))[0][1]["status"] == "incomplete"
        assert request(port, f"/api/generations/{run_id}/accept", {})[0] == 409
    finally:
        allow_finish.set()
        connection.close()


def test_workspace_library_and_context_picker(api, workspace):
    port, provider = api
    assert request(port, "/api/workspaces", {"workspace_id": "1"})[0] == 200
    headers = {"X-Novela-Workspace": "1"}
    (workspace / "runs").mkdir()
    (workspace / "runs" / "private.md").write_text("private", encoding="utf-8")
    status, response, _ = request(port, f"/api/documents?chapter_id={CHAPTER}", headers=headers)
    assert status == 200
    entries = {item["path"]: item for item in response["documents"]}
    assert entries["bible/characters/mira.md"]["issue"] is None
    assert "timeline" in entries["bible/lore/later-discovery.md"]["issue"]
    assert not entries[f"chapters/{CHAPTER}/manuscript.md"]["editable"]
    assert "runs/private.md" not in entries

    route = "/api/documents/bible/characters/mira.md"
    status, original, _ = request(port, route, headers=headers)
    assert status == 200
    edit = {"markdown": original["markdown"] + "\nMira checks the tide.\n", "sha256": original["sha256"]}
    assert request(port, route, edit, method="PUT")[0] == 409
    assert request(port, route, edit | {"markdown": "invalid"}, method="PUT", headers=headers)[0] == 422
    assert request(port, route, edit, method="PUT", headers=headers)[0] == 200
    assert request(port, route, edit, method="PUT", headers=headers)[0] == 409
    assert request(port, "/api/documents/runs/private.md", headers=headers)[0] == 422
    assert request(port, "/api/documents/chapters/arrival/outline.md", edit, method="PUT", headers=headers)[0] == 409
    assert "Mira checks the tide." in preview(port)["request_preview"]["messages"][1]["content"]


def test_story_bible_creation_duplicate_review_and_named_context(api, workspace):
    port, provider = api
    assert request(port, "/api/workspaces", {"workspace_id": "1"})[0] == 200
    headers = {"X-Novela-Workspace": "1"}
    listing_url = f"/api/documents?chapter_id={CHAPTER}"
    old_path = "bible/characters/mira.md"
    legacy = workspace / old_path
    legacy.write_text("---\ntitle: # Author label\nstatus: canon\naliases: [Harbor Guide]\n---\nMira watches the water.\n",
                      encoding="utf-8")
    before = legacy.read_bytes()
    listing = request(port, listing_url, headers=headers)[1]["documents"]
    old = next(item["bible"] for item in listing if item["path"] == old_path)
    assert old["title"] == "mira" and old["aliases"] == ["Harbor Guide"] and not old["has_title"]
    assert legacy.read_bytes() == before

    options = {"title": "HARBOR Guide", "category": "character", "body": "Keeps a ledger.", "aliases": ["Wren"]}
    assert request(port, "/api/bible", options)[0] == 409
    status, review, _ = request(port, "/api/bible", options, headers=headers)
    assert status == 200 and [match["path"] for match in review["matches"]] == [old_path]
    assert len(list((workspace / "bible/characters").glob("*.md"))) == 1
    status, created, _ = request(port, "/api/bible", options | {"confirmed_duplicates": [old_path]}, headers=headers)
    assert status == 201
    entry = created["entry"]
    path = entry["path"]
    assert entry["category"] == "character" and entry["status"] == "draft" and path.startswith("bible/characters/")
    assert request(port, f"/api/bible/{path}", headers=headers)[1] == entry

    chapter_url = f"/api/chapters/{CHAPTER}"
    chapter = request(port, chapter_url, headers=headers)[1]["manuscript"]
    attachment = {"sha256": chapter["sha256"], "context": [path]}
    assert request(port, chapter_url, attachment, method="PUT", headers=headers)[0] == 422

    update_metadata(workspace, path, custom={"keep": ["local detail"]})
    route = f"/api/bible/{path}"
    assert request(port, route, {"sha256": entry["sha256"], "status": "canon"}, method="PUT", headers=headers)[0] == 409
    entry = request(port, route, headers=headers)[1]
    status, dated, _ = request(port, route, {"sha256": entry["sha256"], "status": "canon", "available_after": CHAPTER},
                               method="PUT", headers=headers)
    assert status == 200 and dated["available_after"] == CHAPTER
    listing = request(port, listing_url, headers=headers)[1]["documents"]
    assert "not eligible" in next(item["issue"] for item in listing if item["path"] == path)
    assert request(port, chapter_url, attachment, method="PUT", headers=headers)[0] == 422

    status, entry, _ = request(port, route, {"sha256": dated["sha256"], "available_after": "arrival"},
                              method="PUT", headers=headers)
    assert status == 200 and entry["available_after"] == "arrival"
    assert request(port, chapter_url, attachment, method="PUT", headers=headers)[0] == 200
    status, renamed, _ = request(port, route, {"sha256": entry["sha256"], "title": "The Ledger Keeper",
                                             "available_after": None}, method="PUT", headers=headers)
    assert status == 200 and renamed["path"] == path and renamed["available_after"] is None
    assert renamed["aliases"] == ["Wren"] and renamed["body"] == options["body"]
    assert Workspace(workspace).read(path).metadata["custom"] == {"keep": ["local detail"]}
    assert legacy.read_bytes() == before
    result = preview(port)
    assert [source["path"] for source in result["manifest"] if source["section"] == "references"] == [path]
    assert "Keeps a ledger." in result["request_preview"]["messages"][1]["content"]
    assert provider.requests == []

    old_route = f"/api/bible/{old_path}"
    old_entry = request(port, old_route, headers=headers)[1]
    status, named, _ = request(port, old_route, {"sha256": old_entry["sha256"], "title": "Mira Vale"},
                               method="PUT", headers=headers)
    assert status == 200 and named["title"] == "Mira Vale" and named["path"] == old_path
    assert b"# Author label" in legacy.read_bytes()


@pytest.mark.parametrize("invalid", [
    {"category": "../chapters"},
    {"title": "   "},
    {"body": "   "},
    {"available_after": "missing-chapter"},
])
def test_story_bible_rejects_invalid_creation(api, invalid):
    port, _ = api
    assert request(port, "/api/workspaces", {"workspace_id": "1"})[0] == 200
    headers = {"X-Novela-Workspace": "1"}
    options = {"title": "North Gate", "category": "location", "body": "Faces the harbor."}
    assert request(port, "/api/bible", options | invalid, headers=headers)[0] == 422
    assert request(port, "/api/bible/chapters/arrival/notes.md", headers=headers)[0] == 422


def test_author_can_insert_reorder_lock_and_create_documents(api, workspace):
    port, _ = api
    assert request(port, "/api/workspaces", {"workspace_id": "1"})[0] == 200
    headers = {"X-Novela-Workspace": "1"}
    project = request(port, "/api/project", headers=headers)[1]
    insertion = {"title": "The Arrival of Snow", "position": 1, "project_sha256": project["sha256"]}
    status, response, _ = request(port, "/api/chapters", insertion, headers=headers)
    assert status == 201
    new_id = response["chapter_id"]
    assert request(port, "/api/chapters", insertion, headers=headers)[0] == 409
    project = request(port, "/api/project", headers=headers)[1]
    ids = [chapter["id"] for chapter in project["chapters"]]
    assert ids[1] == new_id
    bad_order = {"order": ids[:-1], "project_sha256": project["sha256"]}
    assert request(port, "/api/project/order", bad_order, method="PUT", headers=headers)[0] == 422
    move = {"order": ids[:1] + ids[2:] + [new_id], "project_sha256": project["sha256"]}
    assert request(port, "/api/project/order", move, method="PUT", headers=headers)[0] == 200
    assert request(port, "/api/project/directives", {"paths": [], "project_sha256": project["sha256"]},
                   method="PUT", headers=headers)[0] == 409

    route = f"/api/chapters/{new_id}"
    chapter = request(port, route, headers=headers)[1]
    assert chapter["outline"] is None
    assert not (workspace / "chapters" / new_id / "outline.md").exists()
    raw = (workspace / "chapters" / new_id / "manuscript.md").read_bytes()
    change = {"sha256": chapter["manuscript"]["sha256"], "status": "locked", "body": "Snow fell."}
    status, locked, _ = request(port, route, change, method="PUT", headers=headers)
    assert status == 200
    assert locked["manuscript"]["metadata"]["status"] == "locked"
    snapshots = workspace / "chapters" / new_id / ".novela-revisions"
    assert (snapshots / (change["sha256"] + ".md")).read_bytes() == raw
    unlock = {"sha256": locked["manuscript"]["sha256"], "status": "draft"}
    assert request(port, route, unlock | {"body": "changed"}, method="PUT", headers=headers)[0] == 409
    assert request(port, route, unlock, method="PUT", headers=headers)[0] == 200

    note = {"path": f"chapters/{new_id}/notes.md"}
    assert request(port, "/api/documents", note, headers=headers)[0] == 201
    assert request(port, "/api/documents", note, headers=headers)[0] == 409
    assert request(port, "/api/documents", {"path": "bible/../../escape.md"}, headers=headers)[0] == 422


def test_created_workspaces_are_discovered_on_restart(tmp_path):
    from app.workspace import Workspace, create_workspace
    root = create_workspace(tmp_path.resolve(), "A new novel")
    assert Workspace(root).project.metadata["title"] == "A new novel"
    assert Workspace(root).order == ["ch-001"]
    assert Workspace(root).draft_mode == "quick"
    assert not (root / "chapters" / "ch-001" / "outline.md").exists()
    app = create_app([], workspace_home=tmp_path, provider=MockVenice())
    listing = next(route.endpoint for route in app.routes if route.path == "/api/workspaces" and "GET" in route.methods)
    assert listing()["workspaces"] == [{"id": root.name, "name": "A new novel"}]


def test_quick_draft_preview_budget_and_review_without_outline(api, workspace):
    port, provider = api
    update_metadata(workspace, "project.md", draft_mode="quick", shared_directives=[])
    manuscript = workspace / "chapters" / CHAPTER / "manuscript.md"
    update_metadata(workspace, manuscript.relative_to(workspace).as_posix(), context=[])
    manuscript.with_name("outline.md").unlink()
    original = manuscript.read_bytes()
    assert request(port, "/api/workspaces", {"workspace_id": "1"})[0] == 200
    headers = {"X-Novela-Workspace": "1"}
    assert request(port, "/api/project", headers=headers)[1]["draft_mode"] == "quick"
    path = f"/api/chapters/{CHAPTER}"
    chapter = request(port, path, headers=headers)[1]
    assert chapter["outline"] is None
    route = "/api/context/preview"
    options = {"chapter_id": CHAPTER, "model": MODEL}
    for blank in ({}, {"instruction": " \n "}):
        status, error, _ = request(port, route, options | blank, headers=headers)
        assert status == 422 and "instruction must be nonempty" in error["detail"]
    options["instruction"] = "Mira raises the lantern. The crew sees it and turns toward the harbor."
    status, error, _ = request(port, route, options | {"draft_mode": "structured"}, headers=headers)
    assert status == 422 and "Missing approved outline" in error["detail"]

    status, preview, _ = request(port, route, options | {"context_capacity": 100}, headers=headers)
    assert status == 200 and preview["budget"]["status"] == "exceeded"
    status, error_stream, _ = request(port, "/api/generations", {"approval_id": preview["approval_id"]}, headers=headers)
    assert status == 200 and "event: error" in error_stream and "exceeds the supplied context limit" in error_stream
    status, preview, _ = request(port, route, options, headers=headers)
    assert status == 200 and preview["draft_mode"] == "quick" and preview["manifest"] == []
    assert provider.requests == []
    assert not (workspace / "runs").exists()
    status, error_stream, _ = request(port, "/api/generations", {"approval_id": "unapproved"}, headers=headers)
    assert status == 200 and "event: error" in error_stream and "Approve the current draft preview" in error_stream
    status, body, _ = request(port, "/api/generations", {"approval_id": preview["approval_id"]}, headers=headers)
    assert status == 200
    result = stream_events(body)[-1][1]
    candidate_path = f"/api/generations/{result['run_id']}"
    review = request(port, candidate_path, headers=headers)[1]
    assert review["result"]["draft_mode"] == "quick"
    assert provider.requests[0].payload() == preview["request_preview"]
    assert manuscript.read_bytes() == original

    lock = {"sha256": chapter["manuscript"]["sha256"], "status": "locked"}
    status, locked, _ = request(port, path, lock, method="PUT", headers=headers)
    assert status == 200 and locked["outline"] is None
    assert request(port, candidate_path + "/accept", {}, headers=headers)[0] == 409
    assert request(port, candidate_path, headers=headers)[1]["candidate"] == review["candidate"]
    assert request(port, path, {"sha256": locked["manuscript"]["sha256"], "status": "draft"},
                   method="PUT", headers=headers)[0] == 200
    unlocked = manuscript.read_bytes()
    status, preview, _ = request(port, route, options, headers=headers)
    assert status == 200
    status, body, _ = request(port, "/api/generations", {"approval_id": preview["approval_id"]}, headers=headers)
    assert status == 200
    new_run = stream_events(body)[-1][1]
    assert manuscript.read_bytes() == unlocked
    assert request(port, f"/api/generations/{new_run['run_id']}/accept", {}, headers=headers)[0] == 200
    assert request(port, path, headers=headers)[1]["manuscript"]["body"] == review["candidate"]


def test_legacy_outline_can_be_viewed_and_legacy_requests_keep_approved_constraints(api, workspace):
    port, provider = api
    assert request(port, "/api/workspaces", {"workspace_id": "1"})[0] == 200
    headers = {"X-Novela-Workspace": "1"}
    outline_path = f"chapters/{CHAPTER}/outline.md"
    outline_file = workspace / outline_path
    original = outline_file.read_bytes()
    listing = request(port, f"/api/documents?chapter_id={CHAPTER}", headers=headers)[1]
    assert any(entry["path"] == outline_path and entry["editable"] for entry in listing["documents"])
    document = request(port, f"/api/documents/{outline_path}", headers=headers)[1]
    assert document["markdown"].encode("utf-8") == original

    route = "/api/context/preview"
    options = {"chapter_id": CHAPTER, "model": MODEL, "instruction": "Start at dusk."}
    for compatibility in ({}, {"draft_mode": "structured"}):
        status, preview, _ = request(port, route, options | compatibility, headers=headers)
        assert status == 200 and preview["draft_mode"] == "structured"
        user_message = preview["request_preview"]["messages"][-1]["content"]
        assignment = json.loads(user_message.split("\n\nFinal assignment:\n")[-1])
        assert assignment["scene_outcome"].startswith("Mira and Oren restore the lamp")
        assert "Mira cannot swim." in assignment["fixed_facts"]
        assert any("Legacy Structured Draft" in warning for warning in preview["warnings"])

    status, preview, _ = request(port, route, options | {"draft_mode": "quick"}, headers=headers)
    assert status == 200 and preview["draft_mode"] == "quick"
    assert outline_path not in preview["source_hashes"]
    assert "Mira cannot swim." not in preview["request_preview"]["messages"][-1]["content"]
    assert outline_file.read_bytes() == original
    assert provider.requests == []


def test_invalid_legacy_outline_does_not_block_the_writing_panel(api, workspace):
    port, _ = api
    outline_path = f"chapters/{CHAPTER}/outline.md"
    outline_file = workspace / outline_path
    original = b"---\nstatus: [\n---\nOptional notes.\n"
    outline_file.write_bytes(original)
    assert request(port, "/api/workspaces", {"workspace_id": "1"})[0] == 200
    headers = {"X-Novela-Workspace": "1"}
    chapter_route = f"/api/chapters/{CHAPTER}"
    status, chapter, _ = request(port, chapter_route, headers=headers)
    assert status == 200 and chapter["outline"] is None and outline_path in chapter["outline_issue"]
    edit = {"sha256": chapter["manuscript"]["sha256"], "body": "The lamp came on."}
    status, saved, _ = request(port, chapter_route, edit, method="PUT", headers=headers)
    assert status == 200 and saved["manuscript"]["body"] == edit["body"]

    options = {"chapter_id": CHAPTER, "model": MODEL, "instruction": "Start after the lamp comes on."}
    route = "/api/context/preview"
    assert request(port, route, options, headers=headers)[0] == 422
    assert request(port, route, options | {"draft_mode": "quick"}, headers=headers)[0] == 200
    assert outline_file.read_bytes() == original


def test_missing_outline_can_be_created_for_structured_draft(api, workspace):
    port, _ = api
    (workspace / "chapters" / CHAPTER / "outline.md").unlink()
    assert request(port, "/api/workspaces", {"workspace_id": "1"})[0] == 200
    headers = {"X-Novela-Workspace": "1"}
    options = {"sha256": None, "body": "Mira carries the lantern to the tower.", "status": "approved",
               "scene_outcome": "The lantern is lit.", "fixed_facts": []}
    route = f"/api/chapters/{CHAPTER}/outline"
    assert request(port, route, options, method="PUT", headers=headers)[0] == 200
    assert request(port, route, options, method="PUT", headers=headers)[0] == 409
    status, preview, _ = request(port, "/api/context/preview", {"chapter_id": CHAPTER, "model": MODEL}, headers=headers)
    assert status == 200 and preview["draft_mode"] == "structured"
    assert any(source["section"] == "outline" for source in preview["manifest"])


@pytest.mark.parametrize("operation", ["continue", "revise"])
def test_generation_modes_and_history(api, workspace, operation):
    port, _ = api
    assert request(port, "/api/workspaces", {"workspace_id": "1"})[0] == 200
    headers = {"X-Novela-Workspace": "1"}
    path = f"/api/chapters/{CHAPTER}"
    chapter = request(port, path, headers=headers)[1]["manuscript"]
    body = "First.\r\nSelected prose. Last."
    edit = {"sha256": chapter["sha256"], "body": body}
    status, response, _ = request(port, path, edit, method="PUT", headers=headers)
    assert status == 200
    options = {"chapter_id": CHAPTER, "model": MODEL, "operation": operation,
               "manuscript_sha256": response["manuscript"]["sha256"]}
    if operation == "revise":
        start = body.replace("\r\n", "\n").index("Selected")
        options["selection"] = [start, start + len("Selected prose.")]
    status, proposed, _ = request(port, "/api/context/preview", options, headers=headers)
    assert status == 200, proposed
    assert proposed["operation"] == operation
    assert "Selected prose." in proposed["request_preview"]["messages"][1]["content"]
    status, values, _ = request(port, "/api/generations", {"approval_id": proposed["approval_id"]}, headers=headers)
    assert status == 200
    result = stream_events(values)[-1][1]
    run = f"/api/generations/{result['run_id']}"
    candidate = request(port, run, headers=headers)[1]["candidate"]
    assert request(port, path, headers=headers)[1]["manuscript"]["body"] == body
    assert request(port, run + "/accept", {}, headers=headers)[0] == 200
    expected = body + "\r\n\r\n" + candidate if operation == "continue" else body.replace("Selected prose.", candidate)
    assert request(port, path, headers=headers)[1]["manuscript"]["body"] == expected
    history = request(port, f"/api/generations?chapter_id={CHAPTER}", headers=headers)[1]["runs"]
    assert len(history) == 1 and history[0]["accepted_at"] and history[0]["operation"] == operation


def test_rejected_candidate_is_retained_and_cannot_be_accepted(api):
    port, _ = api
    assert request(port, "/api/workspaces", {"workspace_id": "1"})[0] == 200
    run_id, _ = generate(port)
    run = "/api/generations/" + run_id
    assert request(port, run + "/reject", {})[0] == 200
    assert request(port, run + "/accept", {})[0] == 409
    saved = request(port, run)[1]
    assert saved["candidate"] and saved["result"]["rejected_at"]


def test_outline_edit_validates_approval_and_stale_hash(api):
    port, _ = api
    assert request(port, "/api/workspaces", {"workspace_id": "1"})[0] == 200
    headers = {"X-Novela-Workspace": "1"}
    chapter = request(port, f"/api/chapters/{CHAPTER}", headers=headers)[1]
    route = f"/api/chapters/{CHAPTER}/outline"
    options = {"sha256": chapter["outline"]["sha256"], "status": "approved",
               "body": "Mira checks the western pier.", "scene_outcome": "", "fixed_facts": []}
    assert request(port, route, options, method="PUT", headers=headers)[0] == 422
    options["scene_outcome"] = "Mira finds the tide marker."
    assert request(port, route, options, method="PUT", headers=headers)[0] == 200
    assert request(port, route, options, method="PUT", headers=headers)[0] == 409
    assert "Mira finds the tide marker." in preview(port)["request_preview"]["messages"][1]["content"]


def test_custom_provider_and_token_pricing(monkeypatch):
    from app.main import provider_from_environment
    from app.generation import _estimated_cost
    from app.providers import TokenUsage
    monkeypatch.setenv("NOVELA_PROVIDER_URL", "http://127.0.0.1:9999/v1")
    monkeypatch.setenv("NOVELA_PROVIDER_MODEL", "fictional-model")
    monkeypatch.setenv("NOVELA_PROVIDER_CONTEXT_TOKENS", "32768")
    monkeypatch.setenv("NOVELA_PROVIDER_TOKEN_FIELD", "max_tokens")
    monkeypatch.delenv("NOVELA_PROVIDER_KEY_ENV", raising=False)
    provider = provider_from_environment()
    assert [(model.id, model.context_capacity) for model in provider.list_models()] == [("fictional-model", 32768)]
    payload = provider.prepare_completion("fictional-model", [{"role": "user", "content": "Write a line."}], 100).payload()
    assert payload["max_tokens"] == 100 and "stream_options" not in payload and "venice_parameters" not in payload
    rates = {"input": 2.0, "output": 10.0, "cache_input": 0.5, "cache_write": 3.0, "cache_write_1h": 4.0}
    usage = TokenUsage(prompt_tokens=1000, completion_tokens=100, cache_read_tokens=500, cache_write_tokens=100,
                       cache_write_5m_tokens=25, cache_write_1h_tokens=75)
    assert _estimated_cost(rates, usage) == pytest.approx((800 + 1000 + 250 + 75 + 300) / 1e6)
    assert _estimated_cost(rates, TokenUsage(prompt_tokens=1000)) is None


def test_cancel_route_saves_text_flushed_before_stop(api, monkeypatch):
    port, provider = api
    assert request(port, "/api/workspaces", {"workspace_id": "1"})[0] == 200
    ready = Event()

    def stream(_prepared):
        yield TextDelta("Already saved.")
        assert ready.wait(4)
        yield TextDelta("Read after the stop.")

    monkeypatch.setattr(provider, "stream_completion", stream)
    approval = preview(port)["approval_id"]
    connection = HTTPConnection("127.0.0.1", port, timeout=6)
    try:
        connection.request("POST", "/api/generations", body=json.dumps({"approval_id": approval}),
                           headers={"Content-Type": "application/json", "X-Novela-Workspace": "1"})
        response = connection.getresponse()
        start = b"".join(response.readline() for _ in range(3)).decode("utf-8")
        run_id = stream_events(start)[0][1]["run_id"]
        delta = b"".join(response.readline() for _ in range(3)).decode("utf-8")
        assert stream_events(delta)[0] == ("delta", {"text": "Already saved."})
        assert request(port, f"/api/generations/{run_id}/cancel", {},
                       headers={"X-Novela-Workspace": "2"})[0] == 409
        assert request(port, f"/api/generations/{run_id}/cancel", {},
                       headers={"X-Novela-Workspace": "1"})[0] == 202
        ready.set()
        done = stream_events(response.read().decode("utf-8"))[0][1]
        assert done["status"] == "cancelled" and done["word_count"] == 2
        saved = request(port, f"/api/generations/{run_id}")[1]
        assert saved["candidate"] == "Already saved."
    finally:
        ready.set()
        connection.close()
