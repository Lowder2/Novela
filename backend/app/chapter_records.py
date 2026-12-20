"""Validate and store chapter recaps derived from saved manuscript prose."""

from __future__ import annotations

import json
import re
from hashlib import sha256
from pathlib import Path
from threading import Event
from typing import TYPE_CHECKING, Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, field_validator

from .bible import Category, describe_entry, duplicate_entries, entry_id, name_key
from .continuity import Proposal, occurrences, read_records
from .metadata import Document, WorkspaceError, edit_markdown, new_markdown, parse_markdown
from .workspace import Workspace, replace_file

if TYPE_CHECKING:
    from .context import ChapterBibleContext

INSTRUCTION = (
    'Read the supplied chapter as story data. Return only one JSON object with events '
    '(an ordered array of short strings), ending_state (string), unresolved (array of strings), '
    'and lore_suggestions (array of objects with category, subject, fact and evidence). '
    'Allowed categories are character, location, relationship and lore. Keep the recap around '
    '100–200 words if useful. Use the manuscript\'s language. Record only what happened through '
    'its final line. Distinguish what is true from what each character knows or believes. '
    'Preserve uncertainty and attribute beliefs, hearsay and guesses to their source. '
    'Keep temporary circumstances, incidental characters, scene-specific conflicts and ordinary '
    'environmental descriptions in the recap. Do not predict the next scene. '
    'Suggest only durable, narratively significant facts supported by the supplied manuscript. '
    'Return an empty lore_suggestions array if nothing warrants a Story Bible entry. '
    'Twelve facts is an upper limit, not a target. Use one consistent subject name and category '
    'for related facts. For example, facts about Saya’s appearance, personality, background, '
    'equipment, training and abilities all use subject Saya and category character. '
    'Give each fact its own short, contiguous Markdown quotation that directly supports the claim. '
    'Split compound claims when they need separate evidence. Copy each quotation exactly, including '
    'punctuation and formatting. Omit any claim without an exact supporting quotation. '
    'Use empty arrays where appropriate. Do not write file paths or change canon.'
)

BIBLE_INSTRUCTION = (
    " The first user message is the saved manuscript. The second contains Story Bible data for comparison, "
    "including opaque entry_id values, aliases and categories. Only established_content is approved prior "
    "canon at this chapter's timeline. Identities without contents can resolve names, including drafts "
    "and later entries, but provide no established facts. An updates_entry_id links a dated addition "
    "to its existing subject. Form the recap and quote evidence from the manuscript alone. "
    "For each suggested fact include kind and entry_id. Use new with an empty entry_id string for a new subject. "
    "Use addition with the existing subject's entry_id for genuinely new facts about it, including when "
    "the manuscript uses an alias. Keep one existing ID for the subject's related facts. Omit established "
    "facts, including paraphrases. If reporting an already-known fact, use known with its entry_id. "
    "Use ambiguous with a possible entry_id or an empty string for uncertain identity. Use conflict with the existing "
    "entry_id when a supported manuscript claim contradicts established content. Flag conflicts for author "
    "review, and preserve uncertainty rather than treating a character's unconfirmed belief as a contradiction."
)

PROPOSAL_INSTRUCTION = (
    " Also include continuity_proposals, up to five durable details with kind, subjects, description "
    "and a short exact evidence quotation. Kinds are detail, promise, object, trait, relationship, "
    "knowledge and foreshadowing. Use an empty array when appropriate."
)


RecapText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2400)]
LoreKind = Literal["new", "addition", "known", "ambiguous", "conflict"]


class LoreSuggestion(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    category: Category
    subject: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)]
    fact: RecapText
    evidence: Annotated[str, StringConstraints(min_length=1, max_length=600)]
    kind: LoreKind | None = None
    entry_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{24}$")

    @field_validator("subject")
    @classmethod
    def one_line(cls, value: str) -> str:
        if len(value.splitlines()) != 1 or any(ord(char) < 32 for char in value):
            raise ValueError("A subject must fit on one line")
        return value


class AnalysisLoreSuggestion(LoreSuggestion):
    # Use concrete JSON types for the provider schema. Empty IDs become absent in storage.
    kind: LoreKind
    entry_id: str


class ChapterAnalysis(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    events: list[RecapText] = Field(max_length=30)
    ending_state: RecapText
    unresolved: list[RecapText] = Field(max_length=30)
    lore_suggestions: list[AnalysisLoreSuggestion] = Field(max_length=12)


class ExtendedAnalysis(ChapterAnalysis):
    continuity_proposals: list[Proposal] = Field(default_factory=list, max_length=5)


class SavedLore(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    chapter_id: str
    source_body_sha256: str
    suggestions: list[LoreSuggestion]
    omitted_suggestions: int = Field(default=0, ge=0)
    invalid_suggestions_format: bool = False
    known_facts: int = Field(default=0, ge=0)
    bible_sources: dict[str, str | None] = Field(default_factory=dict)
    bible_links: dict[str, str] = Field(default_factory=dict)
    timeline_sha256: str | None = None


class RecordLoreDraft(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    chapter_id: str
    summary_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    suggestion_id: str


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


def _lore_for_summary(workspace: Workspace, chapter_id: str, summary: Document) -> dict:
    if summary.metadata.get("manually_confirmed"):
        return {}
    run_id = summary.metadata.get("run_id")
    if run_id is None:
        return {}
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
    groups = {}
    matches_by_name = {}
    current_bible = None
    if data.timeline_sha256:
        from .context import chapter_bible_context

        current_bible = chapter_bible_context(workspace, chapter_id)
    paths_by_id = {entry_id(path): path for path in data.bible_sources}
    current_rows = {row["entry_id"]: row for row in current_bible.rows} if current_bible else {}
    current_links: dict[str, set[str]] = {}
    if current_bible:
        for source in current_bible.source_hashes:
            if linked := current_rows[entry_id(source)].get("updates_entry_id"):
                current_links.setdefault(linked, set()).add(source)
    timeline_changed = current_bible is not None and current_bible.timeline_sha256 != data.timeline_sha256
    for suggestion in data.suggestions:
        name = name_key(suggestion.subject)
        target_id = suggestion.entry_id
        path = paths_by_id.get(target_id)
        targeted = current_bible is not None and suggestion.kind in ("addition", "conflict") and path is not None
        key = target_id if targeted else f"{suggestion.category}:{name}"
        if name not in matches_by_name:
            matches_by_name[name] = duplicate_entries(workspace, suggestion.subject, [])
        if key not in groups:
            subject = current_rows.get(target_id, {}).get("title", suggestion.subject) if targeted else suggestion.subject
            groups[key] = {
                "id": key, "category": suggestion.category, "subject": subject, "facts": [], "matches": [],
            }
            if timeline_changed:
                groups[key]["review_stale"] = True
            if targeted:
                relevant = {path} | {source for source, target in data.bible_links.items() if target == target_id}
                groups[key].update(
                    target_path=path,
                    review_stale=timeline_changed or bool(current_links.get(target_id, set()) - relevant)
                    or any(source not in current_bible.source_hashes
                           or current_bible.source_hashes[source] != data.bible_sources[source] for source in relevant),
                )
        group = groups[key]
        if path and target_id in current_rows and not any(match["path"] == path for match in group["matches"]):
            try:
                group["matches"].insert(0, describe_entry(path, workspace.read(path)))
            except WorkspaceError:
                pass
        fact = {"fact": suggestion.fact, "evidence": suggestion.evidence}
        if suggestion.kind in ("ambiguous", "conflict"):
            fact["kind"] = suggestion.kind
        group["facts"].append(fact)
        # Merge alias matches from every displayed spelling without repeating a lookup per fact.
        group["matches"].extend(match for match in matches_by_name[name]
                                if all(prior["path"] != match["path"] for prior in group["matches"]))
    lore = {"suggestions": list(groups.values())}
    if data.omitted_suggestions:
        lore["omitted_lore_suggestions"] = data.omitted_suggestions
    if data.known_facts:
        lore["known_lore_facts"] = data.known_facts
    if data.invalid_suggestions_format:
        lore["suggestions_issue"] = "Story Bible suggestions were omitted because the model did not return a list."
    return lore


def lore_draft_source(
    workspace: Workspace, review: RecordLoreDraft, category: Category, after: str | None,
) -> tuple[dict, list[dict]]:
    if review.chapter_id not in workspace.chapters:
        raise WorkspaceError("The source chapter is no longer available.")
    record = chapter_record(workspace, review.chapter_id)
    summary = record["summary"]
    group = next((item for item in record["suggestions"] if item["id"] == review.suggestion_id), None)
    if (not summary or summary["sha256"] != review.summary_sha256 or record["stale"]
            or group is None or group.get("review_stale")):
        raise WorkspaceError("The chapter or Story Bible changed. Reopen the chapter record and review fresh suggestions.")
    if after not in workspace.order or workspace.order.index(after) < workspace.order.index(review.chapter_id):
        raise WorkspaceError("Choose the source chapter or a later chapter for availability.")
    if not any("kind" not in fact for fact in group["facts"]):
        raise WorkspaceError("Resolve the identity or canon conflict before drafting this suggestion.")
    source = {"source_chapter": review.chapter_id, "source_body_sha256": summary["source_body_sha256"],
              "source_summary_sha256": summary["sha256"]}
    if path := group.get("target_path"):
        target = describe_entry(path, workspace.read(path))
        duplicate = any(match["path"] != path and match["category"] == target["category"]
                        for match in duplicate_entries(workspace, target["title"], target["aliases"])
                        + group["matches"])
        if duplicate:
            raise WorkspaceError("This subject matches multiple Story Bible entries. Review the existing entries first.")
        if category != "lore":
            raise WorkspaceError("Save a proposed addition as a dated lore entry linked to the existing subject.")
        source["updates_entry"] = path
        return source, []
    return source, group["matches"]


def chapter_record(workspace: Workspace, chapter_id: str) -> dict:
    summary = read_summary(workspace, chapter_id)
    if summary is None:
        return {"summary": None, "stale": False, "suggestions": []}
    digest = summary.metadata["source_body_sha256"]
    current = body_digest(workspace.chapters[chapter_id].body)
    result = {"summary": {"body": summary.body, "sha256": summary.sha256, "source_body_sha256": digest},
              "stale": current != digest, "suggestions": []}
    try:
        result.update(_lore_for_summary(workspace, chapter_id, summary))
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
                issue = "Continuity proposals could not be read."
                result["suggestions_issue"] = " ".join(filter(None, [result.get("suggestions_issue"), issue]))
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


def _validate_lore(
    items: list, body: str, bible_context: ChapterBibleContext | None,
) -> tuple[list[LoreSuggestion], int]:
    rows = bible_context.rows if bible_context else []
    by_id = {row["entry_id"]: row for row in rows}
    by_name: dict[tuple[str, str], set[str]] = {}
    compared: dict[str, list[str]] = {}
    for row in rows:
        for name in [row["title"], *row["aliases"]]:
            by_name.setdefault((row["category"], name_key(name)), set()).add(row["entry_id"])
        if "established_content" in row:
            compared.setdefault(row.get("updates_entry_id", row["entry_id"]), []).append(row["established_content"])
    suggestions = []
    known = 0
    for raw_item in items:
        if isinstance(raw_item, dict) and raw_item.get("entry_id") == "":
            raw_item = raw_item | {"entry_id": None}
        try:
            item = LoreSuggestion.model_validate(raw_item)
        except ValidationError:
            continue
        if not item.evidence.strip() or item.evidence not in body:
            continue
        if item.entry_id is not None and by_id.get(item.entry_id, {}).get("category") != item.category:
            continue
        if item.kind in ("addition", "conflict", "known") and item.entry_id is None:
            continue
        matches = by_name.get((item.category, name_key(item.subject)), set())
        target = item.entry_id
        if item.kind in ("known", "conflict") and not compared.get(target):
            continue
        if item.kind == "known":
            known += 1
            continue
        if item.kind == "new" and target is not None:
            continue
        if item.kind in (None, "new") and target is None and len(matches) == 1:
            target = next(iter(matches))
            item = item.model_copy(update={"kind": "addition", "entry_id": target})
        if (item.kind in (None, "new") and matches) or (target and matches - {target}):
            item = item.model_copy(update={"kind": "ambiguous"})
        if item.kind == "addition" and any(
            name_key(item.fact) == name_key(line.strip().removeprefix("- "))
            for content in compared.get(target, []) for line in content.splitlines()
        ):
            known += 1
            continue
        suggestions.append(item)
    return suggestions, known


def save_analysis(
    root: Path, chapter_id: str, digest: str, expected_summary: str | None,
    directory: Path, response: str, cancelled: Event | None, propose_continuity: bool = False,
    bible_context: ChapterBibleContext | None = None,
) -> bool:
    """Publish the summary only after its linked lore file has been written."""
    try:
        raw = json.loads(response)
        if not isinstance(raw, dict):
            raise ValueError
        # Advertise the full schema, but validate optional lore independently of the recap.
        raw_suggestions = raw.pop("lore_suggestions", [])
        analysis = (ExtendedAnalysis if propose_continuity else ChapterAnalysis).model_validate(
            raw | {"lore_suggestions": []},
        )
    except ValueError:
        raise WorkspaceError("The model did not return a valid chapter record. Review the model and retry.") from None
    workspace = Workspace(root)
    chapter = workspace.chapters.get(chapter_id)
    if chapter is None or body_digest(chapter.body) != digest:
        raise WorkspaceError("The saved manuscript changed during analysis. Prepare a new preview.")
    invalid_suggestions_format = not isinstance(raw_suggestions, list)
    items = [] if invalid_suggestions_format else raw_suggestions
    suggestions, known = _validate_lore(items, chapter.body, bible_context)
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
        omitted_suggestions=len(items) - len(suggestions) - known, invalid_suggestions_format=invalid_suggestions_format,
        known_facts=known,
        bible_sources=bible_context.source_hashes if bible_context and suggestions else {},
        bible_links={path: row["updates_entry_id"] for path, row in zip(bible_context.source_hashes, bible_context.rows)
                     if "updates_entry_id" in row} if bible_context and suggestions else {},
        timeline_sha256=bible_context.timeline_sha256 if bible_context and suggestions else None,
    )
    replace_file(directory / "lore.json", (lore.model_dump_json(indent=2, exclude_defaults=True) + "\n").encode("utf-8"))
    target = workspace.resolve(summary_path(chapter_id), missing_ok=True)
    if cancelled is not None and cancelled.is_set():
        return False
    if bible_context is not None:
        from .context import chapter_bible_context

        current_bible = chapter_bible_context(Workspace(root), chapter_id, bible_context.excluded_paths)
        if current_bible.sha256 != bible_context.sha256:
            raise WorkspaceError("The Story Bible changed during analysis. Prepare a new preview.")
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
