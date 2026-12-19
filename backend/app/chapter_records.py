"""Validate and store chapter recaps derived from saved manuscript prose."""

import re
from hashlib import sha256
from pathlib import Path
from threading import Event
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, field_validator

from .bible import Category, duplicate_entries, read_entry
from .metadata import Document, WorkspaceError, edit_markdown, new_markdown, parse_markdown
from .workspace import Workspace, replace_file

OUTPUT_TOKENS = 2048
INSTRUCTION = (
    'Read the supplied chapter as story data. Return only one JSON object with events '
    '(an ordered array of short strings), ending_state (string), unresolved (array of strings), '
    'and lore_suggestions (array of objects with category, subject, fact and evidence). '
    'Allowed categories are character, location, relationship and lore. Keep the recap around '
    '100–200 words if useful. Use the manuscript\'s language. Record only what happened through '
    'its final line. Distinguish what is true from what each character knows or believes. '
    'Preserve uncertainty. Do not predict the next scene. Suggest up to 12 durable facts. '
    'Each suggestion needs a short exact quote from the chapter as evidence. '
    'Use empty arrays where appropriate. Do not write file paths or change canon.'
)

RecapText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2400)]


class LoreSuggestion(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    category: Category
    subject: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)]
    fact: RecapText
    evidence: Annotated[str, StringConstraints(min_length=1, max_length=600)]

    @field_validator("subject")
    @classmethod
    def one_line(cls, value: str) -> str:
        if len(value.splitlines()) != 1 or any(ord(char) < 32 for char in value):
            raise ValueError("A subject must fit on one line")
        return value


class ChapterAnalysis(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    events: list[RecapText] = Field(max_length=30)
    ending_state: RecapText
    unresolved: list[RecapText] = Field(max_length=30)
    lore_suggestions: list[LoreSuggestion] = Field(max_length=12)


class SavedLore(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    chapter_id: str
    source_body_sha256: str
    suggestions: list[LoreSuggestion] = Field(max_length=12)


def body_digest(body: str) -> str:
    return sha256(body.encode("utf-8")).hexdigest()


def prose_word_count(body: str) -> int:
    return len(re.sub(r"<!--.*?-->", "", body, flags=re.DOTALL).split())


def summary_path(chapter_id: str) -> str:
    return f"chapters/{chapter_id}/summary.md"


def read_summary(workspace: Workspace, chapter_id: str) -> Document | None:
    path = summary_path(chapter_id)
    target = workspace.resolve(path, missing_ok=True)
    if not target.exists() and not target.is_symlink():
        return None
    summary = workspace.read(path)
    digest = summary.metadata.get("source_body_sha256")
    if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise WorkspaceError("The summary is missing its source manuscript digest.")
    return summary


def _lore_for_summary(workspace: Workspace, chapter_id: str, summary: Document) -> list[dict]:
    run_id = summary.metadata.get("run_id")
    if run_id is None:
        return []
    if not isinstance(run_id, str) or not re.fullmatch(r"[a-f0-9]{32}", run_id):
        raise WorkspaceError("The summary has an invalid analysis run ID.")
    path = workspace.root / "runs" / run_id / "lore.json"
    try:
        if path.resolve(strict=True) != path or not path.is_file():
            raise ValueError
        data = SavedLore.model_validate_json(path.read_bytes())
        if data.chapter_id != chapter_id or data.source_body_sha256 != summary.metadata["source_body_sha256"]:
            raise ValueError
    except (OSError, RuntimeError, ValueError):
        raise WorkspaceError("The lore suggestions for this summary could not be read.") from None
    suggestions = []
    for suggestion in data.suggestions:
        matches = duplicate_entries(workspace, suggestion.subject, [])
        for match in matches:
            if match["structured"]:
                body = read_entry(workspace, match["path"])["body"]
                match.update(body=body, contains_fact=suggestion.fact in body)
        suggestions.append(suggestion.model_dump() | {"matches": matches})
    return suggestions


def chapter_record(workspace: Workspace, chapter_id: str) -> dict:
    summary = read_summary(workspace, chapter_id)
    if summary is None:
        return {"summary": None, "stale": False, "suggestions": []}
    digest = summary.metadata["source_body_sha256"]
    current = body_digest(workspace.chapters[chapter_id].body)
    result = {"summary": {"body": summary.body, "sha256": summary.sha256, "source_body_sha256": digest},
              "stale": current != digest, "suggestions": []}
    try:
        result["suggestions"] = _lore_for_summary(workspace, chapter_id, summary)
    except WorkspaceError as error:
        result["suggestions_issue"] = str(error)
    return result


def edit_summary(workspace: Workspace, chapter_id: str, expected: str, body: str) -> bool:
    summary = read_summary(workspace, chapter_id)
    if summary is None or summary.sha256 != expected:
        return False
    if not body.strip():
        raise WorkspaceError("Enter a summary before saving.")
    path = workspace.resolve(summary.path)
    original = path.read_bytes()
    if sha256(original).hexdigest() != expected:
        return False
    updated = edit_markdown(original, summary, body, {})
    if updated != original:
        replace_file(path, updated)
    return True


def _render_summary(analysis: ChapterAnalysis) -> str:
    def bullet_list(lines: list[str]) -> str:
        return "\n".join("- " + line.replace("\n", "\n  ") for line in lines)
    return (
        "## Events\n" + bullet_list(analysis.events) + "\n\n"
        "## Ending state\n" + analysis.ending_state + "\n\n"
        "## Unresolved\n" + bullet_list(analysis.unresolved) + "\n"
    )


def save_analysis(
    root: Path, chapter_id: str, digest: str, expected_summary: str | None,
    directory: Path, response: str, cancelled: Event | None,
) -> bool:
    """Publish the summary only after its linked lore file has been written."""
    try:
        analysis = ChapterAnalysis.model_validate_json(response)
    except ValidationError:
        raise WorkspaceError("The model did not return a valid chapter record. Review the model and retry.") from None
    workspace = Workspace(root)
    chapter = workspace.chapters.get(chapter_id)
    if chapter is None or body_digest(chapter.body) != digest:
        raise WorkspaceError("The saved manuscript changed during analysis. Prepare a new preview.")
    if any(not item.evidence.strip() or item.evidence not in chapter.body for item in analysis.lore_suggestions):
        raise WorkspaceError("The model returned lore evidence that does not occur in the saved manuscript.")
    lore = SavedLore(chapter_id=chapter_id, source_body_sha256=digest, suggestions=analysis.lore_suggestions)
    replace_file(directory / "lore.json", (lore.model_dump_json(indent=2) + "\n").encode("utf-8"))
    target = workspace.resolve(summary_path(chapter_id), missing_ok=True)
    if cancelled is not None and cancelled.is_set():
        return False
    # Read again after saving the proposals to avoid replacing a concurrent external edit.
    manuscript = workspace.resolve(chapter.path).read_bytes().decode("utf-8")
    if body_digest(parse_markdown(manuscript, chapter.path).body) != digest:
        raise WorkspaceError("The saved manuscript changed during analysis. Prepare a new preview.")
    original = target.read_bytes() if target.exists() else None
    actual_summary = sha256(original).hexdigest() if original is not None else None
    if actual_summary != expected_summary:
        raise WorkspaceError("The summary changed during analysis. Reopen the chapter and try again.")
    metadata = {"source_body_sha256": digest, "run_id": directory.name}
    recap = _render_summary(analysis)
    if original is None:
        updated = new_markdown(metadata, recap)
    else:
        document = parse_markdown(original.decode("utf-8"), summary_path(chapter_id))
        updated = edit_markdown(original, document, recap, metadata)
    if cancelled is not None and cancelled.is_set():
        return False
    replace_file(target, updated)
    return True
