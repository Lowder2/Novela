"""Structured editing for existing workspace Bible Markdown."""

from hashlib import sha256
from os.path import normcase, samestat
from stat import S_ISREG
from pathlib import PurePosixPath
from typing import Literal
from unicodedata import normalize
from uuid import uuid4

from .metadata import Document, WorkspaceError, edit_markdown, new_markdown, parse_markdown, path_list
from .workspace import Workspace, replace_file

Category = Literal["character", "location", "relationship", "lore"]
FOLDERS: dict[Category, str] = {
    "character": "characters",
    "location": "locations",
    "relationship": "relationships",
    "lore": "lore",
}


def describe_entry(path: str, document: Document | None = None) -> dict:
    parts = path.split("/")
    category = next((name for name, folder in FOLDERS.items() if len(parts) >= 3 and parts[1] == folder), None)
    metadata = document.metadata if document else {}
    fallback = " ".join(PurePosixPath(path).stem.replace("-", " ").replace("_", " ").split())
    raw_title = metadata.get("title")
    title = raw_title.strip() if isinstance(raw_title, str) else ""
    aliases = metadata.get("aliases")
    entry = {
        "path": path,
        "category": category,
        "title": title or fallback or PurePosixPath(path).stem,
        "has_title": bool(title),
        "aliases": [alias for alias in aliases if isinstance(alias, str) and alias.strip()]
        if isinstance(aliases, list) else [],
        "status": metadata.get("status") if isinstance(metadata.get("status"), str) else None,
        "available_after": metadata.get("available_after") if isinstance(metadata.get("available_after"), str) else None,
        "structured": document is not None,
    }
    if isinstance(metadata.get("updates_entry"), str):
        entry["updates_entry"] = metadata["updates_entry"]
    return entry


def read_entry(workspace: Workspace, path: str) -> dict:
    if not path.startswith("bible/"):
        raise WorkspaceError("Select a Story Bible entry.")
    document = workspace.read(path)
    from .bible_import import authority, provenance

    imported = provenance(workspace, path)
    source = None
    if imported:
        manifest, part = imported
        source = {"snapshot": manifest["id"], "label": manifest["label"], "source": part["source"],
                  "start": part["start"], "end": part["end"], "authority": authority(workspace)}
    entry = describe_entry(path, document) | {"body": document.body, "sha256": document.sha256}
    return entry | {"source": source} if source is not None else entry


def remove_entry(workspace: Workspace, path: str, expected_hash: str) -> str | None:
    from .workspace_trash import direct_directory, redirected, trash_directory

    if not path.startswith("bible/") or path not in workspace.document_paths():
        raise WorkspaceError("Select an existing Story Bible entry.")
    target = workspace.resolve(path)
    original = target.lstat()
    if not S_ISREG(original.st_mode) or redirected(original):
        raise WorkspaceError("The Story Bible file was redirected or is not a regular file.")

    identity = normcase(path)
    for chapter in workspace.chapters.values():
        if any(normcase(reference) == identity for reference in path_list(chapter, "context")):
            raise WorkspaceError(f"Remove this entry from the saved context of '{chapter.metadata['title']}' first.")
    if any(normcase(reference) == identity for reference in path_list(workspace.project, "shared_directives")):
        raise WorkspaceError("Remove this entry from the shared directives first.")
    relationships, linked_lore = workspace.character_connections
    for reference, characters in relationships.items():
        if normcase(reference) == identity:
            raise WorkspaceError(f"Update the character relationships in {next(iter(characters))} first.")
    for reference, entries in linked_lore.items():
        if normcase(reference) == identity:
            raise WorkspaceError(f"Update the dated lore in {entries[0].path} first.")

    if sha256(target.read_bytes()).hexdigest() != expected_hash:
        return None
    trash = trash_directory(workspace.root, create=True)
    archive_root = trash / ("entry-" + uuid4().hex)
    archive_root.mkdir(mode=0o700)
    archived = archive_root / path
    archived.parent.mkdir(parents=True)
    if direct_directory(archived.parent).st_dev != original.st_dev:
        raise WorkspaceError("The Story Bible entry and Trash must be on the same filesystem.")
    target = workspace.resolve(path)
    current = target.lstat()
    if (redirected(current) or not samestat(original, current) or original.st_size != current.st_size
            or original.st_mtime_ns != current.st_mtime_ns):
        return None
    target.rename(archived)
    return archived.relative_to(workspace.root).as_posix()


def name_key(value: str) -> str:
    return " ".join(normalize("NFKC", value).casefold().split())


def entry_id(path: str) -> str:
    """Expose a stable identity without asking the model to return a file path."""
    return sha256(path.encode("utf-8")).hexdigest()[:24]


def duplicate_entries(workspace: Workspace, title: str, aliases: list[str]) -> list[dict]:
    names = {name_key(name) for name in [title, *aliases]} - {""}
    matches = []
    for path in workspace.document_paths():
        if not path.startswith("bible/"):
            continue
        try:
            document = workspace.read(path)
        except WorkspaceError:
            document = None
        entry = describe_entry(path, document)
        if names.intersection(name_key(name) for name in [entry["title"], *entry["aliases"]]):
            matches.append(entry)
    return matches


def check_title(title: str) -> str:
    if not title.strip() or len(title.splitlines()) != 1 or any(ord(char) < 32 for char in title):
        raise WorkspaceError("Provide a title on one line.")
    return title.strip()


def check_availability(workspace: Workspace, after: str | None) -> None:
    if after is not None and after not in workspace.chapters:
        raise WorkspaceError("Choose an existing chapter for availability.")


def create_entry(
    workspace: Workspace, category: Category, title: str, body: str, aliases: list[str], after: str | None,
    *, chapter_source: dict | None = None,
) -> dict:
    path = f"bible/{FOLDERS[category]}/{uuid4().hex}.md"
    target = workspace.resolve(path, missing_ok=True)
    if target.exists():
        raise WorkspaceError("The generated entry path is already in use. Please try again.")
    target.parent.mkdir(parents=True, exist_ok=True)
    target = workspace.resolve(path, missing_ok=True)
    fields = {"title": title, "status": "draft"}
    if aliases:
        fields["aliases"] = aliases
    if after is not None:
        fields["available_after"] = after
    if chapter_source:
        fields.update(chapter_source)
    data = new_markdown(fields, body)
    document = parse_markdown(data.decode("utf-8"), path)
    replace_file(target, data)
    return describe_entry(path, document) | {"body": document.body, "sha256": document.sha256}


def update_entry(
    workspace: Workspace, path: str, expected_hash: str, changes: dict, *, allow_directive: bool = False,
) -> dict | None:
    if not path.startswith("bible/") and not (allow_directive and path.startswith("directives/")):
        raise WorkspaceError("Select a Story Bible entry.")
    current = workspace.read(path)
    target = workspace.resolve(path)
    original = target.read_bytes()
    if current.sha256 != expected_hash or sha256(original).hexdigest() != expected_hash:
        return None
    body = changes.pop("body", current.body)
    if "title" in changes:
        changes["title"] = check_title(changes["title"])
    if "available_after" in changes:
        check_availability(workspace, changes["available_after"])
        source = current.metadata.get("source_chapter") if "source_summary_sha256" in current.metadata else None
        if source in workspace.order and (changes["available_after"] is None
                or workspace.order.index(changes["available_after"]) < workspace.order.index(source)):
            raise WorkspaceError("Choose the source chapter or a later chapter for availability.")
    if "available_after" in changes and changes["available_after"] is None:
        changes.pop("available_after")
        if "available_after" in current.metadata:
            metadata = current.metadata | changes
            metadata.pop("available_after")
            updated = new_markdown(metadata, body)
        else:
            updated = edit_markdown(original, current, body, changes)
    else:
        updated = edit_markdown(original, current, body, changes)
    document = parse_markdown(updated.decode("utf-8"), path)
    if updated != original:
        replace_file(target, updated)
    return describe_entry(path, document) | {"body": document.body, "sha256": document.sha256}
