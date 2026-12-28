"""Versioned character profiles and the field-aware context renderer."""

from hashlib import sha256
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_serializer

from .bible import describe_entry, name_key
from .bible_import import canonical_json, original_text, provenance, source_file
from .character_history import CharacterHistory, StateChange, read_history, related_history, resolve_state, validate_history
from .metadata import Document, WorkspaceError, edit_markdown, parse_markdown
from .workspace import Workspace, replace_file, validate_id

Visibility = Literal["private", "selected", "eligible"]
ProfileSection = Literal["appearance", "personality"]
MAX_VALUE = 12000
PROFILE_GROUPS = {
    "Identity and silhouette": ("Names", "Aliases", "Species", "Age", "Height", "Proportions", "Frame", "Musculature", "Conditioning"),
    "Face and hair": ("Face shape", "Complexion", "Skin texture", "Eye color", "Gaze", "Brows", "Lashes", "Nose", "Mouth",
                      "Smile", "Hair color", "Hair texture", "Hair length", "Hairstyle"),
    "Body and measurements": ("Neck", "Shoulders", "Arms", "Hands", "Torso", "Chest", "Breasts", "Waist", "Abdomen",
                              "Back", "Hips", "Buttocks", "Thighs", "Legs", "Feet", "Measurements"),
    "Adult anatomy": ("External genital anatomy", "Internal anatomy", "Intimate markings", "Body hair", "Grooming",
                      "Anatomical variations", "Author-defined details"),
    "Distinguishing features": ("Scars", "Tattoos", "Birthmarks", "Ears", "Tail", "Horns", "Wings", "Species features",
                               "Visual continuity"),
    "Presentation and movement": ("Makeup", "Accessories", "Clothing", "Posture", "Gait", "Gestures", "Expressions",
                                  "Vocal texture", "Cadence"),
    "Personality and voice": ("Core disposition", "Values", "Motivations", "Strengths", "Flaws", "Boundaries", "Fears",
                              "Insecurities", "Triggers", "Humor", "Vocabulary", "Speech", "Example lines"),
    "Personality in context": ("Public behavior", "Private behavior", "Under pressure", "Relationship dynamics",
                               "Habits", "Development"),
}
PERSONALITY_GROUPS = {"Personality and voice", "Personality in context"}
FIELD_ALIASES = {"build": ("Identity and silhouette", "Frame"), "hair": ("Face and hair", "Hairstyle"),
                 "eyes": ("Face and hair", "Eye color"), "appearance": ("Identity and silhouette", "Frame"),
                 "physical appearance": ("Identity and silhouette", "Frame"),
                 "personality": ("Personality and voice", "Core disposition"),
                 "core": ("Personality and voice", "Core disposition"),
                 "voice": ("Personality and voice", "Speech"), "stress": ("Personality in context", "Under pressure"),
                 "distinctive markings": ("Distinguishing features", "Visual continuity")}


PROFILE_LABEL_ALIASES = {"eyes": "eye color", "eye colour": "eye color", "hair colour": "hair color"}


def profile_field_key(label: str) -> str:
    key = name_key(re.sub(r"[_\-‐‑]+", " ", label))
    return PROFILE_LABEL_ALIASES.get(key, key)


class ProfileModel(BaseModel):
    model_config = ConfigDict(extra="allow", strict=True)


class ProfileField(ProfileModel):
    id: str = Field(min_length=1, max_length=100)
    group: str = Field(min_length=1, max_length=120)
    label: str = Field(min_length=1, max_length=120)
    value: str = Field(min_length=1, max_length=MAX_VALUE)
    visibility: Visibility = "selected"
    section: ProfileSection = "appearance"
    available_after: str | None = None
    locked: bool = False

    @model_serializer(mode="wrap")
    def omit_unset_availability(self, serialize):
        data = serialize(self)
        if data.get("available_after") is None:
            data.pop("available_after", None)
        if not data.get("locked"):
            data.pop("locked", None)
        return data


class Outfit(ProfileModel):
    id: str = Field(min_length=1, max_length=100)
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(min_length=1, max_length=MAX_VALUE)
    visibility: Literal["private", "selected"] = "selected"
    available_after: str | None = None


class Change(ProfileModel):
    field_id: str
    after_chapter: str
    value: str = Field(min_length=1, max_length=MAX_VALUE)


class Profile(ProfileModel):
    fields: list[ProfileField] = Field(default_factory=list, max_length=150)
    outfits: list[Outfit] = Field(default_factory=list, max_length=60)
    changes: list[Change] = Field(default_factory=list, max_length=200)


class ProfileChoice(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    path: str
    fields: list[str] = Field(default_factory=list, max_length=60)
    outfit: str | None = None


class EditProfile(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    path: str
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    profile: Profile | None
    history: CharacterHistory | None = None
    chapter_id: str | None = None
    chapter_review_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    writing_reference: str = Field(default="", max_length=MAX_VALUE)
    approve_reference: bool = False


def is_character(path: str) -> bool:
    return path.startswith("bible/characters/")


def read_profile(doc: Document) -> Profile | None:
    if "profile_version" not in doc.metadata and "character_profile" not in doc.metadata:
        return None
    if not is_character(doc.path) or type(doc.metadata.get("profile_version")) is not int or doc.metadata["profile_version"] != 1:
        raise WorkspaceError(f"{doc.path}: unsupported character profile version.")
    try:
        profile = Profile.model_validate(doc.metadata.get("character_profile"))
        validate_profile(profile)
        return profile
    except ValidationError:
        raise WorkspaceError(f"{doc.path}: invalid character profile fields.") from None


def validate_profile(profile: Profile) -> None:
    for items in (profile.fields, profile.outfits):
        keys = [validate_id(item.id) for item in items]
        if len(keys) != len(set(keys)):
            raise WorkspaceError("Character profile identifiers must be unique.")
    fields = {field.id for field in profile.fields}
    keys = [(change.field_id, change.after_chapter) for change in profile.changes]
    if len(keys) != len(set(keys)) or any(key not in fields for key, _ in keys):
        raise WorkspaceError("Choose an existing field and only one change per chapter for each field.")
    if any(not item.value.strip() or not item.label.strip() or not item.group.strip() for item in profile.fields):
        raise WorkspaceError("Remove blank fields or give them a group, label and value.")
    if any(not item.description.strip() or not item.name.strip() for item in profile.outfits):
        raise WorkspaceError("Give each outfit a name and description.")
    if any(not item.value.strip() for item in profile.changes):
        raise WorkspaceError("Give each timeline change a value.")


def review_digest(profile: Profile, body: str) -> str:
    return sha256(canonical_json({"profile": profile.model_dump(mode="json"), "body": body})).hexdigest()


def reference_is_approved(doc: Document, profile: Profile) -> bool:
    return doc.metadata.get("profile_review") == review_digest(profile, doc.body)


def blocked_values(profile: Profile, *, private_only: bool = False) -> list[str]:
    fields = {item.id for item in profile.fields if item.visibility == "private" or
              (not private_only and (item.visibility == "selected" or item.available_after is not None))}
    values = [item.value for item in profile.fields if item.id in fields]
    values.extend(item.value for item in profile.changes if not private_only or item.field_id in fields)
    values.extend(item.description for item in profile.outfits if not private_only or item.visibility == "private")
    return values


def ensure_free_text(text: str, values: list[str]) -> None:
    normalized = " ".join(text.casefold().split())
    if any(" ".join(value.casefold().split()) in normalized for value in values):
        raise WorkspaceError("Review the free-text passage. It contains a private, selection-only or time-bound value.")


def _original_path(workspace: Workspace, path: str, version: str):
    if not re.fullmatch(r"[a-f0-9]{64}", version):
        raise WorkspaceError("Invalid character original digest.")
    identifier = sha256(path.encode("utf-8")).hexdigest()
    return source_file(workspace, "profile-history", identifier, version + ".bin")


def original_profile_text(workspace: Workspace, doc: Document) -> str:
    version = doc.metadata.get("profile_original")
    if version is not None:
        if not isinstance(version, str):
            raise WorkspaceError("The profile original reference is invalid.")
        data = _original_path(workspace, doc.path, version).read_bytes()
        if sha256(data).hexdigest() != version:
            raise WorkspaceError("The original character body changed.")
        return data.decode("utf-8")
    if imported := provenance(workspace, doc.path):
        manifest, part = imported
        text = original_text(workspace, manifest, part["source"])
        if text is not None:
            return text[part["start"]:part["end"]]
    return doc.body


def profile_details(workspace: Workspace, path: str, chapter_id: str | None = None) -> dict:
    if not is_character(path):
        raise WorkspaceError("Select a character Story Bible entry.")
    doc = workspace.read(path)
    profile = read_profile(doc)
    history = read_history(doc)
    incoming, linked, _ = related_history(workspace, doc, chapter_id, editor=True) if chapter_id else ([], [], {})
    chapter_state, incoming_state = {}, {}
    if chapter_id:
        incoming_by_path = {}
        for row in incoming:
            incoming_by_path.setdefault(row["path"], []).append(row)
        for phase in ("opening", "ending"):
            ending = phase == "ending"
            own = resolve_state(workspace, chapter_id, history, ending=ending)
            chapter_state[phase] = [item.model_dump() for item in own.values()]
            incoming_state[phase] = []
            for rows in incoming_by_path.values():
                directional = CharacterHistory(changes=[
                    StateChange.model_validate({key: value for key, value in row.items() if key not in {"path", "character"}})
                    for row in rows
                ])
                effective = resolve_state(workspace, chapter_id, directional, ending=ending)
                incoming_state[phase].extend(
                    item.model_dump() | {"path": rows[0]["path"], "character": rows[0]["character"]}
                    for item in effective.values() if item.value
                )
    characters = []
    if chapter_id:
        for other_path in workspace.document_paths():
            if is_character(other_path) and other_path != path:
                try:
                    characters.append(describe_entry(other_path, workspace.read(other_path)))
                except WorkspaceError:
                    continue
    return {"history": history.model_dump(), "chapter_state": chapter_state, "incoming": incoming,
            "characters": characters, "incoming_state": incoming_state,
            "linked_notes": [describe_entry(item.path, item) | {"body": item.body,
                              "source_chapter": item.metadata.get("source_chapter")} for item in linked],
            "sha256": doc.sha256, "profile_version": 1 if profile else None,
            "profile": profile.model_dump(mode="json") if profile else None,
            "writing_reference": doc.body if profile else "",
            "reference_approved": profile is not None and reference_is_approved(doc, profile),
            "original": original_profile_text(workspace, doc), "groups": PROFILE_GROUPS}


def save_profile(workspace: Workspace, options: EditProfile) -> dict:
    if not is_character(options.path):
        raise WorkspaceError("Select a character Story Bible entry.")
    doc = workspace.read(options.path)
    target = workspace.resolve(options.path)
    data = target.read_bytes()
    if doc.sha256 != options.sha256 or sha256(data).hexdigest() != options.sha256:
        raise WorkspaceError("The character entry changed. Reopen it before saving.")
    if options.chapter_id is not None and options.chapter_id not in workspace.chapters:
        raise WorkspaceError("Choose an existing chapter.")
    old = read_profile(doc)
    profile = options.profile
    history = options.history if options.history is not None else read_history(doc)
    validate_history(workspace, doc.path, history, profile or old)
    fields = {"character_history": history.model_dump(exclude_none=True)} if options.history is not None else {}
    if profile is None:
        updated = edit_markdown(data, doc, doc.body, fields)
        if target.read_bytes() != data:
            raise WorkspaceError("The character entry changed during saving.")
        if updated != data:
            replace_file(target, updated)
        return profile_details(Workspace(workspace.root), options.path, options.chapter_id)
    validate_profile(profile)
    dates = [change.after_chapter for change in profile.changes] + [
        item.available_after for item in [*profile.fields, *profile.outfits] if item.available_after is not None]
    if any(date not in workspace.chapters or workspace.chapters[date].metadata["canon_status"] != "canonical"
           for date in dates):
        raise WorkspaceError("Profile changes and outfits must reference existing canonical chapters.")
    review = review_digest(profile, options.writing_reference)
    if options.approve_reference:
        ensure_free_text(options.writing_reference, blocked_values(profile))
    fields.update(profile_version=1, character_profile=profile.model_dump(mode="json"),
                  profile_review=review if options.approve_reference or doc.metadata.get("profile_review") == review else None)
    if old is None:
        body = doc.body.encode("utf-8")
        version = sha256(body).hexdigest()
        original = _original_path(workspace, doc.path, version)
        original.parent.mkdir(parents=True, exist_ok=True)
        if not original.exists():
            replace_file(original, body)
        if original.read_bytes() != body:
            raise WorkspaceError("The original character body could not be preserved.")
        fields["profile_original"] = version
    updated = edit_markdown(data, doc, options.writing_reference, fields)
    parse_markdown(updated.decode("utf-8"), options.path)
    if target.read_bytes() != data:
        raise WorkspaceError("The character entry changed during saving.")
    if updated != data:
        replace_file(target, updated)
    return profile_details(Workspace(workspace.root), options.path, options.chapter_id)


def mapping_suggestions(text: str) -> list[dict]:
    labels = {label.casefold(): (group, label) for group, values in PROFILE_GROUPS.items() for label in values}
    labels.update(FIELD_ALIASES)
    matches = list(re.finditer(r"^(?:[ \t]*#{1,6} +([^\r\n]+)|[ \t]*([^:\r\n]{1,60}):[ \t]+([^\r\n]+))",
                               text, flags=re.MULTILINE))
    result = []
    for index, match in enumerate(matches):
        key = (match[1] or match[2]).strip().casefold()
        if key not in labels:
            continue
        end = matches[index + 1].start() if match[1] and index + 1 < len(matches) else (
            len(text) if match[1] else match.end())
        value = text[match.end():end].strip() if match[1] else match[3]
        if not value:
            continue
        group, label = labels[key]
        result.append({"group": group, "label": label, "value": value, "start": match.start(),
                       "end": end, "excerpt": text[match.start():end],
                       "section": "personality" if group in PERSONALITY_GROUPS else "appearance"})
    return result


def _available(workspace: Workspace, boundary: int, chapter: str | None) -> bool:
    return chapter is None or (chapter in workspace.chapters and workspace.order.index(chapter) <= boundary
                               and workspace.chapters[chapter].metadata["canon_status"] == "canonical")


def profile_values_at(workspace: Workspace, profile: Profile, boundary: int) -> dict[str, str]:
    values = {field.id: field.value for field in profile.fields if _available(workspace, boundary, field.available_after)}
    recent = sorted((change for change in profile.changes if change.field_id in values
                     and _available(workspace, boundary, change.after_chapter)),
                    key=lambda change: workspace.order.index(change.after_chapter))
    values.update((change.field_id, change.value) for change in recent)
    return values


def render_profile(
    workspace: Workspace, doc: Document, profile: Profile, boundary: int, choice: ProfileChoice | None,
) -> tuple[str, dict]:
    if not reference_is_approved(doc, profile):
        raise WorkspaceError(f"{doc.path}: review the changed compact writing reference before using this character.")
    ensure_free_text(doc.body, blocked_values(profile))
    values = profile_values_at(workspace, profile, boundary)
    options = {field.id: field.label for field in profile.fields if field.visibility == "selected" and field.id in values}
    outfits = {item.id: item for item in profile.outfits if item.visibility == "selected"
               and _available(workspace, boundary, item.available_after)}
    fields = set(choice.fields) if choice else set()
    outfit = outfits.get(choice.outfit) if choice and choice.outfit else None
    if fields - options.keys() or (choice and choice.outfit and outfit is None):
        raise WorkspaceError(f"{doc.path}: a selected field or outfit is private, missing or unavailable.")
    sections: dict[str, list[str]] = {}
    for item in profile.fields:
        if item.id in values and (item.visibility == "eligible" or item.id in fields):
            group = "Appearance" if item.section == "appearance" else "Personality"
            sections.setdefault(group, []).append(f"{item.label}: {values[item.id]}")
    lines = ["\n".join([name, *items]) for name, items in sections.items()]
    if doc.body.strip():
        lines.append(doc.body)
    if outfit is not None:
        lines.append(f"Outfit — {outfit.name}: {outfit.description}")
    return "\n\n".join(lines), {"fields": options, "outfits": {key: item.name for key, item in outfits.items()}}
