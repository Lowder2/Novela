"""Workspace validation, portable path boundaries, and atomic file replacement."""

from pathlib import Path, PurePosixPath, PureWindowsPath
import re
from tempfile import NamedTemporaryFile

from .metadata import Document, WorkspaceError, parse_markdown, path_list, required_text


def validate_id(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", value):
        raise WorkspaceError("IDs must contain only letters, digits, underscores and hyphens")
    return value


def replace_file(path: Path, contents: bytes) -> None:
    if path.parent.resolve(strict=True) != path.parent:
        raise WorkspaceError("The destination folder was redirected.")
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(contents)
            stream.close()
            temporary.replace(path)
        finally:
            stream.close()
            temporary.unlink(missing_ok=True)


class Workspace:
    def __init__(self, root: Path | str):
        try:
            self.root = Path(root).resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise WorkspaceError("Workspace root does not exist or cannot be resolved") from exc
        if not self.root.is_dir():
            raise WorkspaceError("Workspace root must be a directory")
        self.documents: dict[str, Document] = {}
        self.project = self.read("project.md")
        if type(self.project.metadata.get("schema_version")) is not int or self.project.metadata["schema_version"] != 1:
            raise WorkspaceError("project.md: schema_version must be the integer 1")
        validate_id(required_text(self.project, "id"))
        required_text(self.project, "title")
        self.order = path_list(self.project, "chapter_order", required=True)
        if not self.order or len(set(self.order)) != len(self.order):
            raise WorkspaceError("project.md: chapter_order must be nonempty with unique IDs")
        path_list(self.project, "shared_directives")
        self.chapters: dict[str, Document] = {}
        for chapter_id in self.order:
            validate_id(chapter_id)
            chapter = self.read(f"chapters/{chapter_id}/manuscript.md")
            if required_text(chapter, "id") != chapter_id:
                raise WorkspaceError(f"{chapter.path}: id must match its folder and chapter_order")
            required_text(chapter, "title")
            required_text(chapter, "status")
            if required_text(chapter, "canon_status") not in {"canonical", "noncanonical"}:
                raise WorkspaceError(f"{chapter.path}: invalid canon_status")
            path_list(chapter, "context", required=True)
            self.chapters[chapter_id] = chapter
            self.read(f"chapters/{chapter_id}/outline.md")
        for chapter_id, chapter in self.chapters.items():
            if "timeline_after" in chapter.metadata:
                anchor = required_text(chapter, "timeline_after")
                if anchor not in self.order or self.order.index(anchor) >= self.order.index(chapter_id):
                    raise WorkspaceError(f"{chapter.path}: timeline_after must name an earlier chapter")

    def resolve(self, relative: str) -> Path:
        """Accept canonical POSIX Markdown paths only, including on Windows."""
        if not isinstance(relative, str) or not relative:
            raise WorkspaceError("Reference must be a nonempty relative path")
        posix, windows = PurePosixPath(relative), PureWindowsPath(relative)
        parts = relative.split("/")
        if (posix.is_absolute() or windows.drive or windows.root
                or any(c in relative for c in '\\:*?"<>|')
                or any(ord(c) < 32 for c in relative)
                or any(p in {"", ".", ".."} or p.endswith((" ", ".")) for p in parts)
                or posix.suffix != ".md"):
            raise WorkspaceError(f"Invalid workspace Markdown path: {relative!r}")
        try:
            target = (self.root / relative).resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise WorkspaceError(f"Missing or unresolvable reference: {relative}") from exc
        if not target.is_relative_to(self.root):
            raise WorkspaceError(f"Reference escapes workspace root: {relative}")
        if target != self.root / relative:
            raise WorkspaceError(f"Redirected references are not supported: {relative}")
        if not target.is_file():
            raise WorkspaceError(f"Reference is not a file: {relative}")
        return target

    def read(self, relative: str) -> Document:
        if relative not in self.documents:
            target = self.resolve(relative)
            try:
                text = target.read_bytes().decode("utf-8")
            except (OSError, UnicodeError) as exc:
                raise WorkspaceError(f"Cannot read UTF-8 Markdown: {relative}") from exc
            self.documents[relative] = parse_markdown(text, relative)
        return self.documents[relative]
