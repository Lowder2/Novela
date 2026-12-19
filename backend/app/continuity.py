"""Author-owned continuity records and explicitly selected historical excerpts."""

import re
from collections import Counter
from hashlib import sha256
from typing import Annotated, Literal
from unicodedata import normalize
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from .metadata import WorkspaceError, edit_markdown, new_markdown
from .workspace import Workspace, replace_file, validate_id

Digest = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
Short = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Quote = Annotated[str, StringConstraints(min_length=1, max_length=2000)]
Kind = Literal["detail", "promise", "object", "trait", "relationship", "knowledge", "foreshadowing"]


class Proposal(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    kind: Kind = "detail"
    subjects: list[Short] = Field(default_factory=list, max_length=12)
    description: str = Field(default="", max_length=600)
    evidence: Quote


class Detail(Proposal):
    private_note: str = Field(default="", max_length=2000)
    knowledge: Literal["claim", "belief", "fact"] | None = None
    knowers: list[Short] = Field(default_factory=list, max_length=12)
    reader_reveal_after: str | None = None
    available_after: str | None = None
    origin_chapter: str | None = None
    origin_id: str | None = None
    development: Literal["fulfillment", "abandonment", "correction", "change", "discovery"] | None = None
    dismissed: bool = False


class Record(Detail):
    model_config = ConfigDict(extra="allow", strict=True)
    id: str
    source_body_sha256: Digest
    occurrence: int = Field(ge=1)


class SaveDetail(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    sha256: Digest | None
    source_body_sha256: Digest
    id: str | None = None
    selection: list[int] = Field(min_length=2, max_length=2)
    detail: Detail


class ExcerptChoice(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    chapter_id: str
    id: str
    sha256: Digest
    source_body_sha256: Digest
    excerpt: Literal["quote", "paragraph"] = "quote"


def continuity_path(chapter_id: str) -> str:
    return f"chapters/{validate_id(chapter_id)}/continuity.md"


def occurrences(body: str, quote: str) -> list[int]:
    return [match.start() for match in re.finditer(r"(?=" + re.escape(quote) + ")", body)]


def editor_span(body: str, selection: list[int] | tuple[int, int]) -> tuple[int, int]:
    """Convert browser code-point offsets after textarea newline normalization."""
    boundaries = [0, *(match.end() for match in re.finditer(r"\r\n|[\s\S]", body))]
    start, end = selection
    if not 0 <= start < end < len(boundaries):
        raise WorkspaceError("Select a nonempty passage in the saved manuscript.")
    return boundaries[start], boundaries[end]


def _validate_links(record: Detail, workspace: Workspace) -> None:
    for reference in (record.available_after, record.reader_reveal_after, record.origin_chapter):
        if reference is not None and reference not in workspace.chapters:
            raise WorkspaceError("A continuity boundary or origin refers to a missing chapter.")
    linked = (record.origin_chapter, record.origin_id, record.development)
    if any(linked) and not all(linked):
        raise WorkspaceError("A development requires an original record and a development type.")
    if record.origin_id:
        validate_id(record.origin_id)


def read_records(workspace: Workspace, chapter_id: str):
    path = continuity_path(chapter_id)
    target = workspace.resolve(path, missing_ok=True)
    if not target.exists() and not target.is_symlink():
        return None, []
    document = workspace.read(path)
    meta = document.metadata
    if type(meta.get("schema_version")) is not int or meta["schema_version"] != 1 or meta.get("chapter_id") != chapter_id:
        raise WorkspaceError(f"{path}: repair the version or chapter ID.")
    raw = meta.get("items")
    if not isinstance(raw, list) or len(raw) > 500:
        raise WorkspaceError(f"{path}: repair the continuity items list.")
    try:
        records = [Record.model_validate(item) for item in raw]
        ids = {validate_id(item.id) for item in records}
        if len(ids) != len(records) or any(not item.evidence.strip() for item in records):
            raise ValueError
    except ValueError:
        raise WorkspaceError(f"{path}: repair invalid or duplicate continuity records.") from None
    return document, records


def save_detail(workspace: Workspace, chapter_id: str, edit: SaveDetail) -> str:
    chapter = workspace.chapters[chapter_id]
    from .chapter_records import body_digest

    if body_digest(chapter.body) != edit.source_body_sha256:
        raise WorkspaceError("Saved prose changed. Reopen it and select the exact passage again.")
    document, entries = read_records(workspace, chapter_id)
    if edit.sha256 != (document.sha256 if document else None):
        raise WorkspaceError("Continuity records changed. Refresh before saving.")
    detail = edit.detail
    start, end = editor_span(chapter.body, edit.selection)
    if not detail.evidence.strip() or chapter.body[start:end] != detail.evidence:
        raise WorkspaceError("Selected words changed. Select the exact quotation again.")
    occurrence = occurrences(chapter.body, detail.evidence).index(start) + 1
    _validate_links(detail, workspace)
    if detail.origin_chapter:
        _, origins = read_records(workspace, detail.origin_chapter)
        if (workspace.order.index(detail.origin_chapter) >= workspace.order.index(chapter_id)
                or not any(item.id == detail.origin_id and not item.origin_id and not item.dismissed for item in origins)):
            raise WorkspaceError("Link the development to an earlier, active original record.")
    existing = next((item for item in entries if item.id == edit.id), None)
    if edit.id and existing is None:
        raise WorkspaceError("Continuity record no longer exists.")
    if not existing:
        duplicate = next((item for item in entries if not item.dismissed and item.evidence == detail.evidence
                          and item.source_body_sha256 == edit.source_body_sha256 and item.occurrence == occurrence
                          and item.kind == detail.kind and item.origin_id == detail.origin_id), None)
        if duplicate:
            return duplicate.id
        if len(entries) >= 500:
            raise WorkspaceError("This chapter already has 500 continuity records.")
    item = Record.model_validate(
        (existing.model_dump() if existing else {}) | detail.model_dump()
        | {"id": existing.id if existing else uuid4().hex,
           "source_body_sha256": edit.source_body_sha256, "occurrence": occurrence}
    )
    items = [item if record.id == item.id else record for record in entries]
    if existing is None:
        items.append(item)
    _write_records(workspace, chapter_id, document, items, chapter.sha256)
    return item.id


def dismiss_detail(workspace: Workspace, chapter_id: str, record_id: str, expected: str) -> None:
    document, records = read_records(workspace, chapter_id)
    if document is None or document.sha256 != expected or not any(item.id == record_id for item in records):
        raise WorkspaceError("Continuity records changed. Refresh before dismissing.")
    _write_records(workspace, chapter_id, document, [
        item.model_copy(update={"dismissed": True}) if item.id == record_id else item for item in records
    ])


def _write_records(workspace, chapter_id, document, records, manuscript_sha256=None):
    target = workspace.resolve(continuity_path(chapter_id), missing_ok=True)
    original = target.read_bytes() if target.exists() else None
    if (sha256(original).hexdigest() if original is not None else None) != (document.sha256 if document else None):
        raise WorkspaceError("Continuity records changed while saving.")
    if manuscript_sha256 and workspace.read(workspace.chapters[chapter_id].path).sha256 != manuscript_sha256:
        raise WorkspaceError("Saved prose changed while saving the detail.")
    fields = {"items": [item.model_dump(exclude_none=True) for item in records]}
    updated = (edit_markdown(original, document, document.body, fields) if document else
               new_markdown({"schema_version": 1, "chapter_id": chapter_id, **fields}))
    replace_file(target, updated)


def _excerpt(body: str, start: int, end: int) -> str:
    separators = list(re.finditer(r"(?:\r\n|\n)[ \t]*(?:\r\n|\n)", body))
    if any(match.start() < end and match.end() > start for match in separators):
        return body[start:end]
    before = max((match.end() for match in separators if match.end() <= start), default=0)
    after = min((match.start() for match in separators if match.start() >= end), default=len(body))
    return body[before:after]


def archive(workspace: Workspace, chapter_id: str) -> tuple[list[dict], list[str]]:
    from .chapter_records import body_digest
    from .context import _timeline_boundary

    boundary = _timeline_boundary(workspace.chapters[chapter_id], chapter_id, workspace.order)
    positions = {item: index for index, item in enumerate(workspace.order)}
    rows = []
    issues = []
    file_hashes = {}
    for source_id in workspace.order:
        try:
            document, records = read_records(workspace, source_id)
        except WorkspaceError as error:
            issues.append(f"{source_id}: repair continuity records. {error}")
            continue
        if document:
            file_hashes[source_id] = document.sha256
        if not records:
            continue
        chapter = workspace.chapters[source_id]
        digest = body_digest(chapter.body)
        for item in records:
            matches = occurrences(chapter.body, item.evidence)
            current = digest == item.source_body_sha256 and item.occurrence <= len(matches)
            start = matches[item.occurrence - 1] if current else matches[0] if len(matches) == 1 else None
            span = None if start is None else [start, start + len(item.evidence)]
            try:
                _validate_links(item, workspace)
                boundaries = [chapter.metadata.get("available_after"), item.available_after, item.reader_reveal_after]
                eligible = (
                    chapter.metadata["canon_status"] == "canonical" and positions[source_id] <= boundary
                    and all(value is None or (isinstance(value, str) and positions.get(value, len(positions)) <= boundary)
                            for value in boundaries)
                )
            except WorkspaceError as error:
                eligible = False
                issues.append(f"{source_id}/{item.id}: {error}")
            rows.append(item.model_dump(include=set(Detail.model_fields) | {"id", "source_body_sha256", "occurrence"}) | {
                "chapter_id": source_id, "title": chapter.metadata["title"], "sha256": document.sha256,
                "current_body_sha256": digest, "eligible": eligible and current and not item.dismissed,
                "stale": not current, "span": span,
                "paragraph": _excerpt(chapter.body, *span) if span and current else None,
                "status": "dismissed" if item.dismissed else "needs review" if not current else "marked",
            })
    originals = {(row["chapter_id"], row["id"]): row for row in rows if not row["origin_id"]}
    for row in rows:
        if not row["origin_id"]:
            if row["eligible"] and row["kind"] == "promise":
                row["status"] = "open"
            continue
        origin = originals.get((row["origin_chapter"], row["origin_id"]))
        if not origin or origin["dismissed"] or positions[origin["chapter_id"]] >= positions[row["chapter_id"]]:
            row.update(status="broken link", eligible=False)
            issues.append(f'{row["title"]}: a continuity development has a missing or reordered original.')
        elif row["eligible"] and origin["eligible"]:
            origin["status"] = row["development"]
        else:
            row["eligible"] = False
    return rows, issues, file_hashes


def suggestions(workspace: Workspace, chapter_id: str, instruction: str, summaries: list[str]) -> dict:
    from .context import select_chapter_context, suggest_bible_context

    rows, issues, file_hashes = archive(workspace, chapter_id)
    source = [instruction]
    for path in dict.fromkeys(summaries):
        if not path.endswith("/summary.md"):
            continue
        try:
            _, docs, _ = select_chapter_context(workspace, chapter_id, [path])
        except WorkspaceError:
            continue
        source.extend(doc.body for doc in docs)
    def key(text):
        return " ".join(normalize("NFKC", text).casefold().split())

    text = key(" ".join(source))
    aliases = {
        key(name): {key(entry["title"]), *(key(value) for value in entry["aliases"])}
        for entry in suggest_bible_context(workspace, chapter_id, instruction, summaries)
        for name in [entry["title"], *entry["aliases"]]
    } if text and any(row["eligible"] for row in rows) else {}
    tokens = set(re.findall(r"\w{5,}", text))
    eligible = [row for row in rows if row["eligible"]]
    terms = Counter(term for row in eligible for term in set(re.findall(r"\w{5,}", key(row["evidence"]))))
    ranked = []
    for row in eligible:
        names = [name for name in row["subjects"] if any(
            re.search(r"(?<!\w)" + re.escape(alias) + r"(?!\w)", text)
            for alias in aliases.get(key(name), {key(name)}) if alias
        )]
        words = sorted(tokens & set(re.findall(r"\w{5,}", key(row["evidence"] + " " + row["description"]))),
                       key=lambda token: (terms[token], token))
        if names or words:
            reason = ", ".join(names + words[:3])
            ranked.append((4 * len(names) + sum(2 / max(1, terms[word]) for word in words), row | {"match": reason}))
    ranked.sort(key=lambda item: -item[0])
    return {"records": rows, "suggestions": [row for _, row in ranked[:5]], "issues": issues, "file_hashes": file_hashes}


def selected_excerpts(workspace: Workspace, chapter_id: str, choices: list[ExcerptChoice]):
    if not choices:
        return [], {}
    rows, _, _ = archive(workspace, chapter_id)
    by_id = {(row["chapter_id"], row["id"]): row for row in rows}
    excerpts, hashes, seen = [], {}, set()
    for choice in choices:
        row = by_id.get((choice.chapter_id, choice.id))
        if (not row or not row["eligible"] or row["sha256"] != choice.sha256
                or row["source_body_sha256"] != choice.source_body_sha256):
            raise WorkspaceError("Selected continuity changed or is ineligible. Refresh and reselect the passage.")
        excerpt = row["paragraph"] if choice.excerpt == "paragraph" else row["evidence"]
        if not excerpt or (choice.chapter_id, excerpt) in seen:
            continue
        seen.add((choice.chapter_id, excerpt))
        path = continuity_path(choice.chapter_id)
        hashes[path] = choice.sha256
        excerpts.append({"source": row["title"], "path": path, "text": excerpt,
                         "knowledge": row["knowledge"], "knowers": row["knowers"]})
    return excerpts, hashes
