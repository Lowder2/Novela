import os
import subprocess

import pytest

from app.metadata import WorkspaceError
from app.workspace import Workspace
from conftest import update_metadata


@pytest.mark.parametrize("path", [
    "../outside.md", "bible/../../outside.md", "/outside.md", "C:/outside.md",
    "C:outside.md", "\\\\server\\share\\outside.md", "bible\\lore\\tide-glass.md",
    "./project.md", "bible//lore/tide-glass.md", "project.md:secret", "project.txt",
    "bible/../project.md", "bible /file.md", "project.md\x00", "bible/*/file.md",
])
def test_rejects_unsafe_paths(workspace, path):
    with pytest.raises(WorkspaceError, match="Invalid workspace"):
        Workspace(workspace).read(path)


def test_missing_reference(workspace):
    with pytest.raises(WorkspaceError, match="Missing"):
        Workspace(workspace).read("bible/missing.md")


@pytest.mark.parametrize("field,value", [
    ("schema_version", True), ("schema_version", "1"), ("schema_version", 2),
    ("id", "../unsafe"), ("title", ""), ("chapter_order", ["arrival", "arrival"]),
    ("chapter_order", "arrival"), ("chapter_order", ["../outside"]),
    ("shared_directives", "directives/writing-style.md"),
])
def test_invalid_project_metadata(workspace, field, value):
    update_metadata(workspace, "project.md", **{field: value})
    with pytest.raises(WorkspaceError):
        Workspace(workspace)


@pytest.mark.parametrize("field,value", [
    ("id", "wrong"), ("context", "bible/characters/mira.md"),
    ("canon_status", "maybe"), ("status", None), ("title", 42),
    ("timeline_after", "unknown"), ("timeline_after", "lantern"),
    ("timeline_after", "crossing"),
])
def test_invalid_chapter_metadata(workspace, field, value):
    update_metadata(workspace, "chapters/lantern/manuscript.md", **{field: value})
    with pytest.raises(WorkspaceError):
        Workspace(workspace)


def test_outline_is_optional_but_manuscript_is_required(workspace):
    (workspace / "chapters/crossing/outline.md").unlink()
    assert Workspace(workspace).read_outline("crossing") is None
    (workspace / "chapters/crossing/manuscript.md").unlink()
    with pytest.raises(WorkspaceError, match="Missing"):
        Workspace(workspace)


def test_invalid_utf8(workspace):
    (workspace / "bible/bad.md").write_bytes(b"\xff")
    with pytest.raises(WorkspaceError, match="UTF-8"):
        Workspace(workspace).read("bible/bad.md")


@pytest.mark.parametrize("outside", [True, False])
def test_symlink_escape_and_internal_alias(workspace, tmp_path, outside):
    target = tmp_path / "outside.md" if outside else workspace / "project.md"
    if outside:
        target.write_text("---\nstatus: canon\n---\nOutside.\n", encoding="utf-8")
    link = workspace / "bible/alias.md"
    try:
        os.symlink(target, link)
    except OSError as exc:
        pytest.skip(f"Host does not permit symlink creation: {exc}")
    with pytest.raises(WorkspaceError, match="escapes|Redirected"):
        Workspace(workspace).read("bible/alias.md")


@pytest.mark.skipif(os.name != "nt", reason="Windows junction regression")
@pytest.mark.parametrize("outside", [True, False])
def test_windows_directory_junction(workspace, tmp_path, outside):
    target = tmp_path / "external" if outside else workspace / "chapters"
    if outside:
        target.mkdir()
        (target / "manuscript.md").write_text("---\nstatus: canon\n---\nOutside.", encoding="utf-8")
    link = workspace / "bible" / "redirect"
    # Pass paths as script arguments; no path interpolation into shell code.
    script = "& { param($linkPath, $targetPath) New-Item -ItemType Junction -Path $linkPath -Target $targetPath -ErrorAction Stop | Out-Null }"
    result = subprocess.run(["powershell.exe", "-NoProfile", "-Command", script, str(link), str(target)],
                            capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    relative = "bible/redirect/manuscript.md" if outside else "bible/redirect/arrival/manuscript.md"
    try:
        with pytest.raises(WorkspaceError, match="escapes|Redirected"):
            Workspace(workspace).read(relative)
    finally:
        # Unlink only the junction itself; never recursively delete its target.
        link.rmdir()
