"""Workspace validation, portable path boundaries, and atomic file replacement."""

from contextlib import ExitStack
from copy import copy
from dataclasses import dataclass
from functools import cached_property
from os import walk
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
from tempfile import NamedTemporaryFile
from typing import Literal
from uuid import uuid4

from pydantic import ValidationError

from .author_tools import ImportPart, ParagraphRhythm
from .metadata import Document, WorkspaceError, edit_markdown, new_markdown, parse_markdown, path_list, required_text

DraftMode = Literal["quick", "structured"]


@dataclass(frozen=True)
class ChapterInsertion:
    chapter_id: str
    position: int
    title: str
    project_sha256: str


def _chapter_markdown(chapter_id: str, title: str, canon_status: str, context: list[str], body: str = "") -> bytes:
    return new_markdown({"id": chapter_id, "title": title.strip(), "status": "draft",
                         "canon_status": canon_status, "context": context}, body)


def validate_id(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", value):
        raise WorkspaceError("IDs must contain only letters, digits, underscores and hyphens")
    return value


def replace_file(path: Path, contents: bytes, *, temp_prefix: str | None = None) -> None:
    if path.parent.resolve(strict=True) != path.parent:
        raise WorkspaceError("The destination folder was redirected.")
    with NamedTemporaryFile(dir=path.parent, prefix=temp_prefix, delete=False) as stream:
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
        draft_mode = self.project.metadata.get("draft_mode", "structured")
        if draft_mode not in ("quick", "structured"):
            raise WorkspaceError("project.md: draft_mode must be quick or structured")
        self.draft_mode: DraftMode = draft_mode
        self.order = path_list(self.project, "chapter_order", required=True)
        if not self.order or len(set(self.order)) != len(self.order):
            raise WorkspaceError("project.md: chapter_order must be nonempty with unique IDs")
        path_list(self.project, "shared_directives")
        self.use_previous_summary = self.project.metadata.get("use_previous_chapter_summary", False)
        if type(self.use_previous_summary) is not bool:
            raise WorkspaceError("project.md: use_previous_chapter_summary must be true or false")
        try:
            self.paragraph_rhythm = ParagraphRhythm.model_validate(self.project.metadata.get("paragraph_rhythm", {}))
        except ValidationError:
            raise WorkspaceError("project.md: paragraph_rhythm must contain a valid preference and word range") from None
        self.context_review = path_list(self.project, "context_review_chapters")
        if any(chapter_id not in self.order for chapter_id in self.context_review):
            raise WorkspaceError("project.md: context_review_chapters must name existing chapters")
        self.chapters: dict[str, Document] = {}
        for chapter_id in self.order:
            validate_id(chapter_id)
            chapter = self.read(f"chapters/{chapter_id}/manuscript.md")
            if required_text(chapter, "id") != chapter_id:
                raise WorkspaceError(f"{chapter.path}: id must match its folder and chapter_order")
            required_text(chapter, "title")
            status = chapter.metadata.get("status")
            if not isinstance(status, str) or status.strip().casefold() not in {"draft", "locked"}:
                raise WorkspaceError(
                    f"{chapter.path}: status must be 'draft' or 'locked'. "
                    "Correct the status in this file and retry."
                )
            if required_text(chapter, "canon_status") not in {"canonical", "noncanonical"}:
                raise WorkspaceError(f"{chapter.path}: invalid canon_status")
            path_list(chapter, "context", required=True)
            self.chapters[chapter_id] = chapter
        for chapter_id, chapter in self.chapters.items():
            if "timeline_after" in chapter.metadata:
                anchor = required_text(chapter, "timeline_after")
                if anchor not in self.order or self.order.index(anchor) >= self.order.index(chapter_id):
                    raise WorkspaceError(f"{chapter.path}: timeline_after must name an earlier chapter")

    def resolve(self, relative: str, *, missing_ok: bool = False) -> Path:
        """Accept canonical POSIX Markdown paths only, including on Windows."""
        if not isinstance(relative, str) or not relative:
            raise WorkspaceError("Reference must be a nonempty relative path")
        posix, windows = PurePosixPath(relative), PureWindowsPath(relative)
        parts = relative.split("/")
        if (posix.is_absolute() or windows.drive or windows.root
                or any(c in relative for c in '\\:*?"<>|')
                or any(ord(c) < 32 for c in relative)
                or any(p in {"", ".", ".."} or p.endswith((" ", ".")) or PureWindowsPath(p).is_reserved() for p in parts)
                or posix.suffix != ".md"):
            raise WorkspaceError(f"Invalid workspace Markdown path: {relative!r}")
        direct = self.root / relative
        try:
            target = direct.resolve(strict=not missing_ok)
        except (OSError, RuntimeError) as exc:
            raise WorkspaceError(f"Missing or unresolvable reference: {relative}") from exc
        if not target.is_relative_to(self.root):
            raise WorkspaceError(f"Reference escapes workspace root: {relative}")
        if target != self.root / relative:
            raise WorkspaceError(f"Redirected references are not supported: {relative}")
        if (not missing_ok or target.exists()) and not target.is_file():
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

    def read_outline(self, chapter_id: str) -> Document | None:
        relative = f"chapters/{chapter_id}/outline.md"
        if not self.resolve(relative, missing_ok=True).exists():
            return None
        return self.read(relative)


    def document_paths(self) -> list[str]:
        """List author documents without traversing redirected directories or run storage."""
        paths = []
        for section in ("bible", "directives", "memory"):
            base = self.root / section
            if base.resolve() != base:
                continue
            for directory, subfolders, files in walk(base):
                folder = Path(directory)
                subfolders[:] = [name for name in subfolders if (folder / name).resolve() == folder / name]
                paths.extend((folder / name).relative_to(self.root).as_posix() for name in files if name.endswith(".md"))
        paths.extend(
            f"chapters/{chapter_id}/{name}.md"
            for chapter_id in self.order
            for name in ("manuscript", "outline", "notes", "original", "summary")
            if (self.root / "chapters" / chapter_id / f"{name}.md").exists()
        )
        from .bible_import import IMPORTED, provenance

        safe_paths = []
        for path in sorted(paths):
            try:
                self.resolve(path)
                if IMPORTED.search(path):
                    provenance(self, path)
            except WorkspaceError:
                continue
            safe_paths.append(path)
        return safe_paths

    @cached_property
    def character_connections(self) -> tuple[dict, dict]:
        from .character_history import index_connections

        return index_connections(self)

    def author_document(self, path: str, *, missing_ok: bool = False) -> Path:
        parts = path.split("/")
        if (len(parts) >= 2 and parts[0] in {"bible", "directives", "memory"}
                or len(parts) == 3 and parts[0] == "chapters" and parts[1] in self.chapters
                and parts[2] in {"outline.md", "notes.md", "original.md"}):
            return self.resolve(path, missing_ok=missing_ok)
        raise WorkspaceError("Select a Story Bible, directive, memory, outline, notes or original document.")


    def remove_chapter(self, chapter_id: str) -> str:
        from .character_history import read_history
        from .character_profiles import read_profile
        from .context import previous_chapter_id
        from .continuity import read_records

        chapter = self.chapters[chapter_id]
        if chapter.metadata["status"].strip().casefold() == "locked":
            raise WorkspaceError("Unlock this chapter before deleting it.")
        if len(self.order) == 1:
            raise WorkspaceError("A novel needs at least one chapter. Add another chapter first.")

        position = self.order.index(chapter_id)
        order = self.order[:position] + self.order[position + 1:]
        prefix = f"chapters/{chapter_id}/"
        for other_id in order:
            other = self.chapters[other_id]
            if other.metadata.get("timeline_after") == chapter_id:
                raise WorkspaceError(f"{other.path}: change timeline_after before deleting its anchor.")
            if any(path.startswith(prefix) for path in path_list(other, "context")):
                raise WorkspaceError(f"Remove this chapter from the saved context of '{other.metadata['title']}' first.")
            document, records = read_records(self, other_id)
            for record in records:
                if chapter_id in (record.origin_chapter, record.available_after, record.reader_reveal_after):
                    raise WorkspaceError(f"{document.path}: update the linked continuity record before deleting.")

        for path in self.document_paths():
            if path.startswith(prefix) or path.startswith("directives/"):
                continue
            if path.startswith("chapters/") and path.endswith(("/outline.md", "/notes.md")):
                continue
            doc = self.read(path)
            if doc.metadata.get("available_after") == chapter_id:
                raise WorkspaceError(f"{path}: change available_after before deleting this chapter.")
            if "source_summary_sha256" in doc.metadata and doc.metadata.get("source_chapter") == chapter_id:
                raise WorkspaceError(f"{path}: resolve this entry's chapter source before deleting the chapter.")
            if path.startswith("bible/characters/") and "character_history" in doc.metadata:
                history = read_history(doc)
                if (any(item.chapter_id == chapter_id for item in [*history.changes, *history.notes])
                        or any(note.available_after == chapter_id for note in history.notes)):
                    raise WorkspaceError(f"{path}: update the character history before deleting this chapter.")
            if path.startswith("bible/characters/") and "character_profile" in doc.metadata:
                profile = read_profile(doc)
                if profile and (any(item.after_chapter == chapter_id for item in profile.changes)
                                or any(item.available_after == chapter_id for item in profile.fields)
                                or any(item.available_after == chapter_id for item in profile.outfits)):
                    raise WorkspaceError(f"{path}: update the character profile dates before deleting this chapter.")

        review = [item for item in self.context_review if item != chapter_id]
        if position < len(order):
            following = order[position]
            if following not in review and previous_chapter_id(self, following) == chapter_id:
                review.append(following)
        # Membership is defined by project.md. Keep all chapter files for recovery.
        self.update_project({"chapter_order": order, "context_review_chapters": review})
        return order[min(position, len(order) - 1)]

    def save_order(self, order: list[str]) -> None:
        from .context import previous_chapter_id, validate_reordered_context

        if len(order) != len(self.order) or set(order) != set(self.order):
            raise WorkspaceError("Chapter order must include every chapter once.")
        if order == self.order:
            return
        for chapter_id, chapter in self.chapters.items():
            anchor = chapter.metadata.get("timeline_after")
            if anchor is not None and order.index(anchor) >= order.index(chapter_id):
                anchor_title = self.chapters[anchor].metadata["title"]
                raise WorkspaceError(
                    f"{chapter.path}: timeline_after requires '{anchor_title}' to stay before "
                    f"'{chapter.metadata['title']}'. Choose a position that keeps the flashback after its anchor."
                )

        validate_reordered_context(self, order)
        changed = [
            chapter_id for chapter_id in order
            if previous_chapter_id(self, chapter_id) != previous_chapter_id(self, chapter_id, order=order)
        ]
        review = list(dict.fromkeys([*self.context_review, *changed]))
        self.update_project({"chapter_order": order, "context_review_chapters": review})

    def plan_chapter(self, position: int) -> ChapterInsertion:
        if not 0 <= position <= len(self.order):
            raise WorkspaceError("Choose a valid chapter insertion position.")
        return ChapterInsertion("ch-" + uuid4().hex, position, f"Chapter {position + 1}", self.project.sha256)

    def with_planned_chapter(self, plan: ChapterInsertion) -> "Workspace":
        """Project the chapter and project documents in memory for normal context checks."""
        if plan.project_sha256 != self.project.sha256 or not 0 <= plan.position <= len(self.order):
            raise WorkspaceError("The chapter insertion position changed. Prepare a new preview.")
        path = f"chapters/{plan.chapter_id}/manuscript.md"
        if self.resolve(path, missing_ok=True).parent.exists() or plan.chapter_id in self.chapters:
            raise WorkspaceError("The planned chapter already exists. Open it to continue.")
        chapter = parse_markdown(_chapter_markdown(plan.chapter_id, plan.title, "canonical", []).decode("utf-8"), path)
        fields = self._insertion_fields([plan.chapter_id], plan.position)
        project = parse_markdown(self._edited_project(fields).decode("utf-8"), self.project.path)
        planned = copy(self)
        planned.project = project
        planned.order = fields["chapter_order"]
        planned.context_review = fields["context_review_chapters"]
        planned.chapters = self.chapters | {plan.chapter_id: chapter}
        planned.documents = self.documents | {project.path: project, path: chapter}
        return planned

    def insert_chapter(
        self, title: str, position: int, opening_notes: str = "", *, chapter_id: str | None = None,
    ) -> str:
        return self._insert_chapters([(title, "")], position, "canonical", opening_notes, chapter_id=chapter_id)[0]

    def import_chapters(self, parts: list[ImportPart], position: int) -> list[str]:
        return self._insert_chapters([(part.title, part.body) for part in parts], position, "noncanonical")

    def _insert_chapters(
        self, chapters: list[tuple[str, str]], position: int, canon_status: str, opening_notes: str = "",
        *, chapter_id: str | None = None,
    ) -> list[str]:
        if not chapters or any(not title.strip() for title, _ in chapters) or not 0 <= position <= len(self.order):
            raise WorkspaceError("Provide chapter titles and a valid insertion position.")
        chapter_ids = []
        with ExitStack() as rollback:
            for title, body in chapters:
                identifier = validate_id(chapter_id) if chapter_id is not None else "ch-" + uuid4().hex
                path = f"chapters/{identifier}/manuscript.md"
                manuscript = self.resolve(path, missing_ok=True)
                manuscript.parent.mkdir()
                rollback.callback(manuscript.parent.rmdir)
                notes_path = f"chapters/{identifier}/notes.md"
                context = [notes_path] if opening_notes.strip() else []
                with self.resolve(path, missing_ok=True).open("xb") as stream:
                    rollback.callback(manuscript.unlink, missing_ok=True)
                    stream.write(_chapter_markdown(identifier, title, canon_status, context, body))
                if context:
                    notes = self.resolve(notes_path, missing_ok=True)
                    with notes.open("xb") as stream:
                        rollback.callback(notes.unlink, missing_ok=True)
                        stream.write(new_markdown({"status": "planned"}, opening_notes))
                chapter_ids.append(identifier)
            self.update_project(self._insertion_fields(chapter_ids, position))
            rollback.pop_all()
        return chapter_ids

    def _insertion_fields(self, chapter_ids: list[str], position: int) -> dict:
        neighbors = self.order[max(0, position - 1):position + 1]
        return {"chapter_order": self.order[:position] + chapter_ids + self.order[position:],
                "context_review_chapters": list(dict.fromkeys([*self.context_review, *neighbors]))}

    def _edited_project(self, fields: dict) -> bytes:
        original = self.resolve("project.md").read_bytes()
        current = parse_markdown(original.decode("utf-8"), "project.md")
        if current.sha256 != self.project.sha256:
            raise WorkspaceError("Project metadata changed. Reload the workspace.")
        return edit_markdown(original, current, current.body, fields)

    def update_project(self, fields: dict) -> None:
        updated = self._edited_project(fields)
        replace_file(self.resolve("project.md"), updated)


def create_workspace(parent: Path, title: str) -> Path:
    if not title.strip():
        raise WorkspaceError("Provide a workspace title.")
    if parent.resolve(strict=True) != parent or not parent.is_dir():
        raise WorkspaceError("The configured workspace directory is unavailable or redirected.")
    root = parent / ("novel-" + uuid4().hex)
    root.mkdir()
    chapters = root / "chapters"
    chapter = chapters / "ch-001"
    manuscript = chapter / "manuscript.md"
    project = root / "project.md"
    try:
        chapter.mkdir(parents=True)
        manuscript.write_bytes(new_markdown({"id": "ch-001", "title": "Chapter 1", "status": "draft",
                                             "canon_status": "canonical", "context": []}))
        replace_file(project, new_markdown({"schema_version": 1, "id": root.name, "title": title.strip(),
                                            "chapter_order": ["ch-001"], "shared_directives": [], "draft_mode": "quick"}))
    except BaseException:
        for file in (project, manuscript):
            file.unlink(missing_ok=True)
        for folder in (chapter, chapters, root):
            if folder.exists():
                folder.rmdir()
        raise
    return root
