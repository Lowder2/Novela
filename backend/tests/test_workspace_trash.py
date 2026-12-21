import errno
import json
import os
import subprocess
from http.client import HTTPConnection
from threading import Event

import pytest

from app import workspace_trash
from app.settings import LocalSettings
from app.workspace import create_workspace
from conftest import update_metadata
from test_api import create_app, request, serve, stream_events
from test_generation import MODEL, MockVenice
from app.providers import CompletionResult, TextDelta


def create(port, name):
    status, result, _ = request(port, "/api/workspaces/create", {"title": name})
    assert status == 201
    return result["workspace_id"]


def trash_request(port, identifier):
    status, data, _ = request(port, "/api/workspaces/manage")
    assert status == 200
    row = next(item for item in data["workspaces"] if item["id"] == identifier)
    return {"workspace_id": identifier, "confirmation": row["name"], "project_sha256": row["project_sha256"]}


def contents(root):
    return {path.relative_to(root): path.read_bytes() for path in root.rglob("*") if path.is_file()}


def approval(port):
    status, result, _ = request(port, "/api/context/preview",
                                {"chapter_id": "ch-001", "model": MODEL, "instruction": "Write the arrival."})
    assert status == 200
    return {"approval_id": result["approval_id"]}


def test_trash_active_workspace_and_restore_all_bytes_after_restart(tmp_path):
    home = tmp_path / "writing"
    settings = tmp_path / "settings"
    settings.mkdir()
    provider = MockVenice()
    with serve(create_app([], workspace_home=home, settings_dir=settings, provider=provider)) as port:
        identifier = create(port, "Lantern Café")
        root = home / identifier
        old_approval = approval(port)
        for name in ("bible/lore/light.md", "chapters/ch-001/.novela-revisions/version.md",
                     ".novela-sources/import/original.bin", "runs/run-id/request.json"):
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"A fictional fixture.\r\n\x00\xff")
        expected = contents(root)
        (root / "empty directory").mkdir()
        target = trash_request(port, identifier)
        assert request(port, "/api/workspaces/trash", target | {"confirmation": "Lantern Café "})[0] == 422
        assert not (home / ".novela-trash").exists()
        assert request(port, "/api/workspaces/trash", target | {"confirmation": "lantern café"})[0] == 422
        assert request(port, "/api/workspaces/trash", target | {"workspace_id": "../writing"})[0] == 404
        assert request(port, "/api/workspaces/trash", target | {"path": str(root)})[0] == 422
        status, listing, _ = request(port, "/api/workspaces/trash", target)
        assert status == 200 and listing["workspaces"] == []
        assert listing["active_workspace_id"] is None and listing["last_workspace_id"] is None
        assert request(port, "/api/project")[0] == 409
        assert request(port, "/api/workspaces", {"workspace_id": identifier})[0] == 404
        trashed = home / ".novela-trash" / identifier
        assert not root.exists() and contents(trashed) == expected

    with serve(create_app([], workspace_home=home, settings_dir=settings, provider=provider)) as port:
        assert request(port, "/api/workspaces")[1]["workspaces"] == []
        assert request(port, "/api/workspaces/manage")[1]["recently_deleted"] == [
            {"id": identifier, "name": "Lantern Café", "path": str(root)},
        ]
        root.mkdir()
        (root / "occupied.txt").write_bytes(b"Keep this folder.")
        selection = {"workspace_id": identifier}
        assert request(port, "/api/workspaces/restore", selection)[0] == 409
        assert contents(trashed) == expected
        assert (root / "occupied.txt").read_bytes() == b"Keep this folder."
        (root / "occupied.txt").unlink()
        root.rmdir()
        status, listing, _ = request(port, "/api/workspaces/restore", selection)
        assert status == 200 and listing["workspaces"] == [{"id": identifier, "name": "Lantern Café"}]
        assert listing["active_workspace_id"] is None and listing["last_workspace_id"] is None
        assert not trashed.exists() and contents(root) == expected and (root / "empty directory").is_dir()
        assert request(port, "/api/workspaces", selection)[0] == 200
        assert stream_events(request(port, "/api/generations", old_approval)[1])[0][0] == "error"
        assert provider.requests == []


def test_inactive_trash_and_restore_preserve_current_workspace_and_approval(tmp_path):
    home = tmp_path / "writing"
    provider = MockVenice()
    with serve(create_app([], workspace_home=home, provider=provider)) as port:
        inactive = create(port, "Low Tide")
        active = create(port, "High Tide")
        prepared = approval(port)
        target = trash_request(port, inactive)
        selection = {"workspace_id": inactive}
        for route, payload in (("trash", target), ("restore", selection)):
            status, listing, _ = request(port, f"/api/workspaces/{route}", payload)
            assert status == 200 and listing["active_workspace_id"] == active
        assert request(port, "/api/project")[1]["title"] == "High Tide"
        assert stream_events(request(port, "/api/generations", prepared)[1])[-1][0] == "done"
        assert len(provider.requests) == 1


def test_external_and_overlapping_roots_are_protected(tmp_path):
    home = tmp_path / "writing"
    home.mkdir()
    external = create_workspace(home, "Explicit Workspace")
    protected = create_workspace(home, "Containing Workspace")
    nested_external = protected / "External"
    nested_external.mkdir()
    (nested_external / "notes.txt").write_bytes(b"Keep me in place.")
    expected = contents(home)
    with serve(create_app([external, nested_external], workspace_home=home, provider=MockVenice())) as port:
        rows = {item["id"]: item for item in request(port, "/api/workspaces/manage")[1]["workspaces"]}
        assert rows["1"]["name"] == "Explicit Workspace" and "delete_unavailable" in rows["1"]
        assert "delete_unavailable" in rows[protected.name]
        for identifier in ("1", protected.name):
            status, error, _ = request(port, "/api/workspaces/trash", {
                "workspace_id": identifier, "confirmation": rows[identifier]["name"], "project_sha256": "0" * 64,
            })
            assert status == 422 and "configured workspace" in error["detail"]
        assert not (home / ".novela-trash").exists() and contents(home) == expected


def test_active_generation_blocks_trash(tmp_path, monkeypatch):
    provider = MockVenice()
    finish = Event()

    def stream(_request):
        yield TextDelta("A lamp stood on the pier.")
        assert finish.wait(5)
        yield CompletionResult("completed", MODEL, MODEL, "stop", None, None, None)

    monkeypatch.setattr(provider, "stream_completion", stream)
    with serve(create_app([], workspace_home=tmp_path, provider=provider)) as port:
        identifier = create(port, "Harbor")
        target = trash_request(port, identifier)
        connection = HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            connection.request("POST", "/api/generations", json.dumps(approval(port)),
                               headers={"Content-Type": "application/json"})
            response = connection.getresponse()
            assert response.readline() == b"event: start\n"
            status, error, _ = request(port, "/api/workspaces/trash", target)
            assert status == 409 and "generation" in error["detail"].lower()
            assert (tmp_path / identifier / "project.md").is_file()
            finish.set()
            response.read()
        finally:
            finish.set()
            connection.close()


def test_move_errors_and_stale_identity_keep_original_registered(tmp_path, monkeypatch):
    with serve(create_app([], workspace_home=tmp_path, provider=MockVenice())) as port:
        identifier = create(port, "Moonlit Harbor")
        root = tmp_path / identifier
        target = trash_request(port, identifier)
        update_metadata(root, "project.md", title="Bright Harbor")
        assert request(port, "/api/workspaces/trash", target)[0] == 409
        target = trash_request(port, identifier)
        update_metadata(root, "project.md", id="other")
        assert request(port, "/api/workspaces/trash", target)[0] == 422
        update_metadata(root, "project.md", id=identifier)
        target = trash_request(port, identifier)
        expected = contents(root)
        move = workspace_trash.move_directory

        def occupied(source, destination, original):
            destination.mkdir()
            move(source, destination, original)

        def failed(source, destination, original):
            raise OSError(errno.EXDEV, "Fictional filesystem failure")

        for attempt in (failed, occupied):
            monkeypatch.setattr(workspace_trash, "move_directory", attempt)
            assert request(port, "/api/workspaces/trash", target)[0] == 409
            assert request(port, "/api/workspaces")[1]["active_workspace_id"] == identifier
            assert request(port, "/api/project")[0] == 200
            assert contents(root) == expected


def test_restore_clears_preference_even_if_delete_could_not_write_it(tmp_path, monkeypatch):
    settings = tmp_path / "settings"
    settings.mkdir()
    home = tmp_path / "writing"
    with serve(create_app([], workspace_home=home, settings_dir=settings, provider=MockVenice())) as port:
        identifier = create(port, "Harbor")

        def unavailable(_self, _root):
            raise PermissionError("Fictional preference file lock")

        with monkeypatch.context() as patch:
            patch.setattr(LocalSettings, "forget", unavailable)
            assert request(port, "/api/workspaces/trash", trash_request(port, identifier))[0] == 200
    assert LocalSettings(settings).last_workspace is not None
    with serve(create_app([], workspace_home=home, settings_dir=settings, provider=MockVenice())) as port:
        assert request(port, "/api/workspaces")[1]["last_workspace_id"] is None
        status, listing, _ = request(port, "/api/workspaces/restore", {"workspace_id": identifier})
        assert status == 200 and listing["last_workspace_id"] is None
    assert LocalSettings(settings).last_workspace is None


def test_trash_cannot_be_used_as_a_workspace_home_or_external_root(tmp_path):
    home = tmp_path / "writing"
    with serve(create_app([], workspace_home=home, provider=MockVenice())) as port:
        identifier = create(port, "Harbor")
        assert request(port, "/api/workspaces/trash", trash_request(port, identifier))[0] == 200
    trash = home / ".novela-trash"
    archived = trash / identifier
    expected = contents(archived)
    with serve(create_app([archived], workspace_home=trash, provider=MockVenice())) as port:
        listing = request(port, "/api/workspaces")[1]
        assert listing["workspaces"] == [] and not listing["can_create"]
        assert request(port, "/api/workspaces", {"workspace_id": "1"})[0] == 404
        assert request(port, "/api/workspaces/create", {"title": "Another Harbor"})[0] == 422
    assert contents(archived) == expected


def directory_link(link, target):
    if os.name == "nt":
        result = subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(link), str(target)], capture_output=True)
        assert result.returncode == 0, result.stderr
    else:
        link.symlink_to(target, target_is_directory=True)


@pytest.mark.parametrize("redirect", ["source", "contents", "trash", "restore"])
def test_rejects_directory_redirection(tmp_path, redirect):
    home = tmp_path / "writing"
    other = tmp_path / "protected"
    with serve(create_app([], workspace_home=home, provider=MockVenice())) as port:
        identifier = create(port, "The Lantern")
        root = home / identifier
        target = trash_request(port, identifier)
        trash = home / ".novela-trash"
        if redirect == "source":
            root.rename(other)
            directory_link(root, other)
        else:
            other.mkdir()
            link = root / "redirect" if redirect == "contents" else trash
            if redirect == "restore":
                assert request(port, "/api/workspaces/trash", target)[0] == 200
                (trash / identifier).rename(other / "protected-workspace")
                link = trash / identifier
                other = other / "protected-workspace"
            directory_link(link, other)
        before = contents(other)
        if redirect == "restore":
            assert request(port, "/api/workspaces/restore", {"workspace_id": identifier})[0] == 422
            assert not root.exists()
        else:
            assert request(port, "/api/workspaces/trash", target)[0] == 422
            assert root.is_dir()
        assert contents(other) == before
