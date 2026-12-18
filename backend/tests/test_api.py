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


def test_workspace_to_accepted_draft_through_http(api, workspace):
    port, provider = api
    assert request(port, "/api/project")[0] == 409
    status, listing, headers = request(port, "/api/workspaces")
    assert status == 200
    assert listing == {
        "active_workspace_id": None,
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
