import json
import shutil
import socket
from contextlib import contextmanager
from pathlib import Path
from hashlib import sha256
from http.client import HTTPConnection
from threading import Event, Thread
from time import monotonic, sleep
from unittest.mock import MagicMock, Mock

import pytest

from conftest import update_metadata, write_document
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
    with serve(app) as port:
        yield port, provider


@contextmanager
def serve(app):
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
            yield port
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


@pytest.mark.parametrize("invalid_status", ["lock", "", "  ", 1, False, None])
def test_invalid_manuscript_status_rejects_save_acceptance_and_reopen(api, workspace, invalid_status):
    port, _ = api
    headers = {"X-Novela-Workspace": "1"}
    assert request(port, "/api/workspaces", {"workspace_id": "1"})[0] == 200
    run_id, _ = generate(port)
    relative = f"chapters/{CHAPTER}/manuscript.md"
    manuscript = workspace / relative
    update_metadata(workspace, relative, status="locked")
    assert request(port, f"/api/chapters/{CHAPTER}")[0] == 200
    assert request(port, f"/api/generations/{run_id}/accept", {})[0] == 409
    if invalid_status is None:
        chapter = Workspace(workspace).chapters[CHAPTER]
        metadata = dict(chapter.metadata)
        del metadata["status"]
        write_document(workspace, relative, metadata, chapter.body)
    else:
        update_metadata(workspace, relative, status=invalid_status)

    original = manuscript.read_bytes()
    result = workspace / "runs" / run_id / "result.json"
    original_result = result.read_bytes()
    edit = {"sha256": sha256(original).hexdigest(), "body": "A replacement."}
    status, error, _ = request(port, f"/api/chapters/{CHAPTER}", edit, method="PUT", headers=headers)
    assert (status, manuscript.read_bytes()) == (422, original)
    for value in (relative, "status", "draft", "locked", "retry"):
        assert value in error["detail"]
    assert request(port, f"/api/generations/{run_id}/accept", {})[0] == 422
    assert request(port, "/api/workspaces", {"workspace_id": "1"})[0] == 422
    assert manuscript.read_bytes() == original
    assert result.read_bytes() == original_result
    assert not (result.parent / "previous.md").exists()


def test_workspace_to_accepted_draft_through_http(api, workspace):
    port, provider = api
    assert request(port, "/api/project")[0] == 409
    status, listing, headers = request(port, "/api/workspaces")
    assert status == 200
    assert listing == {
        "active_workspace_id": None,
        "last_workspace_id": None,
        "can_create": False,
        "workspaces": [{"id": "1", "name": "novel"}, {"id": "2", "name": "other-novel"}],
        "completion_limits_enabled": False,
        "default_completion_tokens": 2048,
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


@pytest.mark.parametrize("new_status", ["locked", "LocKeD", " LOCKED "])
def test_external_lock_blocks_fresh_manual_save_and_candidate_acceptance(api, workspace, new_status):
    port, _ = api
    headers = {"X-Novela-Workspace": "1"}
    assert request(port, "/api/workspaces", {"workspace_id": "1"})[0] == 200
    run_id, _ = generate(port)
    relative = f"chapters/{CHAPTER}/manuscript.md"
    manuscript = workspace / relative
    run = workspace / "runs" / run_id
    original_result = (run / "result.json").read_bytes()
    update_metadata(workspace, relative, status=new_status)
    original = manuscript.read_bytes()

    route = f"/api/chapters/{CHAPTER}"
    fresh_hash = request(port, route)[1]["manuscript"]["sha256"]
    edit = {"sha256": fresh_hash, "body": "A replacement."}
    status, response, _ = request(port, route, edit, method="PUT", headers=headers)
    assert status == 409 and "locked" in response["detail"]
    status, response, _ = request(port, f"/api/generations/{run_id}/accept", {})
    assert status == 409 and "locked" in response["detail"]
    assert manuscript.read_bytes() == original
    assert not (run / "previous.md").exists()
    assert (run / "result.json").read_bytes() == original_result

    unlock = {"sha256": fresh_hash, "status": "draft"}
    assert request(port, route, unlock | {"body": "A replacement."}, method="PUT", headers=headers)[0] == 409
    status, chapter, _ = request(port, route, unlock, method="PUT", headers=headers)
    assert status == 200 and chapter["manuscript"]["metadata"]["status"] == "draft"
    edit["sha256"] = chapter["manuscript"]["sha256"]
    assert request(port, route, edit, method="PUT", headers=headers)[0] == 200


def test_external_prose_edit_blocks_stale_manual_save_and_restored_candidate_acceptance(api, workspace):
    port, _ = api
    headers = {"X-Novela-Workspace": "1"}
    assert request(port, "/api/workspaces", {"workspace_id": "1"})[0] == 200
    run_id, _ = generate(port)
    route = f"/api/chapters/{CHAPTER}"
    base = request(port, route)[1]["manuscript"]
    manuscript = workspace / "chapters" / CHAPTER / "manuscript.md"
    original = manuscript.read_bytes() + b"\\nAn author edit.\\n"
    manuscript.write_bytes(original)
    assert request(port, f"/api/generations/{run_id}/reject", {})[0] == 200
    assert request(port, f"/api/generations/{run_id}/restore", {})[0] == 200
    run = workspace / "runs" / run_id
    original_result = (run / "result.json").read_bytes()
    edit = {"sha256": base["sha256"], "body": "A replacement."}
    status, response, _ = request(port, route, edit, method="PUT", headers=headers)
    assert status == 409 and "changed" in response["detail"]
    status, response, _ = request(port, f"/api/generations/{run_id}/accept", {})
    assert status == 409 and "changed" in response["detail"]
    assert manuscript.read_bytes() == original
    assert not (run / "previous.md").exists()
    assert (run / "result.json").read_bytes() == original_result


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


SAVED_PROSE = "Mira carried the ledger. She thought Ivo had escaped.\n"


def test_approve_new_chapter_draft_uses_its_own_destination(api, workspace):
    port, provider = api
    headers = {"X-Novela-Workspace": "1"}
    source = Workspace(workspace).chapters[CHAPTER]
    metadata = {key: value for key, value in source.metadata.items() if key != "timeline_after"}
    write_document(workspace, source.path, metadata | {"status": "locked", "context": []}, SAVED_PROSE)
    update_metadata(workspace, "project.md", chapter_order=[CHAPTER])
    source = Workspace(workspace).chapters[CHAPTER]
    recap = f"chapters/{CHAPTER}/summary.md"
    write_document(workspace, recap, {"source_body_sha256": sha256(source.body.encode()).hexdigest()}, "Mira carried the ledger.")
    before = (workspace / source.path).read_bytes()
    assert request(port, "/api/workspaces", {"workspace_id": "1"})[0] == 200
    project = request(port, "/api/project", headers=headers)[1]
    listing = request(port, f"/api/documents?chapter_id={CHAPTER}&new_chapter_position=1&project_sha256={project['sha256']}",
                      headers=headers)[1]
    assert listing["previous_summary"]["path"] == recap and listing["previous_summary"]["issue"] is None
    options = {"model": MODEL, "draft_mode": "quick", "instruction": "Follow Mira to the harbor.",
               "new_chapter_position": 1, "project_sha256": project["sha256"], "context_paths": [recap]}
    status, cancelled, _ = request(port, "/api/context/preview", options, headers=headers)
    assert status == 200
    assert request(port, "/api/context/preview/cancel", {"approval_id": cancelled["approval_id"]}, headers=headers)[0] == 200
    _, stream, _ = request(port, "/api/generations", {"approval_id": cancelled["approval_id"]}, headers=headers)
    assert stream_events(stream)[0][0] == "error"
    status, preview, _ = request(port, "/api/context/preview", options, headers=headers)
    assert status == 200 and any(entry["path"] == recap for entry in preview["manifest"])
    new_id = preview["destination"]["chapter_id"]
    assert preview["destination"] == {"chapter_id": new_id, "title": "Chapter 2", "position": 1, "new": True}
    assert request(port, "/api/project", headers=headers)[1] == project
    assert not (workspace / "chapters" / new_id).exists() and provider.requests == []
    approval = {"approval_id": preview["approval_id"]}
    _, stream, _ = request(port, "/api/generations", approval, headers=headers)
    events = stream_events(stream)
    assert events[0][1]["chapter_id"] == new_id and events[-1][1]["status"] == "completed"
    assert provider.requests[-1].payload() == preview["request_preview"]
    run_id = events[0][1]["run_id"]
    candidate = request(port, f"/api/generations/{run_id}", headers=headers)[1]
    assert candidate["result"]["chapter_id"] == new_id and candidate["candidate"].strip()
    assert Workspace(workspace).chapters[new_id].body == ""
    _, stream, _ = request(port, "/api/generations", approval, headers=headers)
    assert stream_events(stream)[0][0] == "error"
    assert request(port, f"/api/generations/{run_id}/accept", {}, headers=headers)[0] == 200
    saved = Workspace(workspace)
    assert saved.order == [CHAPTER, new_id] and saved.chapters[new_id].body == candidate["candidate"]
    assert (workspace / source.path).read_bytes() == before and len(provider.requests) == 1


ANALYSIS = {
    "events": ["Mira carried the ledger."],
    "ending_state": "Mira believes Ivo escaped.",
    "unresolved": ["Did Ivo escape?"],
    "lore_suggestions": [{"category": "character", "subject": "Mira", "fact": "Mira carried the ledger.",
                          "evidence": "Mira carried the ledger."}],
}


def _record_preview(port, workspace, *, regenerate=False, **options):
    chapter = Workspace(workspace).chapters[CHAPTER]
    return request(port, f"/api/chapters/{CHAPTER}/record/preview", {
        "model": MODEL, "source_body_sha256": sha256(chapter.body.encode()).hexdigest(), "regenerate": regenerate,
        **options,
    }, headers={"X-Novela-Workspace": "1"})


def test_finish_saved_chapter_and_reuse_record_without_provider_call(api, workspace):
    port, provider = api
    assert request(port, "/api/workspaces", {"workspace_id": "1"})[0] == 200
    chapter_url = f"/api/chapters/{CHAPTER}"
    record_url = chapter_url + "/record"
    headers = {"X-Novela-Workspace": "1"}
    chapter = request(port, chapter_url, headers=headers)[1]
    assert chapter["word_count"] == 0
    assert _record_preview(port, workspace)[0] == 422
    assert request(port, chapter_url, {"sha256": chapter["manuscript"]["sha256"], "body": SAVED_PROSE},
                   method="PUT", headers=headers)[0] == 200
    chapter = request(port, chapter_url, headers=headers)[1]
    assert chapter["word_count"] == 9
    assert request(port, record_url, headers=headers)[1]["summary"] is None
    status, preview, _ = _record_preview(port, workspace)
    assert status == 200 and provider.requests == []
    assert preview["request_preview"]["messages"][1] == {"role": "user", "content": SAVED_PROSE}
    assert preview["manifest"][0]["path"] == f"chapters/{CHAPTER}/manuscript.md"
    assert any(source.get("comparison") for source in preview["manifest"][1:])
    assert preview["request_preview"]["venice_parameters"]["include_venice_system_prompt"] is False
    provider.events = [TextDelta(json.dumps(ANALYSIS)), provider.events[-1]]

    # Metadata edits leave the source-body approval valid, even when the chapter is locked.
    assert request(port, chapter_url, {"sha256": chapter["manuscript"]["sha256"], "title": "The Ledger", "status": "locked"},
                   method="PUT", headers=headers)[0] == 200
    manuscript = workspace / "chapters" / CHAPTER / "manuscript.md"
    saved = manuscript.read_bytes()
    original_bible = {path: path.read_bytes() for path in (workspace / "bible").rglob("*.md")}
    status, response, _ = request(port, "/api/generations", {"approval_id": preview["approval_id"]}, headers=headers)
    events = stream_events(response)
    assert status == 200 and [name for name, _ in events] == ["start", "done"]
    result = events[-1][1]
    assert result["status"] == "completed" and result["operation"] == "chapter_record"
    assert len(provider.requests) == 1 and provider.requests[0].payload() == preview["request_preview"]
    assert request(port, "/api/generations", {"approval_id": preview["approval_id"]}, headers=headers)[1].startswith("event: error")
    assert manuscript.read_bytes() == saved
    assert original_bible == {path: path.read_bytes() for path in original_bible}
    assert set(original_bible) == set((workspace / "bible").rglob("*.md"))
    run = workspace / "runs" / result["run_id"]
    assert not (run / "candidate.md").exists()
    assert (run / "lore.json").exists() and SAVED_PROSE not in (run / "request.json").read_text()
    assert request(port, f"/api/generations?chapter_id={CHAPTER}", headers=headers)[1] == {"runs": []}
    assert request(port, f"/api/generations/{result['run_id']}/accept", {}, headers=headers)[0] == 404
    assert request(port, f"/api/generations/{result['run_id']}/reject", {}, headers=headers)[0] == 404

    record = request(port, record_url, headers=headers)[1]
    assert record["stale"] is False
    assert "Mira believes Ivo escaped." in record["summary"]["body"]
    assert record["suggestions"][0]["matches"][0]["path"] == "bible/characters/mira.md"
    assert record["suggestions"][0]["facts"][0]["evidence"] == ANALYSIS["lore_suggestions"][0]["evidence"]
    assert "Proposed lore" not in record["summary"]["body"]
    assert _record_preview(port, workspace)[0] == 409
    assert len(provider.requests) == 1
    edit = {"sha256": record["summary"]["sha256"], "body": "## Ending state\nMira suspects Ivo fled.\n"}
    status, corrected, _ = request(port, record_url, edit, method="PUT", headers=headers)
    assert status == 200 and corrected["summary"]["body"] == edit["body"]
    assert corrected["summary"]["source_body_sha256"] == chapter["source_body_sha256"]
    assert request(port, record_url, edit, method="PUT", headers=headers)[0] == 409
    assert len(provider.requests) == 1

    # A separate candidate does not modify the recap, even after rejection.
    provider.events = [TextDelta("An alternate scene."), provider.events[-1]]
    draft_options = {
        "chapter_id": CHAPTER, "model": MODEL, "draft_mode": "quick", "instruction": "Write a different scene.",
    }
    status, blocked, _ = request(port, "/api/context/preview", draft_options, headers=headers)
    assert status == 422 and "locked" in blocked["detail"]
    chapter = request(port, chapter_url, headers=headers)[1]["manuscript"]
    assert request(port, chapter_url, {"sha256": chapter["sha256"], "status": "draft"}, method="PUT", headers=headers)[0] == 200
    draft_preview = request(port, "/api/context/preview", draft_options, headers=headers)[1]
    _, response, _ = request(port, "/api/generations", {"approval_id": draft_preview["approval_id"]}, headers=headers)
    candidate_id = stream_events(response)[-1][1]["run_id"]
    assert request(port, f"/api/generations/{candidate_id}/reject", {}, headers=headers)[0] == 200
    assert request(port, record_url, headers=headers)[1] == corrected

    chapter = request(port, chapter_url, headers=headers)[1]["manuscript"]
    assert request(port, chapter_url, {"sha256": chapter["sha256"], "body": "The harbor was empty."},
                   method="PUT", headers=headers)[0] == 200
    assert request(port, record_url, headers=headers)[1]["stale"] is True


@pytest.mark.parametrize("include_valid", [True, False])
def test_chapter_record_omits_invalid_lore_facts(api, workspace, include_valid):
    port, provider = api
    assert request(port, "/api/workspaces", {"workspace_id": "1"})[0] == 200
    chapter_url = f"/api/chapters/{CHAPTER}"
    headers = {"X-Novela-Workspace": "1"}
    chapter = request(port, chapter_url, headers=headers)[1]["manuscript"]
    assert request(port, chapter_url, {"sha256": chapter["sha256"], "body": SAVED_PROSE},
                   method="PUT", headers=headers)[0] == 200
    status, preview, _ = _record_preview(port, workspace)
    assert status == 200
    valid = ANALYSIS["lore_suggestions"][0]
    invalid = [{"evidence": "Mira took the ledger."}, {"evidence": " "}, {"category": "equipment"},
               {"subject": "Mira\nIvo"}, {"fact": 123}, {"evidence": ""}]
    suggestions = [None, *(valid | item for item in invalid)]
    if include_valid:
        suggestions.insert(1, valid)
    response = json.dumps(ANALYSIS | {"lore_suggestions": suggestions})
    provider.events = [TextDelta(response), provider.events[-1]]

    status, stream, _ = request(port, "/api/generations", {"approval_id": preview["approval_id"]}, headers=headers)
    assert status == 200
    result = stream_events(stream)[-1][1]
    assert result["status"] == "completed" and result["error"] is None
    assert len(provider.requests) == 1

    status, record, _ = request(port, chapter_url + "/record", headers=headers)
    assert status == 200
    assert "Mira believes Ivo escaped." in record["summary"]["body"]
    omitted = len(invalid) + 1
    assert record["omitted_lore_suggestions"] == omitted
    assert record["unmatched_lore_evidence"] == 2
    facts = [fact for group in record["suggestions"] for fact in group["facts"]]
    assert [item["evidence"] for item in facts] == ([valid["evidence"]] if include_valid else [])
    stored = json.loads((workspace / "runs" / result["run_id"] / "lore.json").read_bytes())
    assert [{key: item[key] for key in valid} for item in stored["suggestions"]] == ([valid] if include_valid else [])
    assert stored["omitted_suggestions"] == omitted
    assert stored["unmatched_evidence"] == 2


def test_chapter_record_consolidates_subject_facts_and_matches_alias_once(api, workspace, monkeypatch):
    from app import chapter_records

    port, provider = api
    assert request(port, "/api/workspaces", {"workspace_id": "1"})[0] == 200
    headers = {"X-Novela-Workspace": "1"}
    chapter_url = f"/api/chapters/{CHAPTER}"
    facts = [
        ("Saya", "Saya has silver hair.", "A braid of silver hair fell across Saya’s shoulder."),
        (" saya ", "Saya grew up on an island.", "Saya had grown up on an island."),
        ("ＳＡＹＡ", "Saya carries a brass compass.", "Saya carried her brass compass."),
        ("Saya", "Saya trained as a navigator.", "She had trained as a navigator."),
        ("SAYA", "Saya can read the stars.", "She could chart a course by the stars alone."),
    ]
    prose = " ".join(evidence for _, _, evidence in facts) + "\n"
    saved = request(port, chapter_url, headers=headers)[1]["manuscript"]
    assert request(port, chapter_url, {"sha256": saved["sha256"], "body": prose},
                   method="PUT", headers=headers)[0] == 200
    story_bible_path = "bible/characters/navigator.md"
    write_document(workspace, story_bible_path, {"title": "Saya", "aliases": ["The Navigator"], "status": "canon"},
                   "The Navigator lives near the harbor.")
    existing = (workspace / story_bible_path).read_bytes()
    manuscript = workspace / "chapters" / CHAPTER / "manuscript.md"
    manuscript_before = manuscript.read_bytes()
    suggestions = [
        {"category": "character", "subject": subject, "fact": fact, "evidence": evidence}
        for subject, fact, evidence in facts
    ]
    provider.events = [TextDelta(json.dumps({
        "events": ["Saya checked her compass."], "ending_state": "Saya is ready to navigate.",
        "unresolved": [], "lore_suggestions": suggestions,
    })), provider.events[-1]]
    status, preview, _ = _record_preview(port, workspace)
    assert status == 200
    status, stream, _ = request(port, "/api/generations", {"approval_id": preview["approval_id"]}, headers=headers)
    result = stream_events(stream)[-1][1]
    assert status == 200 and result["status"] == "completed"

    lookup = Mock(wraps=chapter_records.duplicate_entries)
    monkeypatch.setattr(chapter_records, "duplicate_entries", lookup)
    status, record, _ = request(port, chapter_url + "/record", headers=headers)
    assert status == 200 and lookup.call_count == 1
    group, = record["suggestions"]
    assert group["subject"] == "Saya" and group["category"] == "character"
    assert group["facts"] == [
        {"index": index, "fact": fact, "evidence": evidence} for index, (_, fact, evidence) in enumerate(facts)
    ]
    assert [match["path"] for match in group["matches"]] == [story_bible_path]
    assert len(provider.requests) == 1
    assert manuscript.read_bytes() == manuscript_before
    assert (workspace / story_bible_path).read_bytes() == existing
    stored = json.loads((workspace / "runs" / result["run_id"] / "lore.json").read_bytes())
    assert [{key: item[key] for key in suggestions[0]} for item in stored["suggestions"]] == [
        item | {"subject": item["subject"].strip()} for item in suggestions
    ]


@pytest.mark.parametrize("category", ["lore", "location"])
@pytest.mark.parametrize("legacy", [True, False])
def test_chapter_record_closes_only_saved_draft_facts(api, workspace, category, legacy):
    port, provider = api
    assert request(port, "/api/workspaces", {"workspace_id": "1"})[0] == 200
    headers = {"X-Novela-Workspace": "1"}
    first = "The city gate opens only at dawn."
    second = "The gate has a bronze bell."
    chapter = Workspace(workspace).chapters[CHAPTER]
    write_document(workspace, chapter.path, chapter.metadata, first + "\n" + second)
    provider.events = [TextDelta(json.dumps(ANALYSIS | {"lore_suggestions": [
        {"category": category, "subject": "City gate", "kind": "new", "fact": text, "evidence": text}
        for text in (first, second)
    ]})), provider.events[-1]]
    status, preview, _ = _record_preview(port, workspace)
    assert status == 200
    status, stream, _ = request(port, "/api/generations", {"approval_id": preview["approval_id"]}, headers=headers)
    assert status == 200 and stream_events(stream)[-1][1]["status"] == "completed"
    route = f"/api/chapters/{CHAPTER}/record"
    record = request(port, route, headers=headers)[1]
    group, = record["suggestions"]
    review = {"chapter_id": CHAPTER, "summary_sha256": record["summary"]["sha256"], "suggestion_id": group["id"]}
    draft = {"category": category, "title": "City gate", "body": "- " + first, "available_after": CHAPTER}
    if legacy:
        # The old API stored source provenance and the reviewed Markdown without selected fact identifiers.
        assert request(port, "/api/bible", draft | {"record_suggestion": review}, headers=headers)[0] == 201
    else:
        # A manual entry with matching prose cannot complete a chapter suggestion.
        status, manual, _ = request(port, "/api/bible", draft, headers=headers)
        assert status == 201
        assert request(port, route, headers=headers)[1]["suggestions"][0]["facts"] == group["facts"]
        assert request(port, "/api/bible", draft | {"record_suggestion": review | {"facts": [99]}}, headers=headers)[0] == 422
        review = review | {"facts": [group["facts"][0]["index"]]}
        draft = draft | {"title": "Dawn gate schedule", "body": "The gate opens at first light."}
        options = draft | {"record_suggestion": review}
        status, duplicate, _ = request(port, "/api/bible", options, headers=headers)
        assert status == 200 and [match["path"] for match in duplicate["matches"]] == [manual["entry"]["path"]]
        assert request(port, route, headers=headers)[1]["suggestions"][0]["facts"] == group["facts"]
        options["confirmed_duplicates"] = [manual["entry"]["path"]]
        assert request(port, "/api/bible", options, headers=headers)[0] == 201
        assert request(port, "/api/bible", options, headers=headers)[0] == 422

    pending, = request(port, route, headers=headers)[1]["suggestions"]
    assert [fact["fact"] for fact in pending["facts"]] == [second]
    assert pending["facts"][0]["index"] == group["facts"][1]["index"]
    assert not pending.get("review_stale")
    assert len(provider.requests) == 1
    status, preview, _ = _record_preview(port, workspace, regenerate=True)
    assert status == 200
    status, stream, _ = request(port, "/api/generations", {"approval_id": preview["approval_id"]}, headers=headers)
    assert status == 200 and stream_events(stream)[-1][1]["status"] == "completed"
    current = request(port, route, headers=headers)[1]
    pending, = current["suggestions"]
    assert [fact["fact"] for fact in pending["facts"]] == [second]
    assert request(port, "/api/bible", {
        "category": "lore", "title": "Gate fittings", "body": second, "available_after": CHAPTER,
        "record_suggestion": {"chapter_id": CHAPTER, "summary_sha256": current["summary"]["sha256"],
                              "suggestion_id": pending["id"], "facts": [pending["facts"][0]["index"]]},
    }, headers=headers)[0] == 201
    assert request(port, route, headers=headers)[1]["suggestions"] == []
    assert len(provider.requests) == 2


@pytest.mark.parametrize("lore", ["empty", "missing", "malformed", "over_ceiling"])
def test_chapter_record_keeps_recap_and_all_valid_optional_lore(workspace, lore):
    from app.chapter_records import body_digest, chapter_record, save_analysis

    chapter_path = f"chapters/{CHAPTER}/manuscript.md"
    facts = [f"Harbor guild charter {number} permits night travel." for number in range(1, 14)]
    prose = "\n".join(facts) if lore == "over_ceiling" else "Mira waited for the drizzle to stop."
    ending = "The guild's night travel rules are established." if lore == "over_ceiling" else "Mira is still waiting."
    write_document(workspace, chapter_path, Workspace(workspace).chapters[CHAPTER].metadata, prose)
    digest = body_digest(Workspace(workspace).chapters[CHAPTER].body)
    run = workspace / "runs" / ("1" * 32)
    run.mkdir(parents=True)
    analysis = {"events": [ending], "ending_state": ending, "unresolved": []}
    if lore != "missing":
        analysis["lore_suggestions"] = {
            "empty": [],
            "malformed": {"category": "lore"},
            "over_ceiling": [
                {"category": "lore", "subject": "Harbor guild", "fact": fact, "evidence": fact}
                for fact in facts
            ],
        }[lore]
    assert save_analysis(workspace, CHAPTER, digest, None, run, json.dumps(analysis), None)
    record = chapter_record(Workspace(workspace), CHAPTER)
    assert ending in record["summary"]["body"]
    assert "omitted_lore_suggestions" not in record
    if lore == "over_ceiling":
        group, = record["suggestions"]
        assert [item["evidence"] for item in group["facts"]] == facts
    else:
        assert record["suggestions"] == []
    assert ("did not return a list" in record.get("suggestions_issue", "")) == (lore == "malformed")


@pytest.mark.parametrize("failure", ["schema", "source", "summary", "bible", "cancel"])
def test_failed_regeneration_preserves_existing_record(api, workspace, failure):
    port, provider = api
    assert request(port, "/api/workspaces", {"workspace_id": "1"})[0] == 200
    chapter_url = f"/api/chapters/{CHAPTER}"
    headers = {"X-Novela-Workspace": "1"}
    chapter = request(port, chapter_url)[1]["manuscript"]
    assert request(port, chapter_url, {"sha256": chapter["sha256"], "body": SAVED_PROSE}, method="PUT", headers=headers)[0] == 200
    summary = workspace / "chapters" / CHAPTER / "summary.md"
    digest = sha256(SAVED_PROSE.encode()).hexdigest()
    original = f'---\nsource_body_sha256: "{digest}"\n---\nExisting recap.\n'.encode()
    summary.write_bytes(original)
    status, preview, _ = _record_preview(port, workspace, regenerate=True)
    assert status == 200
    completion = provider.events[-1]
    enter, release = Event(), Event()

    def analysis_stream(prepared):
        if failure == "source":
            manuscript = workspace / "chapters" / CHAPTER / "manuscript.md"
            manuscript.write_bytes(manuscript.read_bytes() + b"An external edit.")
        elif failure == "summary":
            summary.write_bytes(original + b"An external recap correction.")
        elif failure == "bible":
            update_metadata(workspace, "bible/characters/mira.md", aliases=["The Courier"])
        elif failure == "cancel":
            enter.set()
            assert release.wait(5)
        if failure == "schema":
            yield TextDelta('{"events":[]}')
        else:
            yield TextDelta(json.dumps(ANALYSIS))
        yield completion

    provider.stream_completion = analysis_stream
    if failure == "cancel":
        connection = HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            connection.request("POST", "/api/generations", json.dumps({"approval_id": preview["approval_id"]}),
                               headers=headers | {"Content-Type": "application/json"})
            response = connection.getresponse()
            assert response.readline().strip() == b"event: start"
            run_id = json.loads(response.readline().decode().removeprefix("data: "))["run_id"]
            assert response.readline() == b"\n" and enter.wait(5)
            assert request(port, f"/api/generations/{run_id}/cancel", {}, headers=headers)[0] == 202
            release.set()
            events = stream_events(response.read().decode())
        finally:
            release.set()
            connection.close()
    else:
        status, response, _ = request(port, "/api/generations", {"approval_id": preview["approval_id"]}, headers=headers)
        assert status == 200
        events = stream_events(response)
    assert events[-1][1]["status"] == ("cancelled" if failure == "cancel" else "failed")
    if failure != "cancel":
        assert events[-1][1]["error"]["message"]
    expected = original + b"An external recap correction." if failure == "summary" else original
    assert summary.read_bytes() == expected


def test_finish_chapter_compares_canon_and_reviews_a_dated_addition(api, workspace):
    from app.bible import entry_id
    from app.context import chapter_bible_context, select_chapter_context

    port, provider = api
    assert request(port, "/api/workspaces", {"workspace_id": "1"})[0] == 200
    headers = {"X-Novela-Workspace": "1"}
    chapter_url = f"/api/chapters/{CHAPTER}"
    path = "bible/characters/saya.md"
    metadata = {"title": "Saya", "aliases": ["The Navigator"], "status": "canon"}
    canon = "Saya has silver hair.\nSaya cannot swim."
    write_document(workspace, path, metadata, canon)
    original = (workspace / path).read_bytes()
    write_document(workspace, "bible/lore/draft.md", {"title": "Pending", "status": "draft"}, "Unsaved canon idea.")
    write_document(workspace, "bible/lore/future.md",
                   {"title": "Future", "status": "canon", "available_after": CHAPTER}, "Secret of the next tide.")
    write_document(workspace, "bible/lore/untagged.md", {"title": "Loose ideas"}, "Untagged prose.")
    bible_paths = [source for source in Workspace(workspace).document_paths() if source.startswith("bible/")]
    proficiency = "The Navigator could read the constellations."
    skill = "Saya could plot a course by currents."
    conflict = "Saya swam across the channel."
    manuscript = " ".join(["Saya has silver hair.", proficiency, skill, conflict])
    saved = request(port, chapter_url, headers=headers)[1]["manuscript"]
    assert request(port, chapter_url, {"sha256": saved["sha256"], "body": manuscript}, method="PUT", headers=headers)[0] == 200
    status, preview, _ = _record_preview(port, workspace)
    assert status == 200 and provider.requests == []
    msgs = preview["request_preview"]["messages"]
    rows = {row["title"]: row for row in json.loads(msgs[2]["content"])["story_bible"]}
    assert rows["Saya"] == {"entry_id": entry_id(path), "title": "Saya", "aliases": ["The Navigator"],
                            "category": "character", "status": "canon",
                            "established_content": Workspace(workspace).read(path).body}
    for name in ("Pending", "Future", "Loose ideas"):
        assert "established_content" not in rows[name]
    assert "Secret of the next tide" not in msgs[2]["content"]

    fields = {"category": "character", "subject": "The Navigator", "entry_id": entry_id(path)}
    analysis = ANALYSIS | {"lore_suggestions": [
        fields | {"kind": "known", "fact": "She has silver hair.", "evidence": "Saya has silver hair."},
        fields | {"kind": "addition", "fact": "Saya has silver hair.", "evidence": "Saya has silver hair."},
        fields | {"kind": "addition", "fact": proficiency, "evidence": proficiency},
        fields | {"kind": "new", "entry_id": "", "subject": "Saya", "fact": skill, "evidence": skill},
        fields | {"kind": "conflict", "fact": conflict, "evidence": conflict},
        fields | {"kind": "addition", "entry_id": "f" * 24, "fact": skill, "evidence": skill},
        fields | {"kind": "ambiguous", "subject": "The Sailor", "fact": proficiency, "evidence": proficiency},
    ]}
    provider.events = [TextDelta(json.dumps(analysis)), provider.events[-1]]
    status, stream, _ = request(port, "/api/generations", {"approval_id": preview["approval_id"]}, headers=headers)
    assert status == 200 and stream_events(stream)[-1][1]["status"] == "completed"
    assert len(provider.requests) == 1
    record_url = chapter_url + "/record"
    record = request(port, record_url, headers=headers)[1]
    group, uncertain = record["suggestions"]
    assert record["known_lore_facts"] == 2 and record["omitted_lore_suggestions"] == 1
    assert uncertain["facts"][0]["kind"] == "ambiguous" and "target_path" not in uncertain
    assert group["subject"] == "Saya" and group["target_path"] == path
    assert group["facts"] == [
        {"index": 0, "fact": proficiency, "evidence": proficiency}, {"index": 1, "fact": skill, "evidence": skill},
        {"index": 2, "kind": "conflict", "fact": conflict, "evidence": conflict},
    ]
    assert (workspace / path).read_bytes() == original
    assert [source for source in Workspace(workspace).document_paths() if source.startswith("bible/")] == bible_paths

    options = {"category": "lore", "title": "Saya’s new abilities", "body": proficiency, "available_after": CHAPTER,
               "record_suggestion": {"chapter_id": CHAPTER, "summary_sha256": record["summary"]["sha256"],
                                     "suggestion_id": group["id"], "facts": [0]}}
    assert request(port, "/api/bible", options | {"available_after": "arrival"}, headers=headers)[0] == 422
    assert request(port, "/api/bible", options | {"category": "character"}, headers=headers)[0] == 422
    update_metadata(workspace, path, aliases=["The Navigator", "Saya of the Harbor"])
    assert request(port, record_url, headers=headers)[1]["suggestions"][0]["review_stale"]
    assert request(port, "/api/bible", options, headers=headers)[0] == 422
    (workspace / path).write_bytes(original)
    write_document(workspace, "bible/characters/other.md",
                   {"title": "Other", "aliases": ["The Navigator"], "status": "draft"}, "A distinct subject.")
    assert request(port, "/api/bible", options, headers=headers)[0] == 422
    update_metadata(workspace, "bible/characters/other.md", aliases=["Other name"])
    status, saved_entry, _ = request(port, "/api/bible", options, headers=headers)
    assert status == 201
    addition = saved_entry["entry"]
    assert addition["updates_entry"] == path
    assert addition["status"] == "draft" and addition["available_after"] == CHAPTER
    assert (workspace / path).read_bytes() == original
    pending = request(port, record_url, headers=headers)[1]["suggestions"][0]
    assert [item["fact"] for item in pending["facts"]] == [skill, conflict]
    assert not pending["review_stale"]
    assert request(port, "/api/bible", options, headers=headers)[0] == 422
    updated = request(port, "/api/bible/" + addition["path"], {"sha256": addition["sha256"], "status": "canon"},
                      method="PUT", headers=headers)
    assert updated[0] == 200
    with pytest.raises(ValueError, match="not eligible at the target timeline"):
        select_chapter_context(Workspace(workspace), CHAPTER, [addition["path"]])
    later = chapter_bible_context(Workspace(workspace), "crossing")
    linked = next(row for row in later.rows if row["entry_id"] == entry_id(addition["path"]))
    assert linked["updates_entry_id"] == entry_id(path)
    assert linked["established_content"] == proficiency
    update_metadata(workspace, "chapters/crossing/manuscript.md", timeline_after="arrival")
    flashback = chapter_bible_context(Workspace(workspace), "crossing")
    linked = next(row for row in flashback.rows if row["entry_id"] == entry_id(addition["path"]))
    assert "established_content" not in linked
    assert len(provider.requests) == 1


def test_finish_chapter_context_reduction_keeps_identity_and_invalidates_changed_preview(api, workspace):
    from app.providers import ModelInfo

    port, provider = api
    assert request(port, "/api/workspaces", {"workspace_id": "1"})[0] == 200
    headers = {"X-Novela-Workspace": "1"}
    chapter_url = f"/api/chapters/{CHAPTER}"
    manuscript = request(port, chapter_url, headers=headers)[1]["manuscript"]
    assert request(port, chapter_url, {"sha256": manuscript["sha256"], "body": SAVED_PROSE},
                   method="PUT", headers=headers)[0] == 200
    path = "bible/lore/long-source.md"
    write_document(workspace, path, {"title": "Long source", "status": "canon"}, "Harbor records.\n" * 1000)
    provider.catalog = [ModelInfo(MODEL, context_capacity=3200)]
    assert request(port, "/api/models/refresh", {}, headers=headers)[0] == 200
    status, large, _ = _record_preview(port, workspace)
    assert status == 200 and large["budget"]["status"] == "exceeded"
    assert request(port, "/api/generations", {"approval_id": large["approval_id"]}, headers=headers)[1].startswith("event: error")
    status, reduced, _ = _record_preview(port, workspace, excluded_bible_paths=[path])
    assert status == 200 and reduced["budget"]["status"] == "within"
    assert large["budget"]["estimated_input_tokens"] > reduced["budget"]["estimated_input_tokens"]
    source = next(item for item in reduced["manifest"] if item["path"] == path)
    assert source["can_compare"] and not source["comparison"]
    text = reduced["request_preview"]["messages"][2]["content"]
    assert "Long source" in text and "Harbor records." not in text
    update_metadata(workspace, path, aliases=["Historical records"])
    assert request(port, "/api/generations", {"approval_id": reduced["approval_id"]}, headers=headers)[1].startswith("event: error")
    assert provider.requests == []


def _seed_summary(workspace, chapter_id, recap):
    chapter = Workspace(workspace).chapters[chapter_id]
    path = f"chapters/{chapter_id}/summary.md"
    write_document(workspace, path, {"source_body_sha256": sha256(chapter.body.encode()).hexdigest()}, recap)
    return path


def test_minimal_context_pilot_uses_saved_threat_and_suspicions(api, workspace):
    port, provider = api
    headers = {"X-Novela-Workspace": "1"}
    assert request(port, "/api/workspaces", {"workspace_id": "1"})[0] == 200
    arrival = "chapters/arrival/manuscript.md"
    metadata = Workspace(workspace).chapters["arrival"].metadata
    saved = "The guard suspected theft. He threatened to search Mira's satchel.\n"
    write_document(workspace, arrival, metadata, saved)
    recap = "## Ending state\nThe guard suspects theft. He has only threatened to search Mira's satchel.\n"
    path = _seed_summary(workspace, "arrival", recap)
    project = request(port, "/api/project", headers=headers)[1]
    status, _, _ = request(port, "/api/project/previous-summary", {
        "project_sha256": project["sha256"], "enabled": True,
    }, method="PUT", headers=headers)
    assert status == 200
    project = request(port, "/api/project", headers=headers)[1]
    assert project["use_previous_chapter_summary"] is True
    assert Workspace(workspace).use_previous_summary

    listing_url = f"/api/documents?chapter_id={CHAPTER}"
    listing = request(port, listing_url, headers=headers)[1]
    previous = listing["previous_summary"]
    assert previous["chapter_id"] == "arrival" and previous["path"] == path
    assert previous["issue"] is None and previous["estimated_tokens"] > 0
    summary = next(item for item in listing["documents"] if item["path"] == path)
    assert summary["summary"]["title"] == "The Last Delivery" and not summary["editable"]
    preview_url = "/api/context/preview"
    options = {
        "chapter_id": CHAPTER, "model": MODEL, "draft_mode": "quick", "instruction": "Open at the guard's threat.",
        "project_sha256": project["sha256"], "context_paths": [path, path], "context_hashes": {path: summary["sha256"]},
    }
    status, pilot, _ = request(port, preview_url, options, headers=headers)
    assert status == 200
    assert [item["path"] for item in pilot["manifest"] if item["section"] == "chapter_context"] == [path]
    user_message = pilot["request_preview"]["messages"][1]["content"]
    assert "only threatened to search" in user_message and "suspects theft" in user_message
    assert saved.strip() not in user_message and "spare tower lens" not in user_message
    assert provider.requests == []
    provider.events = [TextDelta("Mira kept the satchel closed while the guard waited."), provider.events[-1]]
    status, stream, _ = request(port, "/api/generations", {"approval_id": pilot["approval_id"]}, headers=headers)
    assert status == 200 and stream_events(stream)[-1][1]["status"] == "completed"
    assert provider.requests[0].payload() == pilot["request_preview"]
    status, empty, _ = request(port, preview_url, options | {"context_paths": []}, headers=headers)
    assert status == 200 and all(item["section"] == "directives" for item in empty["manifest"])
    assert (workspace / arrival).read_text(encoding="utf-8").endswith(saved)
    assert "chapters/arrival/manuscript.md" in Workspace(workspace).chapters[CHAPTER].metadata["context"]


def test_earlier_recaps_match_names_and_aliases_without_sending_future_lore(api, workspace):
    port, provider = api
    headers = {"X-Novela-Workspace": "1"}
    assert request(port, "/api/workspaces", {"workspace_id": "1"})[0] == 200
    update_metadata(workspace, "bible/characters/mira.md", aliases=["Courier Ash", "M"])
    write_document(workspace, "bible/characters/guard.md", {"title": "The Gatekeeper", "status": "canon"})
    old = _seed_summary(workspace, "arrival", "The courier Ash spoke to the guard.")
    later = _seed_summary(workspace, "lantern", "The Gatekeeper made a new demand.")
    update_metadata(workspace, "chapters/crossing/manuscript.md", timeline_after="arrival")
    update_metadata(workspace, "bible/lore/later-discovery.md", title="Future Key")
    listing = request(port, "/api/documents?chapter_id=crossing", headers=headers)[1]
    assert listing["previous_summary"]["path"] == old
    suggestion_url = "/api/chapters/crossing/context-suggestions"
    status, result, _ = request(port, suggestion_url, {
        "instruction": "Meet Ivo and seek the future key.", "summaries": [old, later],
    }, headers=headers)
    assert status == 200
    assert [(entry["title"], entry["matched_names"]) for entry in result["suggestions"]] == [("Mira", ["Courier Ash"])]
    options = {"chapter_id": "crossing", "model": MODEL, "draft_mode": "quick", "instruction": "Begin at the harbor."}
    assert request(port, "/api/context/preview", options | {"context_paths": [later]}, headers=headers)[0] == 422
    status, explicit, _ = request(port, "/api/context/preview", options | {"context_paths": [old]}, headers=headers)
    assert status == 200 and any(source["path"] == old for source in explicit["manifest"])
    payload = explicit["request_preview"]["messages"][1]["content"]
    assert "The courier Ash spoke to the guard." in payload and "The Gatekeeper made" not in payload
    assert "Mira delivers letters" not in payload
    chapter = request(port, "/api/chapters/crossing", headers=headers)[1]["manuscript"]
    status, _, _ = request(port, "/api/chapters/crossing", {"sha256": chapter["sha256"], "context": [old]},
                           method="PUT", headers=headers)
    assert status == 200
    status, persisted, _ = request(port, "/api/context/preview", options, headers=headers)
    assert status == 200 and any(source["path"] == old for source in persisted["manifest"])

    # With the later anchor, the immediate predecessor is lantern. A missing recap
    # must not fall back to the current arrival recap.
    update_metadata(workspace, "chapters/crossing/manuscript.md", timeline_after="lantern")
    (workspace / later).unlink()
    previous = request(port, "/api/documents?chapter_id=crossing", headers=headers)[1]["previous_summary"]
    assert previous["path"] == later and "no saved summary" in previous["issue"]
    assert provider.requests == []


def test_recaps_revalidate_source_hashes_and_canon_before_preview_and_approval(api, workspace):
    port, provider = api
    headers = {"X-Novela-Workspace": "1"}
    assert request(port, "/api/workspaces", {"workspace_id": "1"})[0] == 200
    path = _seed_summary(workspace, "arrival", "The courier was waiting.")
    summary = Workspace(workspace).read(path)
    options = {
        "chapter_id": CHAPTER, "model": MODEL, "draft_mode": "quick", "instruction": "Open by the tower.",
        "context_paths": [path], "context_hashes": {path: summary.sha256},
    }
    status, approved, _ = request(port, "/api/context/preview", options, headers=headers)
    assert status == 200
    (workspace / path).write_bytes((workspace / path).read_bytes() + b"The guard was waiting too.\n")
    status, error, _ = request(port, "/api/context/preview", options, headers=headers)
    assert status == 422 and "context changed" in error["detail"]
    status, stream, _ = request(port, "/api/generations", {"approval_id": approved["approval_id"]}, headers=headers)
    assert status == 200 and "Workspace sources changed" in stream and provider.requests == []

    options.pop("context_hashes")
    previous_url = f"/api/documents?chapter_id={CHAPTER}"
    manuscript = workspace / "chapters/arrival/manuscript.md"
    original = manuscript.read_bytes()
    manuscript.write_bytes(original + b"The scene now ends earlier.")
    status, error, _ = request(port, "/api/context/preview", options, headers=headers)
    assert status == 422 and "summary is stale" in error["detail"]
    assert "stale" in request(port, previous_url, headers=headers)[1]["previous_summary"]["issue"]
    manuscript.write_bytes(original)
    update_metadata(workspace, "chapters/arrival/manuscript.md", canon_status="noncanonical")
    previous = request(port, previous_url, headers=headers)[1]["previous_summary"]
    assert "noncanonical" in previous["issue"] and previous["can_update"] is False
    assert request(port, "/api/context/preview", options, headers=headers)[0] == 422
    project = request(port, "/api/project", headers=headers)[1]
    update_metadata(workspace, "project.md", title="The Harbor Returns")
    status, error, _ = request(port, "/api/context/preview", options | {
        "context_paths": [], "project_sha256": project["sha256"],
    }, headers=headers)
    assert status == 422 and "Project metadata changed" in error["detail"]


def test_insertion_flags_neighbors_and_uses_only_selected_recap_and_opening_notes(api, workspace):
    port, _ = api
    headers = {"X-Novela-Workspace": "1"}
    assert request(port, "/api/workspaces", {"workspace_id": "1"})[0] == 200
    recap_path = _seed_summary(workspace, CHAPTER, "The guard has yet to search the satchel.")
    sources = {path: path.read_bytes() for path in (workspace / "chapters").rglob("*.md")}
    project = request(port, "/api/project", headers=headers)[1]
    status, result, _ = request(port, "/api/chapters", {
        "title": "The Empty Satchel", "position": 2, "project_sha256": project["sha256"],
        "opening_notes": "Open with the satchel still closed.",
    }, headers=headers)
    assert status == 201
    chapter_id = result["chapter_id"]
    assert all(path.read_bytes() == content for path, content in sources.items())
    status, changed, _ = request(port, "/api/project", headers=headers)
    assert status == 200 and changed["context_review_chapters"] == [CHAPTER, "crossing"]
    notes = f"chapters/{chapter_id}/notes.md"
    listing = request(port, f"/api/documents?chapter_id={chapter_id}", headers=headers)[1]
    assert listing["previous_summary"]["path"] == recap_path and listing["previous_summary"]["issue"] is None

    status, preview, _ = request(port, "/api/context/preview", {
        "chapter_id": chapter_id, "model": MODEL, "draft_mode": "quick", "instruction": "Draft the next opening.",
        "context_paths": [recap_path, notes], "project_sha256": changed["sha256"],
    }, headers=headers)
    assert status == 200
    assert [item["path"] for item in preview["manifest"] if item["section"] != "directives"] == [recap_path, notes]
    assert "Open with the satchel still closed." in preview["request_preview"]["messages"][1]["content"]
    status, dismissed, _ = request(port, "/api/project/context-review", {
        "project_sha256": changed["sha256"], "chapter_id": CHAPTER,
    }, method="PUT", headers=headers)
    assert status == 200 and dismissed["chapters"] == ["crossing"]
    assert Workspace(workspace).context_review == ["crossing"]


def test_preview_and_import_only_selected_chapters_in_source_order(api, workspace):
    port, provider = api
    headers = {"X-Novela-Workspace": "1"}
    assert request(port, "/api/workspaces", {"workspace_id": "1"})[0] == 200
    project = request(port, "/api/project", headers=headers)[1]
    unchanged = {path: path.read_bytes() for path in (workspace / "chapters").rglob("*.md")}
    chunks = [
        "A note before the manuscript.\r\n\r\n",
        "# The Bell\r\n\r\nMira rang the bell.\r\n```md\r\n<!-- not a real comment\r\n# A sample heading\r\n```\r\n",
        "# The Boat\r\n\r\nIvo saw a boat.\r\n",
        "# The Gate\r\n\r\nMira closed the gate.\r\n",
    ]
    draft = {"source": "".join(chunks), "split": "heading-1"}
    status, preview, _ = request(port, "/api/chapters/import/preview", draft, headers=headers)
    assert status == 200
    assert [item["title"] for item in preview["chapters"]] == ["Opening material", "The Bell", "The Boat", "The Gate"]
    assert preview["chapters"][1]["line"] == 3
    assert Workspace(workspace).order == ["arrival", CHAPTER, "crossing"]

    commit = draft | {"preview_sha256": preview["preview_sha256"], "selected": [3, 1],
                      "position": 1, "project_sha256": project["sha256"]}
    assert request(port, "/api/chapters/import", commit | {"source": draft["source"] + "Changed."}, headers=headers)[0] == 409
    assert request(port, "/api/chapters/import", commit | {"selected": [-1]}, headers=headers)[0] == 422
    assert request(port, "/api/chapters/import", commit | {"selected": [1, 1]}, headers=headers)[0] == 422
    status, result, _ = request(port, "/api/chapters/import", commit, headers=headers)
    assert status == 201
    ids = result["chapter_ids"]
    loaded = Workspace(workspace)
    assert loaded.order == ["arrival", *ids, CHAPTER, "crossing"]
    assert loaded.context_review == ["arrival", CHAPTER]
    assert [loaded.chapters[item].body for item in ids] == [chunks[1], chunks[3]]
    assert all(loaded.chapters[item].metadata["canon_status"] == "noncanonical"
               and loaded.chapters[item].metadata["status"] == "draft" for item in ids)
    assert all(path.read_bytes() == data for path, data in unchanged.items())
    assert request(port, "/api/chapters/import", commit, headers=headers)[0] == 409
    assert provider.requests == [] and provider.catalog_reads == 0


def test_paragraph_rhythm_preferences_and_reports_are_optional_and_local(api, workspace):
    port, provider = api
    headers = {"X-Novela-Workspace": "1"}
    assert request(port, "/api/workspaces", {"workspace_id": "1"})[0] == 200
    project = request(port, "/api/project", headers=headers)[1]
    assert project["paragraph_rhythm"]["enabled"] is False
    source = {
        "body": "# The Bell\n\nWait.\n\nThe blue lamp burned steadily.\n\n"
                "We left the empty lane\nbefore the bells rang.\n\n```\nUncounted text\n```\n\n- Uncounted list"
    }
    check = "/api/chapters/style-check"
    save = "/api/project/paragraph-rhythm"
    assert request(port, check, source, headers=headers)[0] == 409
    settings = {"enabled": True, "min_words": 4, "max_words": 6}
    assert request(port, save, {
        "project_sha256": project["sha256"], "preference": settings | {"max_words": 1},
    }, method="PUT", headers=headers)[0] == 422
    status, _saved, _ = request(port, save, {
        "project_sha256": project["sha256"], "preference": settings,
    }, method="PUT", headers=headers)
    assert status == 200
    current = request(port, "/api/project", headers=headers)[1]
    assert current["paragraph_rhythm"] == settings
    before = {path: path.read_bytes() for path in workspace.rglob("*.md")}
    status, report, _ = request(port, check, source, headers=headers)
    assert status == 200 and report["paragraphs"] == 3
    assert [(item["line"], item["words"], item["kind"]) for item in report["findings"]] == [(3, 1, "short"), (7, 9, "long")]
    assert before == {path: path.read_bytes() for path in workspace.rglob("*.md")}
    assert request(port, save, {
        "project_sha256": current["sha256"], "preference": settings | {"enabled": False},
    }, method="PUT", headers=headers)[0] == 200
    assert Workspace(workspace).paragraph_rhythm.enabled is False
    assert request(port, check, source, headers=headers)[0] == 409
    assert provider.requests == [] and provider.catalog_reads == 0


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


@pytest.mark.parametrize("reference", [
    "chapters/arrival/manuscript.md",
    "chapters/arrival/original.md",
    "chapters/arrival/summary.md",
    "bible/lore/tide-glass.md",
])
def test_reorder_rejects_newly_future_saved_references(api, workspace, reference):
    port, provider = api
    headers = {"X-Novela-Workspace": "1"}
    assert request(port, "/api/workspaces", {"workspace_id": "1"})[0] == 200
    _seed_summary(workspace, "arrival", "The courier waited.")
    write_document(workspace, "chapters/arrival/original.md", {"status": "canon"})
    update_metadata(workspace, "project.md", context_review_chapters=["arrival"])
    chapter = Workspace(workspace).chapters[CHAPTER]
    metadata = chapter.metadata | {"context": [reference]}
    del metadata["timeline_after"]
    write_document(workspace, chapter.path, metadata, chapter.body)
    assert any(source["path"] == reference for source in preview(port)["manifest"])
    project = request(port, "/api/project")[1]
    before = {path: path.read_bytes() for path in workspace.rglob("*") if path.is_file()}

    move = {"order": [CHAPTER, "arrival", "crossing"], "project_sha256": project["sha256"]}
    status, error, _ = request(port, "/api/project/order", move, method="PUT", headers=headers)
    assert (status, request(port, "/api/project")[1]["context_review_chapters"]) == (422, ["arrival"])
    assert all(value in error["detail"] for value in ("A Light for the Channel", reference, "future", "Remove"))
    assert {path: path.read_bytes() for path in workspace.rglob("*") if path.is_file()} == before
    assert any(source["path"] == reference for source in preview(port)["manifest"])
    assert not provider.requests


def test_reorder_checks_saved_context_of_unmoved_flashback(api, workspace):
    port, _ = api
    headers = {"X-Novela-Workspace": "1"}
    assert request(port, "/api/workspaces", {"workspace_id": "1"})[0] == 200
    reference = "chapters/lantern/manuscript.md"
    chapter = Workspace(workspace).chapters[CHAPTER]
    metadata = chapter.metadata | {"context": []}
    del metadata["timeline_after"]
    write_document(workspace, chapter.path, metadata, chapter.body)
    update_metadata(workspace, "chapters/crossing/manuscript.md", timeline_after="arrival", context=[reference])
    update_metadata(workspace, "project.md", chapter_order=[CHAPTER, "arrival", "crossing"])
    options = {"chapter_id": "crossing", "model": MODEL, "draft_mode": "quick", "instruction": "Open at the harbor."}
    assert request(port, "/api/context/preview", options)[0] == 200

    project = request(port, "/api/project")[1]
    move = {"order": ["arrival", CHAPTER, "crossing"], "project_sha256": project["sha256"]}
    status, error, _ = request(port, "/api/project/order", move, method="PUT", headers=headers)
    assert status == 422 and "The Morning Crossing" in error["detail"] and reference in error["detail"]
    assert request(port, "/api/project")[1] == project
    assert request(port, "/api/context/preview", options)[0] == 200

    move["order"] = [CHAPTER, "crossing", "arrival"]
    status, error, _ = request(port, "/api/project/order", move, method="PUT", headers=headers)
    assert status == 422 and all(text in error["detail"] for text in ("timeline_after", "The Last Delivery", "Choose"))
    assert request(port, "/api/project")[1] == project


@pytest.mark.parametrize("use_recap", [False, True])
def test_safe_reorder_persists_predecessor_review_flags(api, workspace, use_recap):
    port, _ = api
    headers = {"X-Novela-Workspace": "1"}
    assert request(port, "/api/workspaces", {"workspace_id": "1"})[0] == 200
    chapter = Workspace(workspace).chapters[CHAPTER]
    metadata = chapter.metadata | {"context": [], "status": "locked"}
    del metadata["timeline_after"]
    write_document(workspace, chapter.path, metadata, chapter.body)
    for chapter_id, title in (("ending", "The Ending"), ("flashback", "The Flashback")):
        metadata = {"id": chapter_id, "title": title, "status": "draft", "canon_status": "canonical", "context": []}
        if chapter_id == "flashback":
            metadata["timeline_after"] = "arrival"
        write_document(workspace, f"chapters/{chapter_id}/manuscript.md", metadata)
    initial_order = ["arrival", CHAPTER, "crossing", "ending", "flashback"]
    update_metadata(workspace, "project.md", chapter_order=initial_order,
                    use_previous_chapter_summary=use_recap, context_review_chapters=["crossing"])
    recap = _seed_summary(workspace, CHAPTER, "The lantern swung.")
    update_metadata(workspace, "chapters/crossing/manuscript.md", canon_status="canonical")
    stale = _seed_summary(workspace, "crossing", "The courier crossed the harbor.")
    (workspace / "chapters/crossing/manuscript.md").write_text(
        (workspace / "chapters/crossing/manuscript.md").read_text(encoding="utf-8") + "A new line.",
        encoding="utf-8",
    )
    # The stale recap stays earlier but will no longer be the immediate predecessor.
    update_metadata(workspace, "chapters/ending/manuscript.md", context=[stale])
    options = {"chapter_id": "ending", "model": MODEL, "draft_mode": "quick", "instruction": "Close the scene."}
    status, error, _ = request(port, "/api/context/preview", options)
    assert status == 422 and "summary is stale" in error["detail"]
    sources = {path: path.read_bytes() for path in (workspace / "chapters").rglob("*.md")}
    original_project = (workspace / "project.md").read_bytes()
    project = request(port, "/api/project")[1]
    endpoint = "/api/project/order"
    move = {"order": initial_order, "project_sha256": project["sha256"]}
    assert request(port, endpoint, move, method="PUT", headers=headers)[0] == 200
    assert (workspace / "project.md").read_bytes() == original_project

    reordered = ["arrival", "crossing", CHAPTER, "ending", "flashback"]
    assert request(port, endpoint, move | {"order": reordered}, method="PUT", headers=headers)[0] == 200
    assert all(path.read_bytes() == content for path, content in sources.items())
    assert request(port, endpoint, move, method="PUT", headers=headers)[0] == 409
    assert request(port, "/api/workspaces", {"workspace_id": "2"})[0] == 200
    assert request(port, "/api/workspaces", {"workspace_id": "1"})[0] == 200
    changed = request(port, "/api/project")[1]
    assert [item["id"] for item in changed["chapters"]] == reordered
    assert changed["context_review_chapters"] == ["crossing", CHAPTER, "ending"]
    assert changed["use_previous_chapter_summary"] is use_recap
    previous = request(port, "/api/documents?chapter_id=ending")[1]["previous_summary"]
    assert previous["path"] == recap and previous["issue"] is None
    assert request(port, "/api/context/preview", options)[0] == 422
    status, dismissed, _ = request(port, "/api/project/context-review", {
        "project_sha256": changed["sha256"], "chapter_id": "ending",
    }, method="PUT", headers=headers)
    assert status == 200 and dismissed["chapters"] == ["crossing", CHAPTER]

    reviewed = request(port, "/api/project")[1]
    preference = {"project_sha256": reviewed["sha256"], "enabled": not use_recap}
    assert request(port, "/api/project/previous-summary", preference, method="PUT", headers=headers)[0] == 200
    assert request(port, "/api/workspaces", {"workspace_id": "1"})[0] == 200
    assert request(port, "/api/project")[1]["use_previous_chapter_summary"] is not use_recap


def test_reorder_allows_already_stale_recap_and_flags_first_chapter_changes(api, workspace):
    port, _ = api
    headers = {"X-Novela-Workspace": "1"}
    assert request(port, "/api/workspaces", {"workspace_id": "1"})[0] == 200
    recap = _seed_summary(workspace, "arrival", "The courier waited.")
    arrival = workspace / "chapters/arrival/manuscript.md"
    arrival.write_bytes(arrival.read_bytes() + b"The courier left.")
    chapter = Workspace(workspace).chapters[CHAPTER]
    metadata = chapter.metadata | {"context": [recap]}
    del metadata["timeline_after"]
    write_document(workspace, chapter.path, metadata, chapter.body)
    status, error, _ = request(port, "/api/context/preview", {"chapter_id": CHAPTER, "model": MODEL})
    assert status == 422 and "summary is stale" in error["detail"]

    project = request(port, "/api/project")[1]
    move = {"order": [CHAPTER, "arrival", "crossing"], "project_sha256": project["sha256"]}
    assert request(port, "/api/project/order", move, method="PUT", headers=headers)[0] == 200
    assert request(port, "/api/project")[1]["context_review_chapters"] == [CHAPTER, "arrival", "crossing"]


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


def test_last_workspace_survives_restart_and_root_reordering(workspace, tmp_path):
    other = tmp_path / "other"
    shutil.copytree(workspace, other)
    settings = tmp_path / "configuration"
    settings.mkdir()
    with serve(create_app([workspace, other], provider=MockVenice(), settings_dir=settings)) as port:
        assert request(port, "/api/workspaces")[1]["last_workspace_id"] is None
        assert request(port, "/api/workspaces", {"workspace_id": "2"})[0] == 200
        assert request(port, "/api/workspaces", {"workspace_id": "missing"})[0] == 404

    with serve(create_app([other, workspace], provider=MockVenice(), settings_dir=settings)) as port:
        listing = request(port, "/api/workspaces")[1]
        assert listing["active_workspace_id"] is None
        assert listing["last_workspace_id"] == "1"
        assert request(port, "/api/workspaces", {"workspace_id": listing["last_workspace_id"]})[0] == 200

    with serve(create_app([workspace], provider=MockVenice(), settings_dir=settings)) as port:
        assert request(port, "/api/workspaces")[1]["last_workspace_id"] is None


def test_completion_setting_persists_and_invalidates_pending_approvals(workspace, tmp_path, monkeypatch):
    for name in ("NOVELA_COMPLETION_LIMITS_ENABLED", "NOVELA_DEFAULT_COMPLETION_TOKENS"):
        monkeypatch.delenv(name, raising=False)
    provider = MockVenice()
    settings_dir = tmp_path / "configuration"
    settings_dir.mkdir()
    home = str(tmp_path / "fictional-workspaces")
    headers = {"X-Novela-Workspace": "1"}
    draft_options = {"chapter_id": CHAPTER, "model": MODEL}
    ws = Workspace(workspace)
    chapter = ws.chapters["arrival"]
    reviews_options = {"chapter_id": "arrival", "manuscript_sha256": chapter.sha256,
                       "project_sha256": ws.project.sha256, "passes": [{"kind": "dialogue", "model": MODEL}]}
    source = "bible/characters/mira.md"
    analysis_options = {"path": source, "model": MODEL, "start": 0, "end": len(ws.read(source).body.replace("\r\n", "\n"))}

    def preview_request(port, path, options):
        status, prepared, _ = request(port, path, options, headers=headers)
        assert status == 200, prepared
        return prepared

    with serve(create_app([workspace], provider=provider, settings_dir=settings_dir)) as port:
        request(port, "/api/workspaces", {"workspace_id": "1"})
        request(port, "/api/models/refresh", {}, headers=headers)
        initial = request(port, "/api/settings")[1]
        assert initial["completion_limits_enabled"] is False and initial["default_completion_tokens"] == 2048
        draft = preview_request(port, "/api/context/preview", draft_options | {"max_completion_tokens": 655})
        assert {"max_completion_tokens", "max_tokens"}.isdisjoint(draft["request_preview"])
        reviews = preview_request(port, "/api/reviews/preview", reviews_options)
        analysis = preview_request(port, "/api/character-analysis/text/preview", analysis_options)
        update = {"workspace_home": home, "completion_limits_enabled": True, "default_completion_tokens": 1725}
        assert request(port, "/api/settings", update | {"default_completion_tokens": 0}, method="PUT")[0] == 422
        status, state, _ = request(port, "/api/settings", update, method="PUT")
        assert status == 200 and state["completion_limits_enabled"] is True
        for path, old in [("/api/generations", draft), ("/api/reviews", reviews), ("/api/character-analysis", analysis)]:
            status, events, _ = request(port, path, {"approval_id": old["approval_id"]}, headers=headers)
            assert status == 200 and stream_events(events)[0][0] == "error"
        enabled = preview_request(port, "/api/context/preview", draft_options)
        assert enabled["request_preview"]["max_completion_tokens"] == 1725
        assert request(port, "/api/settings", {"workspace_home": home, "default_completion_tokens": 1800},
                       method="PUT")[0] == 200
        status, events, _ = request(port, "/api/generations", {"approval_id": enabled["approval_id"]}, headers=headers)
        assert status == 200 and stream_events(events)[0][0] == "error"

    with serve(create_app([workspace], provider=provider, settings_dir=settings_dir)) as port:
        request(port, "/api/workspaces", {"workspace_id": "1"})
        assert request(port, "/api/settings")[1]["completion_limits_enabled"] is True
        enabled = preview_request(port, "/api/context/preview", draft_options)
        assert enabled["request_preview"]["max_completion_tokens"] == 1800
        assert request(port, "/api/settings", {"workspace_home": home, "completion_limits_enabled": False},
                       method="PUT")[0] == 200
        status, events, _ = request(port, "/api/generations", {"approval_id": enabled["approval_id"]}, headers=headers)
        assert status == 200 and stream_events(events)[0][0] == "error"

    with serve(create_app([workspace], provider=provider, settings_dir=settings_dir)) as port:
        request(port, "/api/workspaces", {"workspace_id": "1"})
        restored = request(port, "/api/settings")[1]
        assert restored["completion_limits_enabled"] is False and restored["default_completion_tokens"] == 1800
        assert request(port, "/api/settings", {"workspace_home": home, "completion_limits_enabled": True},
                       method="PUT")[0] == 200
        enabled = preview_request(port, "/api/context/preview", draft_options)
        assert enabled["request_preview"]["max_completion_tokens"] == 1800
    assert provider.requests == []


def test_settings_save_apply_and_keep_api_key_write_only(tmp_path, monkeypatch):
    from app import providers
    from app.settings import LocalSettings

    transport = Mock()
    response = MagicMock(status=200)
    response.read.return_value = b'{"data":[{"id":"fictional-model"}]}'
    response.__enter__.return_value = response
    transport.return_value.getresponse.return_value = response
    monkeypatch.setattr(providers, "HTTPSConnection", transport)
    monkeypatch.delenv("NOVELA_PROVIDER_URL", raising=False)
    mock_user = tmp_path / "User"
    monkeypatch.setattr(Path, "home", lambda: mock_user)
    monkeypatch.delenv("NOVELA_WORKSPACE_HOME", raising=False)
    monkeypatch.delenv("VENICE_API_KEY", raising=False)
    monkeypatch.delenv("NOVELA_COMPLETION_LIMITS_ENABLED", raising=False)
    monkeypatch.delenv("NOVELA_DEFAULT_COMPLETION_TOKENS", raising=False)
    dot_env = tmp_path / ".env"
    untouched = b"# Fictional test configuration\r\nexport OTHER_SETTING='other value'\r\n"
    dot_env.write_bytes(untouched)
    default_home = mock_user / "Documents" / "Novela"
    new_home = tmp_path / "New workspace's folder"
    fictional_key = "fictional-venice-key"

    with serve(create_app([], settings_dir=tmp_path)) as port:
        status, settings, headers = request(port, "/api/settings")
        assert status == 200 and headers["Cache-Control"] == "no-store"
        assert settings == {
            "workspace_home": str(default_home),
            "default_workspace_home": str(default_home),
            "venice_api_key_configured": False,
            "completion_limits_enabled": False,
            "default_completion_tokens": 2048,
        }
        assert not default_home.exists()
        changes = {"workspace_home": str(new_home), "venice_api_key": fictional_key}
        assert request(port, "/api/settings", changes, method="PUT", headers={"Origin": "http://example.test"})[0] == 403
        assert request(port, "/api/settings", changes | {"workspace_home": "relative"}, method="PUT")[0] == 422
        status, invalid, _ = request(port, "/api/settings", changes | {"unknown": fictional_key}, method="PUT")
        assert status == 422 and fictional_key not in str(invalid)
        assert dot_env.read_bytes() == untouched

        status, listing, _ = request(port, "/api/settings", changes, method="PUT")
        assert status == 200 and listing["can_create"]
        assert fictional_key not in str(listing)
        settings = request(port, "/api/settings")[1]
        assert settings["venice_api_key_configured"] and fictional_key not in str(settings)
        assert dot_env.read_bytes().startswith(untouched)
        assert LocalSettings(tmp_path).environment["VENICE_API_KEY"] == fictional_key
        assert LocalSettings(tmp_path).environment["NOVELA_WORKSPACE_HOME"] == str(new_home)

        status, created, _ = request(port, "/api/workspaces/create", {"title": "A fictional novel"})
        assert status == 201
        assert (new_home / created["workspace_id"] / "project.md").is_file()
        transport.assert_not_called()
        assert request(port, "/api/models/refresh", {})[0] == 200
        transport.return_value.request.assert_called_once_with(
            "GET", "/api/v1/models?type=text", body=None,
            headers={"Accept": "application/json", "Authorization": f"Bearer {fictional_key}"},
        )

    with serve(create_app([], provider=MockVenice(), settings_dir=tmp_path)) as port:
        assert request(port, "/api/workspaces")[1]["last_workspace_id"] == created["workspace_id"]
        assert request(port, "/api/workspaces", created)[0] == 200
        changes = {"workspace_home": str(default_home)}
        status, listing, _ = request(port, "/api/settings", changes, method="PUT")
        assert status == 200 and listing["active_workspace_id"] is None and listing["workspaces"] == []
        assert LocalSettings(tmp_path).environment["VENICE_API_KEY"] == fictional_key
        assert request(port, "/api/settings", changes | {"venice_api_key": ""}, method="PUT")[0] == 200
        assert request(port, "/api/settings")[1]["venice_api_key_configured"] is False
        assert dot_env.read_bytes().startswith(untouched)


def test_remove_chapter_guards_and_recovery(api, workspace):
    port, _ = api
    request(port, "/api/workspaces", {"workspace_id": "1"})
    headers = {"X-Novela-Workspace": "1"}

    def remove(chapter_id, **overrides):
        current = Workspace(workspace)
        data = {"project_sha256": current.project.sha256,
                "manuscript_sha256": current.chapters[chapter_id].sha256}
        return request(port, f"/api/chapters/{chapter_id}/remove", data | overrides, headers=headers)[:2]

    update_metadata(workspace, "project.md", context_review_chapters=["lantern"])
    original = (workspace / "project.md").read_bytes()
    assert remove("arrival")[0] == 422
    assert remove("crossing")[0] == 422
    assert remove("lantern", manuscript_sha256="0" * 64)[0] == 409
    assert remove("lantern", project_sha256="0" * 64)[0] == 409
    path = "chapters/crossing/manuscript.md"
    update_metadata(workspace, path, context=["chapters/lantern/manuscript.md"])
    assert "context" in remove("lantern")[1]["detail"]
    update_metadata(workspace, path, context=[], timeline_after="lantern")
    assert "timeline_after" in remove("lantern")[1]["detail"]
    assert (workspace / "project.md").read_bytes() == original

    update_metadata(workspace, path, timeline_after="arrival")
    manuscript = workspace / "chapters/lantern/manuscript.md"
    saved = manuscript.read_bytes()
    assert remove("lantern") == (200, {"chapter_id": "crossing"})
    assert manuscript.read_bytes() == saved
    assert request(port, "/api/chapters/lantern")[0] == 404
    assert Workspace(workspace).context_review == []
    update_metadata(workspace, "bible/lore/later-discovery.md", available_after="arrival")
    assert remove("crossing") == (200, {"chapter_id": "arrival"})
    update_metadata(workspace, "chapters/arrival/manuscript.md", status="draft")
    assert "at least one" in remove("arrival")[1]["detail"]


@pytest.mark.parametrize("path", ["bible/lore/reed-song.md", "bible/characters/guide.md", "bible/raw-note.md"])
def test_remove_bible_entry_archives_exact_bytes(api, workspace, path):
    port, provider = api
    request(port, "/api/workspaces", {"workspace_id": "1"})
    headers = {"X-Novela-Workspace": "1"}
    original = b"---\r\ntitle: Reed song\r\nstatus: draft\r\n---\r\nA fictional reference.\r\n"
    if path == "bible/raw-note.md":
        original = b"---\r\ntitle: [incomplete\r\n---\r\nA fictional raw entry.\r\n"
    target = workspace / path
    target.write_bytes(original)
    project_hash = Workspace(workspace).project.sha256
    data = {"path": path, "sha256": sha256(original).hexdigest(), "project_sha256": project_hash}
    route = "/api/bible/remove"
    listing = "/api/documents?chapter_id=" + CHAPTER

    assert request(port, route, data)[0] == 409
    assert request(port, route, data | {"sha256": "0" * 64}, headers=headers)[0] == 409
    assert request(port, route, data | {"project_sha256": "0" * 64}, headers=headers)[0] == 409
    assert request(port, route, data | {"path": "bible/../project.md"}, headers=headers)[0] == 422
    assert not (workspace / ".novela-trash").exists()
    assert any(item["path"] == path for item in request(port, listing)[1]["documents"])

    draft = preview(port)
    status, result, _ = request(port, route, data, headers=headers)
    assert status == 200
    archive = workspace / result["archive_path"]
    assert archive.is_relative_to(workspace / ".novela-trash")
    assert archive.as_posix().endswith("/" + path) and archive.read_bytes() == original
    assert not target.exists()
    assert all(item["path"] != path for item in request(port, listing)[1]["documents"])
    assert request(port, route, data, headers=headers)[0] == 422
    status, stream, _ = request(port, "/api/generations", {"approval_id": draft["approval_id"]}, headers=headers)
    assert status == 200 and "Approve the current draft preview" in stream and provider.requests == []
    archive.rename(target)
    assert any(item["path"] == path for item in request(port, listing)[1]["documents"])


def test_remove_bible_entry_requires_resolving_saved_references(api, workspace):
    port, _ = api
    request(port, "/api/workspaces", {"workspace_id": "1"})
    headers = {"X-Novela-Workspace": "1"}
    path = "bible/characters/guide.md"
    write_document(workspace, path, {"title": "Guide", "status": "draft"})
    manuscript = f"chapters/{CHAPTER}/manuscript.md"
    update_metadata(workspace, manuscript, context=[path])

    def remove():
        current = Workspace(workspace)
        data = {"path": path, "sha256": current.read(path).sha256, "project_sha256": current.project.sha256}
        status, body, _ = request(port, "/api/bible/remove", data, headers=headers)
        assert status == 422
        return body["detail"]

    assert "saved context" in remove()
    update_metadata(workspace, manuscript, context=[])
    linked = "bible/lore/reed-song.md"
    write_document(workspace, linked, {"title": "Reed song", "status": "draft", "updates_entry": path})
    assert "dated lore" in remove()
    update_metadata(workspace, linked, updates_entry=None)
    write_document(workspace, "bible/characters/friend.md", {"title": "Friend", "status": "draft",
        "character_history": {"changes": [{"id": "alliance", "chapter_id": CHAPTER, "kind": "relationship",
                                           "label": "alliance", "value": "allies", "other_path": path}]}})
    assert "character relationships" in remove()
    assert (workspace / path).is_file() and not (workspace / ".novela-trash").exists()


def test_remove_inserted_chapter_marks_successor(workspace):
    chapter_id = Workspace(workspace).insert_chapter("Interlude", 2)
    update_metadata(workspace, "project.md", context_review_chapters=[chapter_id])
    assert Workspace(workspace).remove_chapter(chapter_id) == "crossing"
    assert Workspace(workspace).context_review == ["crossing"]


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


@pytest.mark.parametrize(("operation", "changed"), [
    ("continue", None), ("continue", "edited"), ("continue", "cleared"), ("revise", None), ("revise", "edited"),
])
def test_generation_modes_and_history(api, workspace, operation, changed):
    port, provider = api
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
    manuscript = workspace / "chapters" / CHAPTER / "manuscript.md"
    original = manuscript.read_bytes()
    assert request(port, run + "/reject", {}, headers=headers)[0] == 200
    assert request(port, run + "/accept", {}, headers=headers)[0] == 409
    for _ in range(2):
        status, restored, _ = request(port, run + "/restore", {}, headers=headers)
        assert status == 200 and "rejected_at" not in restored
    assert request(port, run, headers=headers)[1]["candidate"] == candidate
    history = request(port, f"/api/generations?chapter_id={CHAPTER}", headers=headers)[1]["runs"]
    assert "rejected_at" not in history[0]
    assert manuscript.read_bytes() == original
    backup = workspace / "runs" / result["run_id"] / "previous.md"
    assert not backup.exists()
    if changed is not None:
        body = "A revised opening.\r\nAn author ending." if changed == "edited" else ""
        latest = request(port, path, headers=headers)[1]["manuscript"]
        edit = {"sha256": latest["sha256"], "body": body, "title": "Updated chapter title"}
        assert request(port, path, edit, method="PUT", headers=headers)[0] == 200
    current = manuscript.read_bytes()
    status, accepted, _ = request(port, run + "/accept", {}, headers=headers)
    if operation == "revise" and changed:
        assert status == 409 and "manuscript changed" in accepted["detail"]
        assert manuscript.read_bytes() == current and not backup.exists()
        return
    assert status == 200
    assert backup.read_bytes() == current
    assert request(port, run + "/restore", {}, headers=headers)[0] == 409
    assert request(port, run + "/accept", {}, headers=headers)[0] == 409
    if operation == "continue":
        expected = body + "\r\n\r\n" + candidate if body else candidate
    else:
        expected = body.replace("Selected prose.", candidate)
    outcome = request(port, path, headers=headers)[1]["manuscript"]
    assert outcome["body"] == expected
    if changed:
        assert outcome["metadata"]["title"] == "Updated chapter title"
    assert len(provider.requests) == 1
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


def test_continuity_callback_and_historical_boundary(api, workspace):
    from app.chapter_records import body_digest

    port, provider = api
    request(port, "/api/workspaces", {"workspace_id": "1"})
    headers = {"X-Novela-Workspace": "1"}
    order = ["chapter-3", "chapter-40", "chapter-60", "chapter-79", "chapter-80", "flashback", "imported"]
    update_metadata(workspace, "project.md", chapter_order=order, shared_directives=[])
    quote = "I’ll return the key before the tide turns."
    source = "🌊 日本語\r\n" + quote + "\r\n\r\nMira said, " + quote + "\r\n"
    correction = "Ivo received the key at dawn."
    bodies = {"chapter-3": source, "chapter-60": correction, "chapter-79": "Ivo waited by the harbor."}
    for chapter in order:
        path = f"chapters/{chapter}/manuscript.md"
        metadata = {"id": chapter, "title": chapter, "status": "draft" if chapter == "chapter-80" else "locked",
                    "canon_status": "noncanonical" if chapter == "imported" else "canonical", "context": []}
        if chapter == "flashback":
            metadata["timeline_after"] = "chapter-40"
        write_document(workspace, path, metadata, bodies.get(chapter, "Mira walked.\n"))
        if chapter == "chapter-3":
            target = workspace / path
            front = target.read_bytes().split(b"---", 2)
            target.write_bytes(b"---".join(front[:2]) + b"---\r\n" + source.encode("utf-8"))
    assert not list(workspace.glob("chapters/*/continuity.md"))

    def save(chapter, evidence, start, occurrence_source, **detail):
        route = f"/api/chapters/{chapter}/continuity"
        body = Workspace(workspace).chapters[chapter].body
        index = len(occurrence_source[:start].replace("\r\n", "\n"))
        response = request(port, route, {
            "sha256": None, "source_body_sha256": body_digest(body),
            "selection": [index, index + len(evidence)], "detail": {"evidence": evidence, **detail},
        }, method="PUT", headers=headers)
        assert response[0] == 200, response[1]
        return response[1]["id"]

    options = {"chapter_id": "chapter-80", "model": MODEL, "instruction": "Ivo meets Mira at the harbor.",
               "draft_mode": "quick", "context_paths": []}
    def draft(**fields):
        response = request(port, "/api/context/preview", options | fields)
        assert response[0] == 200, response[1]
        return response[1]

    first = draft()
    original = Workspace(workspace).chapters["chapter-3"].body
    identifier = save("chapter-3", quote, original.rindex(quote), original, kind="promise",
                      subjects=["Mira", "Ivo"], private_note="private secret marker", knowledge="belief", knowers=["Mira"])
    assert Workspace(workspace).chapters["chapter-3"].body == original
    save("chapter-60", correction, 0, correction, kind="promise", subjects=["Ivo"],
         development="fulfillment", origin_chapter="chapter-3", origin_id=identifier)
    summary_source = Workspace(workspace).chapters["chapter-79"].body
    recap = "chapters/chapter-79/summary.md"
    write_document(workspace, recap, {"source_body_sha256": body_digest(summary_source)}, "Ivo waited by the harbor.")

    def discover(chapter):
        status, body, _ = request(port, f"/api/chapters/{chapter}/continuity",
                                  {"instruction": options["instruction"], "summaries": [recap]}, headers=headers)
        assert status == 200, body
        return body

    old = discover("chapter-40")["suggestions"]
    assert [row["status"] for row in old] == ["open"]
    later = discover("chapter-80")["suggestions"]
    assert later[0]["status"] == "fulfillment"
    assert later[0]["occurrence"] == 2 and later[0]["paragraph"].startswith("Mira said")
    reordered = order[:]
    reordered.remove("flashback")
    reordered.insert(4, "flashback")
    project = Workspace(workspace).project.sha256
    assert request(port, "/api/project/order", {"project_sha256": project, "order": reordered},
                   method="PUT", headers=headers)[0] == 200
    assert [row["status"] for row in discover("flashback")["suggestions"]] == ["open"]
    imported_body = Workspace(workspace).chapters["imported"].body
    imported_id = save("imported", "Mira walked.", 0, imported_body, subjects=["Mira"])
    reordered.remove("imported")
    reordered.insert(1, "imported")
    project = Workspace(workspace).project.sha256
    assert request(port, "/api/project/order", {"project_sha256": project, "order": reordered},
                   method="PUT", headers=headers)[0] == 200
    imported_results = discover("chapter-80")
    assert any(row["id"] == imported_id and not row["eligible"] for row in imported_results["records"])
    assert all(row["id"] != imported_id for row in imported_results["suggestions"])
    damaged = workspace / "chapters/chapter-40/continuity.md"
    damaged.write_text("---\nitems: broken\n---\n", encoding="utf-8")
    assert discover("chapter-80")["issues"]
    choice = {key: later[0][key] for key in ("chapter_id", "id", "sha256", "source_body_sha256")}
    chosen = draft(continuity=[choice], context_paths=[recap])
    payload = chosen["request_preview"]
    user_message = payload["messages"][1]["content"]
    excerpt, = json.loads(user_message.split("Continuity excerpts:\n")[1].split("\n\n", 1)[0])
    assert excerpt == {"type": "excerpt", "title": "chapter-3", "text": quote,
                       "knowledge": "belief", "knowers": ["Mira"]}
    assert "chapters/chapter-3/continuity.md" not in user_message
    assert chosen["manifest"][-1]["path"] == "chapters/chapter-3/continuity.md"
    assert "Ivo waited by the harbor." in user_message
    assert correction not in str(payload) and "private secret marker" not in str(payload)
    paragraph = draft(continuity=[choice | {"excerpt": "paragraph"}])
    assert "Mira said, " + quote in str(paragraph["request_preview"])
    assert draft(continuity=[])["request_preview"] == first["request_preview"]
    assert provider.requests == []
    approved = draft(continuity=[choice])
    status, body, _ = request(port, "/api/generations", {"approval_id": approved["approval_id"]}, headers=headers)
    assert status == 200 and stream_events(body)[-1][1]["status"] == "completed"
    assert [outbound.payload() for outbound in provider.requests] == [approved["request_preview"]]
    manuscript = workspace / "chapters/chapter-3/manuscript.md"
    pending = draft(continuity=[choice])
    manuscript.write_bytes(manuscript.read_bytes() + b"\r\nChanged.")
    assert discover("chapter-80")["records"][0]["stale"]
    status, body, _ = request(port, "/api/generations", {"approval_id": pending["approval_id"]}, headers=headers)
    assert status == 200 and stream_events(body)[-1][0] == "error"
    assert len(provider.requests) == 1
    run_id = next(iter((workspace / "runs").iterdir())).name
    update_metadata(workspace, "chapters/chapter-80/manuscript.md", status="locked")
    assert request(port, "/api/generations/" + run_id + "/accept", {}, headers=headers)[0] == 409


def test_continuity_proposals_and_manual_recap_binding(api, workspace):
    from app.chapter_records import body_digest

    port, provider = api
    request(port, "/api/workspaces", {"workspace_id": "1"})
    headers = {"X-Novela-Workspace": "1"}
    target = workspace / "chapters" / CHAPTER / "manuscript.md"
    target.write_bytes(target.read_bytes() + b"\nMira watched the tide.\n")
    chapter = Workspace(workspace).chapters[CHAPTER]
    path = f"/api/chapters/{CHAPTER}/record"
    prose = "Mira watched the tide."
    reply = {"events": ["Mira waits"], "ending_state": "Near the harbor", "unresolved": [], "lore_suggestions": [],
             "continuity_proposals": [{"evidence": prose, "description": "A marked detail"}]}
    provider.events = [TextDelta(json.dumps(reply)), CompletionResult("completed", MODEL, MODEL, "stop", None, None, None)]
    opts = {"model": MODEL, "source_body_sha256": body_digest(chapter.body), "propose_continuity": True}
    status, approval, _ = request(port, path + "/preview", opts, headers=headers)
    assert status == 200, approval
    assert "continuity_proposals" in approval["request_preview"]["messages"][0]["content"]
    assert provider.requests == []
    result = request(port, "/api/generations", {"approval_id": approval["approval_id"]}, headers=headers)[1]
    assert stream_events(result)[-1][1]["status"] == "completed"
    record = request(port, path, headers=headers)[1]
    assert record["continuity_proposals"][0]["evidence"] == prose
    assert len(provider.requests) == 1
    corrupt_reply = reply | {"continuity_proposals": [{"evidence": "Invented passage."}]}
    provider.events = [TextDelta(json.dumps(corrupt_reply)), CompletionResult("completed", MODEL, MODEL, "stop", None, None, None)]
    bad = request(port, path + "/preview", opts | {"regenerate": True}, headers=headers)[1]
    regenerated = request(port, "/api/generations", {"approval_id": bad["approval_id"]}, headers=headers)[1]
    assert stream_events(regenerated)[-1][1]["status"] == "completed"
    record = request(port, path, headers=headers)[1]
    assert not record.get("continuity_proposals") and record["omitted_continuity_proposals"] == 1
    manuscript = workspace / chapter.path
    manuscript.write_bytes(manuscript.read_bytes() + b"!\n")
    updated = Workspace(workspace).chapters[CHAPTER]
    edit = {"sha256": record["summary"]["sha256"], "body": record["summary"]["body"],
            "confirm_body_sha256": body_digest(updated.body)}
    assert request(port, path, edit | {"confirm_body_sha256": opts["source_body_sha256"]},
                   method="PUT", headers=headers)[0] == 409
    repaired = request(port, path, edit, method="PUT", headers=headers)[1]
    assert repaired["stale"] is False
    assert not repaired.get("continuity_proposals") and len(provider.requests) == 2


@pytest.mark.parametrize("outcome", ["completed", "provider_error", "cancelled"])
def test_editorial_stream_reports_saved_passes_during_batch(api, workspace, outcome):
    from app.providers import ModelInfo, ProviderError, TokenUsage

    port, provider = api
    request(port, "/api/workspaces", {"workspace_id": "1"})
    headers = {"X-Novela-Workspace": "1"}
    quote = "Mira lowered the lantern."
    chapter = Workspace(workspace).chapters[CHAPTER]
    write_document(workspace, chapter.path, chapter.metadata, quote + "\n")
    ws = Workspace(workspace)
    options = {"chapter_id": CHAPTER, "manuscript_sha256": ws.chapters[CHAPTER].sha256,
               "project_sha256": ws.project.sha256,
               "passes": [{"kind": kind, "model": MODEL} for kind in ("dialogue", "continuity", "sequencing")]}
    provider.catalog = [ModelInfo(MODEL, context_capacity=32000, pricing_usd_per_million={"input": 2, "output": 3})]
    feedback = (f"## Finding 1\nPriority: HIGH\nPassage: {quote}\n"
                "Editorial comment: Clarify her response.\nSuggested fix: Add a line of dialogue.")
    partial_feedback = "Mira’s reaction to the lantern deserves more space."
    usage = TokenUsage(100, 24, total_tokens=124, reasoning_tokens=12)
    second_started, release = Event(), Event()

    def send(prepared):
        provider.requests.append(prepared)
        position = len(provider.requests)
        if position == 2:
            if outcome == "cancelled":
                yield TextDelta(partial_feedback)
            second_started.set()
            assert release.wait(5)
            if outcome == "provider_error":
                raise ProviderError("The provider rate-limited the request.", http_status=429)
        if position != 2 or outcome != "cancelled":
            yield TextDelta(feedback if position == 1 else "No findings.")
        yield CompletionResult("completed", MODEL, MODEL, "stop", usage, None, None)

    provider.stream_completion = send
    status, preview, _ = request(port, "/api/reviews/preview", options, headers=headers)
    assert status == 200, preview
    assert not provider.requests

    connection = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request("POST", "/api/reviews", json.dumps({"approval_id": preview["approval_id"]}),
                           headers | {"Content-Type": "application/json"})
        response = connection.getresponse()
        assert response.status == 200

        def next_event():
            raw = response.readline() + response.readline() + response.readline()
            return stream_events(raw.decode("utf-8"))[0]

        event, started = next_event()
        assert event == "start"
        run_id = started["run_id"]
        assert next_event() == ("review_progress", {"kind": "dialogue", "status": "running"})
        event, first = next_event()
        assert event == "review_progress" and first["status"] == "completed"
        assert first["findings"][0]["quote"] == quote
        assert first["original_feedback"] == feedback
        assert first["usage"]["total_tokens"] == 124 and first["usage"]["reasoning_tokens"] == 12
        assert first["resolved_model"] == MODEL
        assert first["estimated_cost_usd"] == pytest.approx(0.000272)
        assert next_event() == ("review_progress", {"kind": "continuity", "status": "running"})
        assert second_started.wait(2)
        saved = request(port, "/api/reviews?chapter_id=" + CHAPTER, headers=headers)[1]["batches"][0]
        assert saved["status"] == "running"
        assert saved["passes"][0] == first
        assert [row["status"] for row in saved["passes"]] == ["completed", "running", "queued"]
        assert len(provider.requests) == 2
        if outcome == "cancelled":
            assert request(port, f"/api/generations/{run_id}/cancel", {}, headers=headers)[0] == 202
        release.set()
        remaining = stream_events(response.read().decode("utf-8"))
    finally:
        release.set()
        connection.close()

    event, batch = remaining[-1]
    assert event == "done"
    assert batch["passes"][0] == first
    assert remaining[0] == ("review_progress", batch["passes"][1])
    assert batch["status"] == ("completed" if outcome == "completed" else "partial")
    if outcome == "cancelled":
        assert len(remaining) == 2 and len(provider.requests) == 2
        assert [row["status"] for row in batch["passes"][1:]] == ["cancelled", "cancelled"]
        assert batch["passes"][1]["original_feedback"] == partial_feedback
    else:
        assert remaining[1] == ("review_progress", {"kind": "sequencing", "status": "running"})
        assert remaining[2] == ("review_progress", batch["passes"][2])
        assert batch["passes"][2]["status"] == "completed" and batch["passes"][2]["findings"] == []
        assert len(provider.requests) == 3
        if outcome == "provider_error":
            assert batch["passes"][1]["status"] == "failed"
            assert batch["passes"][1]["error"]["message"] == "The provider rate-limited the request."
        else:
            assert batch["passes"][1]["status"] == "completed" and batch["passes"][1]["findings"] == []


def test_mocked_editorial_batch_retry_and_passage_acceptance(api, workspace):
    from app.providers import TokenUsage

    port, provider = api
    request(port, "/api/workspaces", {"workspace_id": "1"})
    headers = {"X-Novela-Workspace": "1"}
    path = f"/api/chapters/{CHAPTER}"
    target = workspace / "chapters" / CHAPTER / "manuscript.md"
    original_chapter = Workspace(workspace).chapters[CHAPTER]
    front = target.read_bytes()[:-len(original_chapter.body.encode("utf-8"))]
    quote = "Ivo slipped the key into his pocket."
    evidence = "Mira kept the brass key in her closed fist."
    body = "Do not regenerate this line. " + "🌊 日本語 " * 90 + "\r\n\r\n" + evidence + "\r\n" + quote + "\r\nOther prose.\r\n"
    original = front + body.encode("utf-8")
    target.write_bytes(original)
    ws = Workspace(workspace)
    opts = {"chapter_id": CHAPTER, "manuscript_sha256": ws.chapters[CHAPTER].sha256,
            "project_sha256": ws.project.sha256,
            "passes": [{"kind": kind, "model": MODEL} for kind in ("dialogue", "continuity", "sequencing")]}
    harbor = "bible/locations/harbor.md"
    opts["passes"][1]["context_paths"] = [harbor]
    feedback = f"""## Finding 1
Priority: HIGH
### Passage
> {quote}
### Editorial comment
Show the transfer.
### Evidence
> {evidence}
### Suggested fix
Have Mira hand Ivo the key.

## Finding 2
Priority: LOW
Passage: 日本語
Editorial comment: Repeated phrase.
Evidence: Invented supporting quote.
Suggested fix: Change the repetition.
"""
    unstructured = "The dialogue reads naturally. Clarify why Ivo hesitates."
    usage = TokenUsage(100, 24, reasoning_tokens=12)

    def complete(selected):
        return [TextDelta(selected), CompletionResult("completed", MODEL, MODEL, "stop", usage, None, None)]

    def send(prepared):
        provider.requests.append(prepared)
        system = prepared.payload()["messages"][0]["content"]
        if system.startswith("Check dialogue"):
            yield from complete(unstructured)
        elif system.startswith("Check lore"):
            yield from complete(feedback)
        elif system.startswith("Trace entrances"):
            yield from complete("No findings.")
        else:
            yield from complete("Mira handed Ivo the key.\nHe put it in his pocket.")

    provider.stream_completion = send
    status, preview, _ = request(port, "/api/reviews/preview", opts, headers=headers)
    assert status == 200, preview
    assert preview["estimated_cost_usd"] is None and len(preview["unpriced_passes"]) == 3
    assert provider.requests == []
    payloads = [item["request_preview"] for item in preview["passes"]]
    assert [json.loads(item["messages"][1]["content"]) for item in payloads] == [
        {"chapter": body, "evidence": []},
        {"chapter": body, "evidence": [{"source": harbor, "text": ws.read(harbor).body}]},
        {"chapter": body, "evidence": []},
    ]
    assert len({item["messages"][0]["content"] for item in payloads}) == 3

    def run(prepared, route="/api/reviews"):
        status, response, _ = request(port, route, {"approval_id": prepared["approval_id"]}, headers=headers)
        assert status == 200, response
        return stream_events(response)[-1]

    event, batch = run(preview)
    assert event == "done" and batch["status"] == "completed_with_unparsed_feedback"
    assert [item.payload() for item in provider.requests] == payloads
    assert "Show the transfer." not in str(payloads)
    assert [row["status"] for row in batch["passes"]] == ["completed_with_unparsed_feedback", "completed", "completed"]
    assert batch["passes"][0]["original_feedback"] == unstructured
    assert batch["passes"][1]["original_feedback"] == feedback
    assert batch["retryable_passes"] == ["dialogue"]
    assert batch["passes"][0]["usage"]["reasoning_tokens"] == 12
    assert not batch["passes"][2]["findings"]
    assert run(preview)[0] == "error"
    assert len(provider.requests) == 3
    assert request(port, "/api/generations?chapter_id=" + CHAPTER, headers=headers)[1]["runs"] == []
    assert request(port, "/api/generations/" + batch["run_id"] + "/accept", {}, headers=headers)[0] == 404
    assert "payload" not in (workspace / "runs" / batch["run_id"] / "request.json").read_text(encoding="utf-8").replace("payload_sha256", "")
    assert target.read_bytes() == original

    def send_retry(prepared):
        provider.requests.append(prepared)
        yield from complete("No findings.")

    retry_opts = opts | {"passes": opts["passes"][:1], "retry_batch_id": batch["run_id"]}
    status, retry, _ = request(port, "/api/reviews/preview", retry_opts, headers=headers)
    assert status == 200, retry
    provider.stream_completion = send_retry
    assert run(retry)[1]["status"] == "completed"
    assert request(port, "/api/reviews/preview", retry_opts, headers=headers)[0] == 409
    assert len(provider.requests) == 4

    finding = batch["passes"][1]["findings"][0]
    assert finding["evidence_verified"] and finding["location"] == "exact"
    ambiguous = batch["passes"][1]["findings"][1]
    assert not ambiguous["evidence_verified"] and ambiguous["location"] == "ambiguous" and ambiguous["span"] is None
    assert request(port, "/api/reviews/" + batch["run_id"] + "/findings/" + ambiguous["id"],
                   {"decision": "selected"}, method="PUT", headers=headers)[0] == 422
    decision_path = "/api/reviews/" + batch["run_id"] + "/findings/" + finding["id"]
    for decision in ("dismissed", "manual", "selected"):
        status, saved, _ = request(port, decision_path, {"decision": decision}, method="PUT", headers=headers)
        assert status == 200, saved
        assert saved["passes"][1]["findings"][0]["decision"] == decision
        assert target.read_bytes() == original

    revision_opts = {"batch_id": batch["run_id"], "finding_ids": [finding["id"]], "model": MODEL,
                     "manuscript_sha256": opts["manuscript_sha256"], "project_sha256": ws.project.sha256,
                     "instruction": "Show the handoff."}
    provider.stream_completion = send
    for accept in (False, True):
        status, revision, _ = request(port, "/api/reviews/revision/preview", revision_opts, headers=headers)
        assert status == 200, revision
        outgoing = revision["request_preview"]["messages"][1]["content"]
        payload = revision["request_preview"]
        assert {"temperature", "top_p", "seed", "reasoning_effort", "response_format"}.isdisjoint(payload)
        assert payload["venice_parameters"]["include_venice_system_prompt"] is False
        assert "Do not regenerate" not in outgoing and quote in outgoing
        assert "Show the transfer." in outgoing
        event, replacement = run(revision, "/api/generations")
        assert event == "done" and replacement["status"] == "completed"
        assert provider.requests[-1].payload() == payload
        assert target.read_bytes() == original
        command = "accept" if accept else "reject"
        status, changed, _ = request(port, "/api/generations/" + replacement["run_id"] + "/" + command, {}, headers=headers)
        assert status == 200, changed
        if not accept:
            assert target.read_bytes() == original
    assert target.read_bytes() == original.replace(quote.encode(), b"Mira handed Ivo the key.\r\nHe put it in his pocket.")
    assert (workspace / "runs" / replacement["run_id"] / "previous.md").read_bytes() == original
    batches = request(port, "/api/reviews?chapter_id=" + CHAPTER, headers=headers)[1]["batches"]
    assert all(value["stale"] for value in batches)
    status, addressed, _ = request(port, decision_path, {"decision": "addressed"}, method="PUT", headers=headers)
    assert status == 200, addressed
    assert addressed["stale"] and addressed["passes"][1]["findings"][0]["decision"] == "addressed"
    listed = request(port, "/api/reviews?chapter_id=" + CHAPTER, headers=headers)[1]["batches"]
    assert next(value for value in listed if value["run_id"] == batch["run_id"])["passes"][1]["findings"][0]["decision"] == "addressed"
    reloaded = next(value for value in listed if value["run_id"] == batch["run_id"])
    assert [row["original_feedback"] for row in reloaded["passes"]] == [unstructured, feedback, "No findings."]
    assert not reloaded["retryable_passes"]
    assert target.read_bytes() == original.replace(quote.encode(), b"Mira handed Ivo the key.\r\nHe put it in his pocket.")
    saved = request(port, path, headers=headers)[1]
    locked = request(port, path, {"status": "locked", "sha256": saved["manuscript"]["sha256"]},
                     method="PUT", headers=headers)[1]
    assert locked["manuscript"]["metadata"]["status"] == "locked"
    assert len(provider.requests) == 6


@pytest.mark.parametrize(("operation", "expected"), [
    ("draft", "New line."), ("continue", "First line.\n\nNew line."), ("revise", "New line. line."),
])
def test_review_reconstructs_full_candidates_without_accepting(api, workspace, operation, expected):
    port, provider = api
    request(port, "/api/workspaces", {"workspace_id": "1"})
    headers = {"X-Novela-Workspace": "1"}
    target = workspace / "chapters" / CHAPTER / "manuscript.md"
    initial = Workspace(workspace).chapters[CHAPTER]
    original = target.read_bytes()[:-len(initial.body.encode())] + b"First line."
    target.write_bytes(original)
    provider.events = [TextDelta("New line."), CompletionResult("completed", MODEL, MODEL, "stop", None, None, None)]
    opts = {"chapter_id": CHAPTER, "model": MODEL, "instruction": "Write new prose.",
            "operation": operation, "draft_mode": "quick", "context_paths": []}
    if operation == "revise":
        opts["selection"] = [0, 5]
    approval = request(port, "/api/context/preview", opts, headers=headers)[1]
    _, data, _ = request(port, "/api/generations", {"approval_id": approval["approval_id"]}, headers=headers)
    result = stream_events(data)[-1][1]
    candidate_id = result["run_id"]
    source = request(port, f"/api/reviews/source?chapter_id={CHAPTER}&candidate_id={candidate_id}", headers=headers)[1]
    assert source["body"] == expected
    assert source["creative_model"] == MODEL
    assert target.read_bytes() == original
    form = {"chapter_id": CHAPTER, "manuscript_sha256": source["manuscript_sha256"], "project_sha256": source["project_sha256"],
            "candidate_id": candidate_id, "passes": [{"kind": "continuity", "model": MODEL}]}
    preview = request(port, "/api/reviews/preview", form, headers=headers)[1]
    assert json.loads(preview["passes"][0]["request_preview"]["messages"][1]["content"])["chapter"] == expected
    provider.events = [TextDelta('{"findings":[]}'), CompletionResult("completed", MODEL, MODEL, "stop", None, None, None)]
    _, data, _ = request(port, "/api/reviews", {"approval_id": preview["approval_id"]}, headers=headers)
    reviewed = stream_events(data)[-1][1]
    assert not reviewed["revision_ready"] and not reviewed["stale"]
    assert target.read_bytes() == original
    status, _, _ = request(port, "/api/generations/" + candidate_id + "/accept", {}, headers=headers)
    assert status == 200
    batches = request(port, "/api/reviews?chapter_id=" + CHAPTER, headers=headers)[1]["batches"]
    assert batches[0]["revision_ready"] and not batches[0]["stale"]
    assert len(provider.requests) == 2
