"""Validate and store chapter recaps derived from saved manuscript prose."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from hashlib import sha256
from pathlib import Path
from threading import Event
from uuid import uuid4
from typing import TYPE_CHECKING, Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, field_validator

from .bible import Category, create_entry, describe_entry, duplicate_entries, entry_id, name_key
from .character_history import (
    CharacterHistory, NoteKind, Phase, ReferenceNote, StateChange, boundary_for, read_history,
    resolve_state, state_key, validate_history,
)
from .character_profiles import (
    Outfit, PERSONALITY_GROUPS, PROFILE_GROUPS, Profile, ProfileField, ProfileSection, profile_values_at,
    read_profile, review_digest,
)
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
    'Keep incidental circumstances, incidental characters, scene-specific conflicts and ordinary '
    'environmental descriptions in the recap. Do not predict the next scene. '
    'Suggest only narratively significant facts supported by the supplied manuscript. '
    'Return an empty lore_suggestions array if nothing warrants a Story Bible entry. '
    'Twelve facts is an upper limit, not a target. Use one consistent subject name and category '
    'for related facts. For example, facts about Saya’s appearance, personality, background, '
    'equipment, training and abilities all use subject Saya and category character. '
    'Put the claim in fact and a short, contiguous excerpt from the saved manuscript in evidence. '
    'Copy the excerpt exactly, including punctuation and Markdown. Do not add quotation marks, ellipses, '
    'or other wrappers to the excerpt. Split compound claims when they need separate evidence. '
    'Omit any claim without an exact supporting quotation. '
    'Use empty arrays where appropriate. Do not write file paths or change canon.'
)

BIBLE_INSTRUCTION = (
    " The first user message is the saved manuscript. The second contains Story Bible data for comparison, "
    "including opaque entry_id values, aliases and categories. established_content and profile_fields contain "
    "approved prior canon at this chapter's timeline. Identities without contents can resolve names, including drafts "
    "and later entries, but provide no established facts. An updates_entry_id links a dated addition "
    "to its existing subject. Form the recap and quote evidence from the manuscript alone. "
    "For each suggested fact include kind and entry_id. Use new with a null entry_id for a new subject. "
    "Use addition with the existing subject's entry_id for genuinely new facts about it, including when "
    "the manuscript uses an alias. Keep one existing ID for the subject's related facts. Omit established "
    "facts, including paraphrases. If reporting an already-known fact, use known with its entry_id. "
    "Use ambiguous with a possible entry_id or null for uncertain identity. Use conflict with the existing "
    "entry_id when a supported manuscript claim contradicts established content. Flag conflicts for author "
    "review, and preserve uncertainty rather than treating a character's unconfirmed belief as a contradiction."
)

CHARACTER_INSTRUCTION = (
    " For character facts use category character and destination profile, discrepancy, outfit, presentation, "
    "condition, relationship or reference. For other categories leave destination unset. Use fact for the "
    "content of every suggestion. Each profile or discrepancy must also have section (appearance or personality), "
    "group (existing or custom), and label (descriptive attribute name). For a semantically equivalent attribute, "
    "reuse the section, group and label from profile_fields and copy its id into field_id. Compare against "
    "the supplied value at the chapter's timeline boundary. Classify each character fact with classification: "
    "known (same information even when paraphrased), new (genuinely new), refinement (adds compatible detail "
    "to an existing value without contradicting it), conflict (contradicts the established value), or "
    "chapter_state (temporary or chapter-dependent). Omit known facts. Set match_ambiguous to true when "
    "the attribute match is uncertain and false otherwise. Leave field_id unset when no unique match can be made. "
    "Use profile with kind new for a new character or addition for a new attribute on an existing character. "
    "Use discrepancy with kind conflict for a contradiction, or kind addition and classification refinement "
    "for compatible additional detail. Provide field_id only for a supplied field. "
    "Use a custom label when existing labels are insufficient, and propose only one value per attribute "
    "(Eye Color, Eyes and Eye Colour are one attribute when they describe eye color). "
    "Leave unspecified physical characteristics and personality traits out. Require explicit description "
    "or clear manuscript evidence for a durable trait. A temporary reaction alone does not establish a trait. "
    "Distinguish natural features and enduring traits from emotions, injuries, disguises and clothing. "
    "For outfit, presentation, condition and relationship, use a short, consistent label for the state and put "
    "its description in fact. Use phase opening only when established at the start of the chapter, otherwise use "
    "ending for a meaningful change that persists through the last line. "
    "For relationships use the subject's perspective and the other existing character's entry ID in related_entry_id. "
    "Use label Trust, Friendship, Loyalty, Romance, Rivalry, Hostility, Family or Professional. "
    "For reference use note_category background, history, training, ability, possession, discovery or other. "
    "Use null for unused fields when the response schema requires them. Keep one identity per character and "
    "omit previously established and incidental facts. "
    'Example suggestion: {"category":"character","subject":"Mira","kind":"new","entry_id":null,'
    '"destination":"profile","classification":"new","section":"appearance","group":"Face and hair",'
    '"label":"Eye color","fact":"Gray","evidence":"Mira had gray eyes.","field_id":null,'
    '"match_ambiguous":false,"phase":null,"related_entry_id":null,"note_category":null}'
)

PROPOSAL_INSTRUCTION = (
    " Also include continuity_proposals, up to five durable details with kind, subjects, description "
    "and a short exact evidence quotation. Kinds are detail, promise, object, trait, relationship, "
    "knowledge and foreshadowing. Use an empty array when appropriate."
)


RecapText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2400)]
LoreKind = Literal["new", "addition", "known", "ambiguous", "conflict"]


CharacterDestination = Literal[
    "profile", "discrepancy", "outfit", "presentation", "condition", "relationship", "reference", "incidental",
]
PROFILE_DESTINATIONS = {"profile", "discrepancy"}
STATE_DESTINATIONS = {"outfit", "presentation", "condition", "relationship"}
PROFILE_KEYS = {name_key(label): (group, label) for group, labels in PROFILE_GROUPS.items() for label in labels}
PROFILE_ALIASES = {"eyes": "eye color", "eye colour": "eye color", "hair colour": "hair color"}
OUTFIT_LABELS = {"clothing", "clothes", "current outfit", "outfit", "wardrobe"}
RELATIONSHIP_LABELS = {"trust", "friendship", "loyalty", "romance", "rivalry", "hostility", "family", "professional"}
AttributeName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
FactClassification = Literal["known", "new", "refinement", "conflict", "chapter_state"]


class LoreSuggestion(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    category: Category
    subject: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)]
    fact: RecapText
    evidence: Annotated[str, StringConstraints(min_length=1, max_length=600)]
    kind: LoreKind | None = None
    entry_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{24}$")

    destination: CharacterDestination | None = None
    label: str | None = Field(default=None, max_length=120)
    section: ProfileSection | None = None
    group: AttributeName | None = None
    field_id: str | None = Field(default=None, min_length=1, max_length=100)
    classification: FactClassification | None = None
    match_ambiguous: bool = False
    phase: Phase | None = None
    related_entry_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{24}$")
    note_category: NoteKind | None = None

    @field_validator("subject")
    @classmethod
    def one_line(cls, value: str) -> str:
        if len(value.splitlines()) != 1 or any(ord(char) < 32 for char in value):
            raise ValueError("A subject must fit on one line")
        return value


class AnalysisLoreSuggestion(LoreSuggestion):
    kind: LoreKind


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
    unmatched_evidence: int | None = Field(default=None, ge=0)
    invalid_suggestions_format: bool = False
    omitted_continuity: int = Field(default=0, ge=0)
    known_facts: int = Field(default=0, ge=0)
    dismissed: list[int] = Field(default_factory=list)
    bible_sources: dict[str, str | None] = Field(default_factory=dict)
    bible_links: dict[str, str] = Field(default_factory=dict)
    bible_excluded: list[str] = Field(default_factory=list)
    comparison_hashes: dict[str, str] = Field(default_factory=dict)
    timeline_sha256: str | None = None
    character_timeline_sha256: str | None = None


class RecordLoreDraft(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    chapter_id: str
    summary_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    suggestion_id: str
    facts: list[int] | None = Field(default=None, min_length=1)


class ReferenceNoteEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    index: int
    value: RecapText


class CharacterFactApproval(RecordLoreDraft):
    facts: list[int] = Field(min_length=1)
    reference_edits: list[ReferenceNoteEdit] = Field(default_factory=list)


def body_digest(body: str) -> str:
    return sha256(body.encode("utf-8")).hexdigest()


def _comparison_hash(row: dict) -> str:
    return body_digest(json.dumps(row, sort_keys=True, ensure_ascii=False))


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


def _read_saved_lore(workspace: Workspace, chapter_id: str, summary: Document) -> tuple[Path, SavedLore] | None:
    if summary.metadata.get("manually_confirmed"):
        return None
    run_id = summary.metadata.get("run_id")
    if run_id is None:
        return None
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
    return path, data


def _lore_fact_digest(category: str, subject: str, fact: str, evidence: str) -> str:
    return body_digest(json.dumps([category, name_key(subject), fact, evidence], ensure_ascii=False))


def _saved_draft_facts(
    workspace: Workspace, chapter_id: str, summary: Document, bible_paths: Iterable[str],
) -> tuple[set[str], dict[str, set[str]], set[str]]:
    accepted = set()
    legacy: dict[str, set[str]] = {}
    current_drafts = set()
    for path in bible_paths:
        if not path.startswith("bible/"):
            continue
        try:
            doc = workspace.read(path)
        except WorkspaceError:
            continue
        meta = doc.metadata
        if (meta.get("source_chapter") != chapter_id or not isinstance(meta.get("source_summary_sha256"), str)
                or meta.get("source_body_sha256") != summary.metadata["source_body_sha256"]):
            continue
        if meta["source_summary_sha256"] == summary.sha256:
            current_drafts.add(path)
        if "source_lore_facts" in meta:
            digests = meta["source_lore_facts"]
            if isinstance(digests, list):
                accepted.update(digest for digest in digests if isinstance(digest, str))
            continue
        # Older drafts retain the seeded Markdown but no per-fact provenance.
        body = doc.body.replace("\r\n", "\n").strip()
        facts = {body}
        facts.update(re.sub(r"(?m)^  ", "", part).strip() for part in re.split(r"(?m)^- ", body)[1:])
        target = meta.get("updates_entry")
        if isinstance(target, str):
            keys = [entry_id(target)]
        else:
            entry = describe_entry(path, doc)
            keys = [f"{entry['category']}:{name_key(name)}" for name in [entry["title"], *entry["aliases"]]]
        for key in keys:
            legacy.setdefault(key, set()).update(facts)
    return accepted, legacy, current_drafts


def _lore_for_summary(workspace: Workspace, chapter_id: str, summary: Document) -> dict:
    stored = _read_saved_lore(workspace, chapter_id, summary)
    if stored is None:
        return {}
    _, data = stored
    groups = {}
    matches_by_name = {}
    current_bible = None
    if data.timeline_sha256:
        from .context import chapter_bible_context

        available_paths = set(workspace.document_paths()) if data.bible_excluded else set()
        current_bible = chapter_bible_context(workspace, chapter_id, tuple(
            path for path in data.bible_excluded if path in available_paths
        ))
    paths_by_id = {entry_id(path): path for path in data.bible_sources}
    current_rows = {row["entry_id"]: row for row in current_bible.rows} if current_bible else {}
    accepted, legacy, current_drafts = set(), {}, set()
    if any(item.destination is None and item.kind not in ("ambiguous", "conflict") for item in data.suggestions):
        paths = current_bible.source_hashes if current_bible else workspace.document_paths()
        accepted, legacy, current_drafts = _saved_draft_facts(workspace, chapter_id, summary, paths)
    current_links: dict[str, set[str]] = {}
    if current_bible:
        for source in current_bible.source_hashes:
            linked = current_rows[entry_id(source)].get("updates_entry_id")
            if linked and source not in current_drafts:
                current_links.setdefault(linked, set()).add(source)
    timeline_changed = current_bible is not None and (
        current_bible.timeline_sha256 != data.timeline_sha256 or
        (data.character_timeline_sha256 is not None and
         current_bible.character_timeline_sha256 != data.character_timeline_sha256)
    )
    for index, suggestion in enumerate(data.suggestions):
        if index in data.dismissed:
            continue
        name = name_key(suggestion.subject)
        target_id = suggestion.entry_id
        path = paths_by_id.get(target_id)
        targeted = current_bible is not None and suggestion.kind in ("addition", "conflict") and path is not None
        subject = current_rows.get(target_id, {}).get("title", suggestion.subject) if targeted else suggestion.subject
        subject_key = f"{suggestion.category}:{name_key(subject)}"
        key = target_id if targeted else subject_key
        if suggestion.destination is None and suggestion.kind not in ("ambiguous", "conflict"):
            fact_digest = _lore_fact_digest(suggestion.category, subject, suggestion.fact, suggestion.evidence)
            fact_text = suggestion.fact.replace("\r\n", "\n")
            if fact_digest in accepted or fact_text in legacy.get(key, ()) or fact_text in legacy.get(subject_key, ()):
                continue
        if name not in matches_by_name:
            matches_by_name[name] = duplicate_entries(workspace, suggestion.subject, [])
        if key not in groups:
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
                           or current_bible.source_hashes[source] != data.bible_sources[source]
                           or (source in data.comparison_hashes and
                               _comparison_hash(current_rows[entry_id(source)]) != data.comparison_hashes[source])
                           for source in relevant),
                )
        group = groups[key]
        if suggestion.related_entry_id and current_bible is not None:
            partner = paths_by_id.get(suggestion.related_entry_id)
            if (partner not in current_bible.source_hashes or
                    current_bible.source_hashes.get(partner) != data.bible_sources.get(partner)):
                group["review_stale"] = True
        if path and target_id in current_rows and not any(match["path"] == path for match in group["matches"]):
            try:
                group["matches"].insert(0, describe_entry(path, workspace.read(path)))
            except WorkspaceError:
                pass
        fact = {"index": index, "fact": suggestion.fact, "evidence": suggestion.evidence}
        if suggestion.destination is not None:
            candidates = [path] if path and target_id in current_rows else [
                match["path"] for match in matches_by_name[name] if match["category"] == "character"
            ]
            if (suggestion.kind in ("new", "addition", "conflict") and len(candidates) == 1
                    and (suggestion.kind != "conflict" or suggestion.destination in PROFILE_DESTINATIONS)):
                try:
                    if _already_recorded(workspace, chapter_id, workspace.read(candidates[0]), suggestion):
                        continue
                except WorkspaceError:
                    pass
            fact.update(suggestion.model_dump(include={
                "destination", "label", "section", "group", "field_id", "phase", "note_category", "match_ambiguous",
            }, exclude_none=True, exclude_defaults=True))
            if other := current_rows.get(suggestion.related_entry_id):
                fact["related_title"] = other["title"]
                fact["related_path"] = paths_by_id[suggestion.related_entry_id]
        if suggestion.kind in ("ambiguous", "conflict"):
            fact["kind"] = suggestion.kind
        if suggestion.destination is not None or suggestion.classification is not None:
            fact["classification"] = suggestion.classification or (
                "chapter_state" if suggestion.destination in STATE_DESTINATIONS else
                "conflict" if suggestion.kind == "conflict" else "new"
            )
        if suggestion.destination in PROFILE_DESTINATIONS:
            compared_field = next((field for field in current_rows.get(target_id, {}).get("profile_fields", [])
                                   if field["id"] == suggestion.field_id), None)
            if compared_field:
                fact["existing_value"] = compared_field["value"]
        group["facts"].append(fact)
        # Merge alias matches from every displayed spelling without repeating a lookup per fact.
        group["matches"].extend(match for match in matches_by_name[name]
                                if all(prior["path"] != match["path"] for prior in group["matches"]))
    lore = {"suggestions": [group for group in groups.values() if group["facts"]]}
    if data.omitted_suggestions:
        lore["omitted_lore_suggestions"] = data.omitted_suggestions
        if data.unmatched_evidence is not None:
            lore["unmatched_lore_evidence"] = data.unmatched_evidence
    if data.known_facts:
        lore["known_lore_facts"] = data.known_facts
    if data.omitted_continuity:
        lore["omitted_continuity_proposals"] = data.omitted_continuity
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
    if any("destination" in fact for fact in group["facts"]):
        raise WorkspaceError("Review classified character facts in the character workflow.")
    selectable = {fact["index"]: fact for fact in group["facts"] if "kind" not in fact}
    if not selectable:
        raise WorkspaceError("Resolve the identity or canon conflict before drafting this suggestion.")
    source = {"source_chapter": review.chapter_id, "source_body_sha256": summary["source_body_sha256"],
              "source_summary_sha256": summary["sha256"]}
    if review.facts is not None:
        if set(review.facts) - selectable.keys():
            raise WorkspaceError("Choose current, non-conflicting Story Bible facts.")
        source["source_lore_facts"] = [
            _lore_fact_digest(group["category"], group["subject"], selectable[index]["fact"], selectable[index]["evidence"])
            for index in dict.fromkeys(review.facts)
        ]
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


def approve_character_facts(workspace: Workspace, approval: CharacterFactApproval) -> dict:
    chapter_id = approval.chapter_id
    if chapter_id not in workspace.chapters:
        raise WorkspaceError("The source chapter is no longer available.")
    record = chapter_record(workspace, chapter_id)
    summary = record["summary"]
    group = next((item for item in record["suggestions"] if item["id"] == approval.suggestion_id), None)
    if (not summary or summary["sha256"] != approval.summary_sha256 or record["stale"]
            or not group or group["category"] != "character" or group.get("review_stale")):
        raise WorkspaceError("The source or Story Bible changed. Review current character suggestions.")
    path = group.get("target_path")
    selectable = {item["index"]: item for item in group["facts"] if "destination" in item and "kind" not in item
                  and not item.get("match_ambiguous")
                  and item.get("classification") not in ("known", "refinement", "conflict")
                  and not (path and item["destination"] in PROFILE_DESTINATIONS)}
    if set(approval.facts) - selectable.keys():
        raise WorkspaceError("Choose current, non-conflicting character facts.")
    edited = {item.index: item.value for item in approval.reference_edits}
    if (len(edited) != len(approval.reference_edits) or set(edited) - set(approval.facts)
            or any(selectable[index]["destination"] != "reference" for index in edited)):
        raise WorkspaceError("Edits must belong to selected reference notes.")
    subject = group["subject"]
    current = workspace.read(path) if path else None
    entry = describe_entry(path, current) if current else None
    duplicates = duplicate_entries(workspace, subject, entry["aliases"] if entry else [])
    if any(match["category"] == "character" and match["path"] != path for match in duplicates + group["matches"]):
        raise WorkspaceError("This name matches an existing character. Review their Story Bible entry first.")
    profile = read_profile(current) if current else Profile()
    history = read_history(current) if current else CharacterHistory()
    prior_changes = {(item.chapter_id, item.phase, state_key(item)) for item in history.changes}
    body_hash = summary["source_body_sha256"]
    for index in dict.fromkeys(approval.facts):
        fact = selectable[index]
        value = fact["fact"]
        destination = fact["destination"]
        source = {"chapter_id": chapter_id, "evidence": fact["evidence"], "source_body_sha256": body_hash}
        identifier = uuid4().hex
        label = fact.get("label", "")
        if destination == "profile":
            group_name = fact.get("group") or PROFILE_KEYS[_profile_key(label)][0]
            section = fact.get("section") or _profile_section(group_name)
            if any(field.section == section and _profile_key(field.label) == _profile_key(label)
                   for field in profile.fields):
                raise WorkspaceError("Select one proposed value for each profile field.")
            profile.fields.append(ProfileField(
                id=identifier, label=label, group=group_name, value=value, section=section, provenance=source,
                visibility="selected" if name_key(group_name) == "adult anatomy" or name_key(label) == "measurements"
                else "eligible",
            ))
        elif destination == "reference":
            accepted = edited.get(index, value)
            history.notes.append(ReferenceNote(
                id=identifier, category=fact["note_category"], value=accepted, **source,
                proposal_sha256=body_digest(name_key(value)) if accepted != value else None,
            ))
        else:
            outfit_id = None
            if destination == "outfit" and profile is not None:
                boundary = boundary_for(workspace, chapter_id)
                outfit = next((outfit for outfit in profile.outfits if outfit.visibility != "private"
                               and (outfit.available_after is None or outfit.available_after == chapter_id or
                                    (outfit.available_after in workspace.chapters
                                     and workspace.order.index(outfit.available_after) <= boundary
                                     and workspace.chapters[outfit.available_after].metadata["canon_status"] == "canonical"))
                               and _same(outfit.description, value)), None)
                if not current and outfit is None:
                    outfit = Outfit(id=identifier, name=label, description=value, available_after=chapter_id)
                    profile.outfits.append(outfit)
                if outfit:
                    outfit_id = outfit.id
            change = StateChange(
                id=identifier, kind=destination, label=label, phase=fact.get("phase", "ending"),
                value=None if outfit_id else value, outfit_id=outfit_id, other_path=fact.get("related_path"), **source,
            )
            key = (chapter_id, change.phase, state_key(change))
            if key in prior_changes:
                raise WorkspaceError("Choose one change per state and phase, or edit the existing chapter state in the Story Bible.")
            prior_changes.add(key)
            history.changes.append(change)
    validate_history(workspace, path or "", history, profile)
    metadata = {"character_history": history.model_dump(exclude_none=True)}
    fresh = Workspace(workspace.root)
    fresh_summary = read_summary(fresh, chapter_id)
    if (chapter_id not in fresh.chapters or body_digest(fresh.chapters[chapter_id].body) != body_hash
            or fresh_summary is None or fresh_summary.sha256 != approval.summary_sha256
            or fresh.project.sha256 != workspace.project.sha256):
        raise WorkspaceError("The saved manuscript changed. Reopen the chapter record.")
    if current is None:
        metadata.update(
            profile_version=1, character_profile=profile.model_dump(mode="json"),
            profile_review=review_digest(profile, ""),
            source_chapter=chapter_id, source_body_sha256=body_hash, source_summary_sha256=summary["sha256"],
        )
        return create_entry(workspace, "character", subject, "", [], chapter_id, chapter_source=metadata)
    target = workspace.resolve(path)
    original = target.read_bytes()
    if sha256(original).hexdigest() != current.sha256:
        raise WorkspaceError("The character changed. Reopen the chapter record.")
    updated = edit_markdown(original, current, current.body, metadata)
    if target.read_bytes() != original:
        raise WorkspaceError("The character changed during saving.")
    replace_file(target, updated)
    saved = parse_markdown(updated.decode("utf-8"), path)
    return describe_entry(path, saved) | {"body": saved.body, "sha256": saved.sha256}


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


def chapter_profile_review(workspace: Workspace, chapter_id: str, path: str) -> dict | None:
    if chapter_id not in workspace.chapters:
        return None
    record = chapter_record(workspace, chapter_id)
    for group in record["suggestions"]:
        if group.get("target_path") != path:
            continue
        facts = [fact for fact in group["facts"] if fact.get("destination") in PROFILE_DESTINATIONS]
        if facts:
            return {
                "summary_sha256": record["summary"]["sha256"],
                "source_body_sha256": record["summary"]["source_body_sha256"],
                "stale": record["stale"] or group.get("review_stale", False),
                "facts": facts,
            }
    return None


def dismiss_profile_proposal(workspace: Workspace, chapter_id: str, expected: str, index: int) -> None:
    summary = read_summary(workspace, chapter_id)
    if summary is None or summary.sha256 != expected:
        raise WorkspaceError("The chapter record changed. Reopen it before dismissing a proposal.")
    stored = _read_saved_lore(workspace, chapter_id, summary)
    if stored is None:
        raise WorkspaceError("The profile proposal is no longer available.")
    path, data = stored
    if not 0 <= index < len(data.suggestions) or data.suggestions[index].destination not in PROFILE_DESTINATIONS:
        raise WorkspaceError("The profile proposal is no longer available.")
    if index not in data.dismissed:
        data.dismissed.append(index)
        replace_file(path, (data.model_dump_json(indent=2, exclude_defaults=True) + "\n").encode("utf-8"))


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


def _same(first: str | None, second: str) -> bool:
    return first is not None and name_key(first) == name_key(second)


def _profile_key(label: str) -> str:
    key = name_key(re.sub(r"[_\-‐‑]+", " ", label))
    return PROFILE_ALIASES.get(key, key)


def _profile_section(group: str) -> ProfileSection:
    return "personality" if group in PERSONALITY_GROUPS else "appearance"


def _already_recorded(workspace: Workspace, chapter_id: str, doc: Document, item: LoreSuggestion) -> bool:
    profile = read_profile(doc)
    if item.destination in PROFILE_DESTINATIONS:
        if not profile or item.match_ambiguous:
            return False
        values = profile_values_at(workspace, profile, boundary_for(workspace, chapter_id))
        return any((field.id == item.field_id if item.field_id else
                    _profile_key(field.label) == _profile_key(item.label or ""))
                   and _same(values.get(field.id), item.fact)
                   for field in profile.fields)
    history = read_history(doc)
    boundary = boundary_for(workspace, chapter_id)
    if item.destination == "reference":
        proposed = body_digest(name_key(item.fact))
        return any((_same(note.value, item.fact) or note.proposal_sha256 == proposed) and (
            note.chapter_id == chapter_id or
            (note.chapter_id in workspace.chapters and workspace.order.index(note.chapter_id) <= boundary
             and workspace.chapters[note.chapter_id].metadata["canon_status"] == "canonical"))
                   for note in history.notes)
    if item.destination in ("outfit", "presentation", "condition", "relationship"):
        for previous in resolve_state(workspace, chapter_id, history, ending=item.phase != "opening").values():
            if previous.kind != item.destination:
                continue
            value = previous.value
            if previous.kind == "outfit" and previous.outfit_id and profile:
                value = next((outfit.description for outfit in profile.outfits if outfit.id == previous.outfit_id), None)
            if (previous.kind == "outfit" or _same(previous.label, item.label or "")) and (
                not previous.other_path or entry_id(previous.other_path) == item.related_entry_id
            ) and (_same(value, item.fact) or (
                previous.chapter_id == chapter_id and previous.evidence == item.evidence
                and previous.source_body_sha256 == body_digest(workspace.chapters[chapter_id].body)
            )):
                return True
    return False


def _classify_profile(item: LoreSuggestion, row: dict, profile: Profile | None) -> LoreSuggestion | None:
    label = (item.label or "").strip()
    if not label or any(not value.isprintable() for value in (label, item.group or " ")):
        return None
    fields = profile.fields if profile else []
    key = _profile_key(label)
    matched = [field for field in fields if _profile_key(field.label) == key]
    ambiguous = item.match_ambiguous or len(matched) > 1
    if item.field_id:
        if not any(field["id"] == item.field_id for field in row.get("profile_fields", [])):
            return None
        field = next((field for field in fields if field.id == item.field_id), None)
        if field is None:
            return None
        ambiguous |= any(other.id != field.id and _profile_key(other.label) == _profile_key(field.label)
                         for other in fields) or any(other.id != field.id for other in matched)
        matched = [field]
    updates = {"match_ambiguous": ambiguous, "field_id": None}
    if len(matched) == 1 and not ambiguous:
        field = matched[0]
        updates.update(label=field.label, group=field.group, section=field.section, field_id=field.id)
    elif item.group and item.section:
        default = PROFILE_KEYS.get(key)
        if default and item.section == _profile_section(default[0]):
            label = default[1]
        updates.update(label=label)
    elif item.group is None and item.section is None and key in PROFILE_KEYS:
        group, label = PROFILE_KEYS[key]  # Older responses supplied the preset label alone.
        updates.update(label=label, group=group, section=_profile_section(group))
    else:
        return None
    classification = item.classification
    if classification == "known" or item.kind == "known":
        return item.model_copy(update=updates | {"classification": "known"})
    correction = (bool(matched) or ambiguous or item.destination == "discrepancy" or item.kind == "conflict"
                  or classification in ("refinement", "conflict"))
    if correction and not item.entry_id and not ambiguous:
        return None
    if classification == "refinement" and not matched and not ambiguous:
        return None
    if correction:
        classification = "refinement" if classification == "refinement" else "conflict"
        updates.update(destination="discrepancy", classification=classification)
        if item.kind != "ambiguous":
            updates.update(kind="conflict" if classification == "conflict" else "addition")
    else:
        updates.update(classification="new")
        if item.kind != "ambiguous":
            updates.update(destination="profile", kind="addition" if item.entry_id else "new")
    return item.model_copy(update=updates)


def _classify(item: LoreSuggestion, by_id: dict) -> LoreSuggestion | None:
    destination = item.destination
    if destination is None:
        return item
    if item.category != "character" or destination == "incidental":
        return None
    if destination in STATE_DESTINATIONS and not (item.label or "").strip():
        return None
    if destination == "relationship" and (
        by_id.get(item.related_entry_id, {}).get("category") != "character" or
        item.related_entry_id == item.entry_id or name_key(item.label or "") not in RELATIONSHIP_LABELS
    ):
        return None
    if destination == "reference" and not item.note_category:
        return None
    if destination in STATE_DESTINATIONS:
        return item.model_copy(update={"classification": "chapter_state"})
    return item


def _validate_lore(
    items: list, body: str, bible_context: ChapterBibleContext | None,
    workspace: Workspace, chapter_id: str,
) -> tuple[list[LoreSuggestion], int, int]:
    rows = bible_context.rows if bible_context else []
    by_id = {row["entry_id"]: row for row in rows}
    by_name: dict[tuple[str, str], set[str]] = {}
    compared: dict[str, list[str]] = {}
    paths_by_id = {entry_id(path): path for path, digest in bible_context.source_hashes.items()
                   if digest is not None} if bible_context else {}
    for row in rows:
        for name in [row["title"], *row["aliases"]]:
            by_name.setdefault((row["category"], name_key(name)), set()).add(row["entry_id"])
        if "established_content" in row:
            compared.setdefault(row.get("updates_entry_id", row["entry_id"]), []).append(row["established_content"])
    suggestions = []
    fingerprints = set()
    profile_slots = {}
    known = 0
    unmatched_evidence = 0
    for raw_item in items:
        if isinstance(raw_item, dict):
            raw_item = {key: (None if key in {"entry_id", "related_entry_id", "field_id"} and value == "" else value)
                        for key, value in raw_item.items()}
            value = raw_item.pop("value", None)
            if value is not None:
                # Older prompts used value for profiles and could leave fact blank.
                fact = raw_item.get("fact")
                if isinstance(fact, str) and not fact.strip():
                    fact = None
                if (raw_item.get("destination") not in ("profile", "discrepancy")
                        or fact not in (None, value)):
                    continue
                raw_item["fact"] = value
        try:
            item = LoreSuggestion.model_validate(raw_item)
        except ValidationError:
            continue
        if not item.evidence.strip() or item.evidence not in body:
            unmatched_evidence += 1
            continue
        if item.entry_id is not None and (item.entry_id not in paths_by_id
                                          or by_id[item.entry_id]["category"] != item.category):
            continue
        if item.related_entry_id is not None and (
            item.destination != "relationship" or by_id.get(item.related_entry_id, {}).get("category") != "character"
            or item.related_entry_id not in paths_by_id
        ):
            continue
        if item.field_id and item.destination not in PROFILE_DESTINATIONS:
            continue
        if item.destination in PROFILE_DESTINATIONS:
            if item.category != "character":
                continue
            if _profile_key(item.label or "") in OUTFIT_LABELS and not item.field_id:
                if item.kind not in ("known", "conflict", "ambiguous"):
                    item = item.model_copy(update={"destination": "outfit"})
            elif item.classification == "chapter_state":
                continue
        if item.kind in ("addition", "conflict", "known") and item.entry_id is None:
            continue
        matches = by_name.get((item.category, name_key(item.subject)), set())
        target = item.entry_id
        if item.classification == "known" and not (target or matches):
            continue
        if target and matches and target not in matches and item.destination:
            continue
        if (item.kind in ("known", "conflict") and not compared.get(target)
                and item.destination not in ("profile", "discrepancy")):
            continue
        if (item.kind == "known" or item.classification == "known") and item.destination not in PROFILE_DESTINATIONS:
            known += 1
            continue
        if item.kind == "new" and target is not None:
            continue
        if item.kind in (None, "new") and target is None and len(matches) == 1:
            target = next(iter(matches))
            item = item.model_copy(update={"kind": "addition", "entry_id": target})
        if (item.kind in (None, "new") and matches) or (
            target and (matches - {target} or (item.destination and target not in matches))
        ):
            item = item.model_copy(update={"kind": "ambiguous"})
        if item.destination in PROFILE_DESTINATIONS:
            try:
                doc = workspace.read(paths_by_id[target]) if target in paths_by_id else None
                item = _classify_profile(item, by_id.get(target, {}), read_profile(doc) if doc else None)
                if item and (item.classification == "known" or (
                    doc and item.kind != "ambiguous" and _already_recorded(workspace, chapter_id, doc, item)
                )):
                    known += 1
                    continue
            except WorkspaceError:
                continue
        elif target and item.destination and item.kind == "addition" and target in paths_by_id:
            try:
                if _already_recorded(workspace, chapter_id, workspace.read(paths_by_id[target]), item):
                    known += 1
                    continue
            except WorkspaceError:
                continue
        if item is not None:
            item = _classify(item, by_id)
        if item is None:
            continue
        if item.kind == "addition" and any(
            name_key(item.fact) == name_key(line.strip().removeprefix("- "))
            for content in compared.get(target, []) for line in content.splitlines()
        ):
            known += 1
            continue
        if item.destination in PROFILE_DESTINATIONS:
            slot = (item.entry_id or name_key(item.subject), item.field_id or _profile_key(item.label or ""))
            value = name_key(item.fact)
            alternatives = profile_slots.setdefault(slot, {})
            if value in alternatives:
                known += 1
                continue
            if alternatives:
                for position in alternatives.values():
                    suggestions[position] = suggestions[position].model_copy(update={"match_ambiguous": True})
                item = item.model_copy(update={"match_ambiguous": True})
            alternatives[value] = len(suggestions)
        elif item.destination:
            key = (item.entry_id or name_key(item.subject), item.destination, name_key(item.label or ""),
                   item.phase, item.related_entry_id, name_key(item.fact))
            if key in fingerprints:
                known += 1
                continue
            fingerprints.add(key)
        suggestions.append(item)
    return suggestions, known, unmatched_evidence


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
        raw_continuity = raw.pop("continuity_proposals", []) if propose_continuity else []
        analysis = ChapterAnalysis.model_validate(raw | {"lore_suggestions": []})
    except ValueError:
        raise WorkspaceError("The model did not return a valid chapter record. Review the model and retry.") from None
    workspace = Workspace(root)
    chapter = workspace.chapters.get(chapter_id)
    if chapter is None or body_digest(chapter.body) != digest:
        raise WorkspaceError("The saved manuscript changed during analysis. Prepare a new preview.")
    invalid_suggestions_format = not isinstance(raw_suggestions, list)
    items = [] if invalid_suggestions_format else [
        item for item in raw_suggestions if not isinstance(item, dict) or
        item.get("category") != "character" or item.get("destination") != "incidental"
    ]
    suggestions, known, unmatched_evidence = _validate_lore(items, chapter.body, bible_context, workspace, chapter_id)
    proposals = []
    omitted_continuity = int(not isinstance(raw_continuity, list))
    if isinstance(raw_continuity, list):
        for raw_item in raw_continuity:
            try:
                proposal = Proposal.model_validate(raw_item)
                if not proposal.evidence.strip() or proposal.evidence not in chapter.body:
                    raise ValueError
            except ValueError:
                omitted_continuity += 1
            else:
                proposals.append(proposal)
    if proposals:
        unique = {}
        for item in proposals:
            unique.setdefault((item.kind, item.evidence), item.model_dump())
        replace_file(directory / "continuity-proposals.json", json.dumps(
            {"body_sha256": digest, "items": list(unique.values())}, ensure_ascii=False,
        ).encode("utf-8"))
    omitted = len(items) - len(suggestions) - known
    lore = SavedLore(
        chapter_id=chapter_id, source_body_sha256=digest, suggestions=suggestions,
        omitted_suggestions=omitted, unmatched_evidence=unmatched_evidence if omitted else None,
        invalid_suggestions_format=invalid_suggestions_format,
        known_facts=known, omitted_continuity=omitted_continuity,
        bible_sources=bible_context.source_hashes if bible_context and suggestions else {},
        bible_links={path: row["updates_entry_id"] for path, row in zip(bible_context.source_hashes, bible_context.rows)
                     if "updates_entry_id" in row} if bible_context and suggestions else {},
        bible_excluded=list(bible_context.excluded_paths) if bible_context and suggestions else [],
        comparison_hashes={path: _comparison_hash(row) for path, row in zip(bible_context.source_hashes, bible_context.rows)}
        if bible_context and suggestions else {},
        timeline_sha256=bible_context.timeline_sha256 if bible_context and suggestions else None,
        character_timeline_sha256=(bible_context.character_timeline_sha256 if bible_context and
                                   any(item.destination for item in suggestions) else None),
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
