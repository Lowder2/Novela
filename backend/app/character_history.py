"""Dated character state and reference notes attached to a stable Bible identity."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_serializer

from .bible import describe_entry, name_key
from .metadata import Document, WorkspaceError
from .workspace import Workspace, validate_id

if TYPE_CHECKING:
    from .character_profiles import Profile

StateKind = Literal["outfit", "presentation", "condition", "relationship"]
Phase = Literal["opening", "ending"]
NoteKind = Literal["background", "history", "training", "ability", "possession", "discovery", "other"]


class HistoryRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: str
    chapter_id: str
    evidence: str | None = Field(default=None, max_length=600)
    source_body_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    import_evidence: dict | None = None
    image_evidence: dict | None = None

    @model_serializer(mode="wrap")
    def omit_unset_import_evidence(self, serialize):
        data = serialize(self)
        if data.get("import_evidence") is None:
            data.pop("import_evidence", None)
        if data.get("image_evidence") is None:
            data.pop("image_evidence", None)
        return data


class StateChange(HistoryRecord):
    phase: Phase = "ending"
    kind: StateKind
    label: str = Field(default="", max_length=120)
    value: str | None = Field(default=None, max_length=2400)
    outfit_id: str | None = None
    other_path: str | None = None


class ReferenceNote(HistoryRecord):
    available_after: str | None = None
    proposal_sha256: str | None = Field(default=None, pattern=r'^[a-f0-9]{64}$')
    category: NoteKind
    value: str = Field(min_length=1, max_length=2400)


class CharacterHistory(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    changes: list[StateChange] = Field(default_factory=list)
    notes: list[ReferenceNote] = Field(default_factory=list)


def read_history(doc: Document) -> CharacterHistory:
    try:
        return CharacterHistory.model_validate(doc.metadata.get("character_history", {}))
    except ValidationError:
        raise WorkspaceError(f"{doc.path}: invalid character history.") from None


def state_key(item: StateChange) -> tuple:
    return (item.kind, item.other_path, "" if item.kind == "outfit" else name_key(item.label))


def validate_history(workspace: Workspace, path: str, history: CharacterHistory, profile: Profile | None,
                     *, pending_characters: frozenset[str] = frozenset()) -> None:
    records = [*history.changes, *history.notes]
    ids = [validate_id(item.id) for item in records]
    if len(set(ids)) != len(ids) or any(item.chapter_id not in workspace.chapters for item in records):
        raise WorkspaceError("Use unique record identifiers and existing chapters for character history.")
    keys = [(item.chapter_id, item.phase, state_key(item)) for item in history.changes]
    if len(set(keys)) != len(keys):
        raise WorkspaceError("Use one change per state, phase and chapter.")
    outfits = {outfit.id: outfit for outfit in profile.outfits} if profile else {}
    for item in history.changes:
        if item.kind == "outfit":
            if item.outfit_id is not None:
                outfit = outfits.get(item.outfit_id)
                if not outfit or (outfit.available_after != item.chapter_id and
                                  not _eligible(workspace, outfit.available_after, boundary_for(workspace, item.chapter_id))):
                    raise WorkspaceError("Choose an outfit available in the chapter where it is assigned.")
            if item.outfit_id and item.value:
                raise WorkspaceError("Choose either a named outfit or a chapter-specific description.")
        elif not item.label.strip() or item.outfit_id is not None:
            raise WorkspaceError("Give the state a label and reserve outfit selections for clothing changes.")
        if item.kind == "relationship":
            if not item.other_path or item.other_path == path or not item.other_path.startswith("bible/characters/"):
                raise WorkspaceError("Choose a different existing character for the relationship.")
            if item.other_path not in pending_characters:
                workspace.read(item.other_path)
        elif item.other_path is not None:
            raise WorkspaceError("Only relationships link to another character.")
    if any(not note.value.strip() for note in history.notes):
        raise WorkspaceError("Enter text for each reference note.")
    if any(note.available_after is not None and (
        note.available_after not in workspace.chapters or
        workspace.order.index(note.available_after) < workspace.order.index(note.chapter_id)
    ) for note in history.notes):
        raise WorkspaceError("Reference notes become available after their source chapter or a later chapter.")


def boundary_for(workspace: Workspace, chapter_id: str) -> int:
    from .context import _timeline_boundary

    return _timeline_boundary(workspace.chapters[chapter_id], chapter_id, workspace.order)


def _eligible(workspace: Workspace, chapter: str | None, boundary: int) -> bool:
    return chapter is None or (chapter in workspace.chapters and workspace.order.index(chapter) <= boundary
                               and workspace.chapters[chapter].metadata["canon_status"] == "canonical")


def _dated_key(workspace: Workspace, chapter_id: str) -> tuple[int, ...]:
    """Order anchored scenes immediately after their stated anchors."""
    positions = []
    while chapter_id:
        positions.append(workspace.order.index(chapter_id))
        chapter_id = workspace.chapters[chapter_id].metadata.get("timeline_after")
    return tuple(reversed(positions))


def resolve_state(
    workspace: Workspace, chapter_id: str, history: CharacterHistory, *, ending: bool = False,
) -> dict[tuple, StateChange]:
    boundary = boundary_for(workspace, chapter_id)
    changes = sorted(
        (item for item in history.changes if
         (item.chapter_id == chapter_id and (ending or item.phase == "opening"))
         or (item.chapter_id != chapter_id and _eligible(workspace, item.chapter_id, boundary))),
        key=lambda item: (item.chapter_id == chapter_id, _dated_key(workspace, item.chapter_id), item.phase == "ending"),
    )
    return {state_key(item): item for item in changes}


def index_connections(workspace: Workspace) -> tuple[dict, dict]:
    relationships, links = {}, {}
    for path in workspace.document_paths():
        if not path.startswith(("bible/lore/", "bible/characters/")):
            continue
        try:
            doc = workspace.read(path)
            linked = doc.metadata.get("updates_entry")
            if path.startswith("bible/lore/") and isinstance(linked, str):
                links.setdefault(linked, []).append(doc)
            elif path.startswith("bible/characters/") and "character_history" in doc.metadata:
                for item in read_history(doc).changes:
                    if item.other_path:
                        relationships.setdefault(item.other_path, {}).setdefault(doc.path, []).append(item)
        except WorkspaceError:
            continue
    return relationships, links


def related_history(
    workspace: Workspace, doc: Document, chapter_id: str, *, editor: bool = False,
    include_links: bool = True, excluded: set[str] | None = None,
) -> tuple[list[dict], list[Document], dict[str, str]]:
    """Read incoming relationships and prior linked lore with their dependency hashes."""
    from .bible_import import assert_reviewed
    from .context import _check_bible_source, _check_canon, _check_timeline

    boundary = boundary_for(workspace, chapter_id)
    incoming, linked, hashes = [], [], {}
    relationships, links = workspace.character_connections
    sources = relationships.get(doc.path, {})
    linked_by_path = {item.path: item for item in links.get(doc.path, [])} if include_links else {}
    for path in dict.fromkeys([*sources, *linked_by_path]):
        if path in (excluded or ()):
            continue
        try:
            other = workspace.read(path)
            if not editor:
                if other.metadata.get("status") != "canon":
                    continue
                _check_canon(other, [])
                _check_timeline(other, boundary, workspace.order)
                _check_bible_source(workspace, other)
                assert_reviewed(workspace, other)
            if path in linked_by_path:
                linked.append(other)
                hashes[path] = other.sha256
            elif path in sources:
                changes = sources[path]
                if not editor:
                    changes = [item for item in resolve_state(
                        workspace, chapter_id, CharacterHistory(changes=changes)
                    ).values() if item.value]
                for item in changes:
                    incoming.append(item.model_dump() | {"character": describe_entry(path, other)["title"], "path": path})
                    hashes[path] = other.sha256
        except WorkspaceError:
            continue
    return incoming, linked, hashes


def render_history(
    workspace: Workspace, doc: Document, profile: Profile | None, chapter_id: str, *,
    outfit_override: bool = False, include_links: bool = True, excluded: set[str] | None = None,
) -> tuple[str, dict[str, str]]:
    from .bible_import import assert_reviewed
    from .context import _check_bible_source, _check_canon, _check_timeline

    history = read_history(doc)
    incoming, linked, hashes = related_history(
        workspace, doc, chapter_id, include_links=include_links, excluded=excluded,
    )
    outfits = {item.id: item for item in profile.outfits} if profile else {}
    boundary = boundary_for(workspace, chapter_id)
    state = []
    for item in resolve_state(workspace, chapter_id, history).values():
        if item.kind == "outfit":
            outfit = outfits.get(item.outfit_id)
            if not outfit_override and outfit and outfit.visibility != "private" and (
                _eligible(workspace, outfit.available_after, boundary) or
                outfit.available_after == item.chapter_id == chapter_id
            ):
                state.append(f"Outfit — {outfit.name}: {outfit.description}")
            elif not outfit_override and item.value and not item.outfit_id:
                state.append(f"Outfit — {item.label or 'Chapter outfit'}: {item.value}")
        elif item.value and item.other_path:
            try:
                other = workspace.read(item.other_path)
                if other.metadata.get("status") != "canon":
                    continue
                _check_canon(other, [])
                _check_timeline(other, boundary, workspace.order)
                _check_bible_source(workspace, other)
                assert_reviewed(workspace, other)
            except WorkspaceError:
                continue
            hashes[other.path] = other.sha256
            state.append(f"Toward {describe_entry(other.path, other)['title']} · {item.label}: {item.value}")
        elif item.value:
            state.append(f"{item.label}: {item.value}")
    state.extend(f"From {item['character']} · {item['label']}: {item['value']}" for item in incoming)
    notes = [f"{item.category}: {item.value}" for item in history.notes
             if _eligible(workspace, item.chapter_id, boundary) and _eligible(workspace, item.available_after, boundary)]
    notes.extend(item.body for item in linked if item.body.strip())
    if (history.changes or history.notes or incoming or linked) and (state or notes):
        hashes.update({chapter.path: chapter.sha256 for chapter in workspace.chapters.values()})
    sections = []
    if state:
        sections.append("Opening chapter state\n" + "\n".join(state))
    if notes:
        sections.append("Reference notes\n" + "\n".join(notes))
    return "\n\n".join(sections), hashes
