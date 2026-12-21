"""Recoverable moves for workspaces created beneath the local workspace home."""

import ctypes
import errno
import os
import re
import stat
import sys
from pathlib import Path

from .metadata import WorkspaceError
from .workspace import Workspace

MANAGED_ID = re.compile(r"novel-[0-9a-f]{32}")
TRASH_NAME = ".novela-trash"


def is_trash_path(path: Path) -> bool:
    return any(os.path.normcase(part) == TRASH_NAME for part in path.parts)


def direct_directory(path: Path) -> os.stat_result:
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or redirected(info)
            or path.resolve(strict=True) != path):
        raise WorkspaceError("The workspace or its storage folder was redirected.")
    return info


def redirected(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def trash_directory(home: Path, *, create: bool = False) -> Path:
    direct_directory(home)
    folder = home / TRASH_NAME
    if create:
        folder.mkdir(mode=0o700, exist_ok=True)
    direct_directory(folder)
    if (os.name != "nt" and folder.is_mount()) or folder.stat().st_dev != home.stat().st_dev:
        raise WorkspaceError("Workspace Trash must be on the same filesystem as the workspace home.")
    return folder


def managed_project(path: Path, identifier: str) -> Workspace:
    if not MANAGED_ID.fullmatch(identifier) or path.name != identifier:
        raise WorkspaceError("Only workspaces managed by Novela can be moved through Trash.")
    direct_directory(path)
    info = (path / "project.md").lstat()
    if not stat.S_ISREG(info.st_mode) or redirected(info):
        raise WorkspaceError("The workspace project file was redirected or is not a regular file.")
    workspace = Workspace(path)
    if workspace.project.metadata["id"] != identifier:
        raise WorkspaceError("The project ID does not match the registered workspace.")
    return workspace


def check_tree(root: Path, device: int) -> None:
    # Inspect the directory entries without following links or reading archived file contents.
    pending = [root]
    while pending:
        folder = pending.pop()
        direct_directory(folder)
        with os.scandir(folder) as children:
            for child in children:
                info = os.lstat(child.path)
                if redirected(info) or info.st_dev != device:
                    raise WorkspaceError("The workspace contains a redirected path or another filesystem.")
                if stat.S_ISDIR(info.st_mode):
                    pending.append(Path(child.path))
                elif not stat.S_ISREG(info.st_mode):
                    raise WorkspaceError("The workspace contains a special file that cannot be moved safely.")


def move_directory(source: Path, destination: Path, original: os.stat_result) -> None:
    """Rename on the same filesystem and reject even a concurrently created empty destination."""
    parent = direct_directory(destination.parent)
    current = direct_directory(source)
    if (not os.path.samestat(original, current) or current.st_dev != parent.st_dev
            or (os.name != "nt" and source.is_mount())):
        raise WorkspaceError("The workspace directory changed or is on another filesystem.")
    if os.name == "nt":
        os.rename(source, destination)  # Windows rename fails when the destination exists.
        return
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform.startswith("linux") and hasattr(libc, "renameat2"):
        result = libc.renameat2(-100, os.fsencode(source), -100, os.fsencode(destination), 1)  # RENAME_NOREPLACE
    elif sys.platform == "darwin" and hasattr(libc, "renamex_np"):
        result = libc.renamex_np(os.fsencode(source), os.fsencode(destination), 4)  # RENAME_EXCL
    else:
        raise WorkspaceError("This platform cannot safely move a workspace without replacing an existing folder.")
    if result != 0:
        code = ctypes.get_errno()
        if code in (errno.ENOSYS, errno.EINVAL, errno.ENOTSUP):
            raise WorkspaceError("This filesystem does not support safe workspace moves.")
        raise OSError(code, os.strerror(code), str(destination))
