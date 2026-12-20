"""Validate and store chapter recaps derived from saved manuscript prose."""

import json
import re
from hashlib import sha256
from pathlib import Path
from threading import Event
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, field_validator

from .bible import Category, duplicate_entries, read_entry
from .continuity import Proposal, occurrences, read_records
from .metadata import Document, WorkspaceError, edit_markdown, new_markdown, parse_markdown
from .workspace import Workspace, replace_file

INSTRUCTION = (
    'Read the supplied chapter as story data. Return only one JSON object with events '
    '(an ordered array of short strings), ending_state (string), unresolved (array of strings), '
    'and lore_suggestions (array of objects with category, subject, fact and evidence). '
    'Allowed categories are character, location, relationship and lore. Keep the recap around '
    '100–200 words if useful. Use the manuscript\'s language. Record only what happened through '
    'its final line. Distinguish what is true from what each character knows or believes. '
    'Preserve uncertainty. Do not predict the next scene. Suggest up to 12 durable facts. '
    'For evidence, copy a short, contiguous span of the supplied Markdown exactly, including '
    'punctuation and formatting. Omit the suggestion if you cannot quote its evidence verbatim. '
    'Use empty arrays where appropriate. Do not write file paths or change canon.'
)

PROPOSAL_INSTRUCTION = (
    " Also include continuity_proposals, up to five durable details with kind, subjects, description "
    "and a short exact evidence quotation. Kinds are detail, promise, object, trait, relationship, "
    "knowledge and foreshadowing. Use an empty array when appropriate."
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


class ExtendedAnalysis(ChapterAnalysis):
    continuity_proposals: list[Proposal] = Field(default_factory=list, max_length=5)


class SavedLore(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    chapter_id: str
    source_body_sha256: str
    suggestions: list[LoreSuggestion] = Field(max_length=12)
    omitted_suggestions: int = Field(default=0, ge=0, le=12)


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


def _lore_for_summary(workspace: Workspace, chapter_id: str, summary: Document) -> tuple[list[dict], int]:
    if summary.metadata.get("manually_confirmed"):
        return [], 0
    run_id = summary.metadata.get("run_id")
    if run_id is None:
        return [], 0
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
    return suggestions, data.omitted_suggestions


def chapter_record(workspace: Workspace, chapter_id: str) -> dict:
    summary = read_summary(workspace, chapter_id)
    if summary is None:
        return {"summary": None, "stale": False, "suggestions": []}
    digest = summary.metadata["source_body_sha256"]
    current = body_digest(workspace.chapters[chapter_id].body)
    result = {"summary": {"body": summary.body, "sha256": summary.sha256, "source_body_sha256": digest},
              "stale": current != digest, "suggestions": []}
    try:
        suggestions, omitted = _lore_for_summary(workspace, chapter_id, summary)
        result["suggestions"] = suggestions
        if omitted:
            result["omitted_lore_suggestions"] = omitted
    except WorkspaceError as error:
        result["suggestions_issue"] = str(error)
    if not result["stale"] and not summary.metadata.get("manually_confirmed"):
        run_id = summary.metadata.get("run_id", "")
        if isinstance(run_id, str) and re.fullmatch(r"[a-f0-9]{32}", run_id):
            path = workspace.root / "runs" / run_id / "continuity-proposals.json"
            try:
                if path.is_file() and path.resolve(strict=True) == path:
                    stored = json.loads(path.read_bytes())
                    if stored["body_sha256"] == digest:
                        try:
                            _, accepted = read_records(workspace, chapter_id)
                        except WorkspaceError:
                            accepted = []
                        body = workspace.chapters[chapter_id].body
                        pending = []
                        for index, raw in enumerate(stored["items"]):
                            if index in stored.get("dismissed", []):
                                continue
                            item = Proposal.model_validate(raw)
                            marked = {record.occurrence for record in accepted if not record.dismissed
                                      and record.kind == item.kind and record.evidence == item.evidence
                                      and record.source_body_sha256 == digest}
                            if len(marked) < len(occurrences(body, item.evidence)):
                                pending.append({"index": index} | item.model_dump())
                        result["continuity_proposals"] = pending
            except (OSError, ValueError, KeyError, TypeError):
                result["suggestions_issue"] = "Continuity proposals could not be read."
    return result


def dismiss_proposal(workspace: Workspace, chapter_id: str, expected: str, index: int) -> None:
    summary = read_summary(workspace, chapter_id)
    run_id = summary.metadata.get("run_id") if summary else None
    if (summary is None or summary.sha256 != expected or summary.metadata.get("manually_confirmed")
            or not isinstance(run_id, str) or not re.fullmatch(r"[a-f0-9]{32}", run_id)):
        raise WorkspaceError("The continuity proposal changed or is unavailable.")
    path = workspace.root / "runs" / run_id / "continuity-proposals.json"
    if not path.is_file() or path.resolve(strict=True) != path:
        raise WorkspaceError("The continuity proposal file is unavailable.")
    stored = json.loads(path.read_bytes())
    if (stored.get("body_sha256") != body_digest(workspace.chapters[chapter_id].body)
            or not 0 <= index < len(stored["items"])):
        raise WorkspaceError("The continuity proposal changed or is unavailable.")
    dismissed = stored.setdefault("dismissed", [])
    if index not in dismissed:
        dismissed.append(index)
        replace_file(path, json.dumps(stored, ensure_ascii=False).encode("utf-8"))


def edit_summary(workspace: Workspace, chapter_id: str, expected: str, body: str,
                 confirm_body_sha256: str | None = None) -> bool:
    summary = read_summary(workspace, chapter_id)
    if summary is None or summary.sha256 != expected:
        return False
    if not body.strip():
        raise WorkspaceError("Enter a summary before saving.")
    path = workspace.resolve(summary.path)
    original = path.read_bytes()
    if sha256(original).hexdigest() != expected:
        return False
    fields = {}
    if confirm_body_sha256 is not None:
        chapter = workspace.read(workspace.chapters[chapter_id].path)
        if body_digest(chapter.body) != confirm_body_sha256:
            return False
        fields = {"source_body_sha256": confirm_body_sha256, "manually_confirmed": True,
                  "analysis_source_body_sha256": summary.metadata.get(
                      "analysis_source_body_sha256", summary.metadata["source_body_sha256"])}
    updated = edit_markdown(original, summary, body, fields)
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
    directory: Path, response: str, cancelled: Event | None, propose_continuity: bool = False,
) -> bool:
    """Publish the summary only after its linked lore file has been written."""
    try:
        analysis = (ExtendedAnalysis if propose_continuity else ChapterAnalysis).model_validate_json(response)
    except ValidationError:
        raise WorkspaceError("The model did not return a valid chapter record. Review the model and retry.") from None
    workspace = Workspace(root)
    chapter = workspace.chapters.get(chapter_id)
    if chapter is None or body_digest(chapter.body) != digest:
        raise WorkspaceError("The saved manuscript changed during analysis. Prepare a new preview.")
    suggestions = [
        item for item in analysis.lore_suggestions if item.evidence.strip() and item.evidence in chapter.body
    ]
    proposals = analysis.continuity_proposals if isinstance(analysis, ExtendedAnalysis) else []
    if any(not item.evidence.strip() or item.evidence not in chapter.body for item in proposals):
        raise WorkspaceError("The model returned continuity evidence that does not occur in the saved manuscript.")
    if proposals:
        unique = {}
        for item in proposals:
            unique.setdefault((item.kind, item.evidence), item.model_dump())
        replace_file(directory / "continuity-proposals.json", json.dumps(
            {"body_sha256": digest, "items": list(unique.values())}, ensure_ascii=False,
        ).encode("utf-8"))
    lore = SavedLore(
        chapter_id=chapter_id, source_body_sha256=digest, suggestions=suggestions,
        omitted_suggestions=len(analysis.lore_suggestions) - len(suggestions),
    )
    replace_file(directory / "lore.json", (lore.model_dump_json(indent=2, exclude_defaults=True) + "\n").encode("utf-8"))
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
        if document.metadata.get("manually_confirmed"):
            metadata.update(manually_confirmed=False, analysis_source_body_sha256=digest)
        updated = edit_markdown(original, document, recap, metadata)
    if cancelled is not None and cancelled.is_set():
        return False
    replace_file(target, updated)
    return True
