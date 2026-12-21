"""Reconcile analysis findings with saved identities and write reviewed drafts."""

from collections import defaultdict
from hashlib import sha256

from pydantic import Field, ValidationError

from . import bible_import as archive
from .bible import FOLDERS, check_title, describe_entry, name_key, update_entry
from .bible_migration import _attempts, _fingerprint, _names, _plan, _saved
from .chapter_records import _profile_key
from .character_history import CharacterHistory, ReferenceNote, StateChange, read_history, state_key, validate_history
from .character_profiles import Change, Profile, ProfileField, read_profile, validate_profile
from .metadata import WorkspaceError, new_markdown, parse_markdown
from .migration_findings import DATED


class DetailChoice(archive.StrictModel):
    id: str
    label: str | None = Field(default=None, max_length=120)
    group: str | None = Field(default=None, max_length=120)
    value: str | None = Field(default=None, max_length=2400)
    chapter: str | None = None
    phase: str | None = None
    other: str | None = None
    confirm_conflict: bool = False


class EntryChoice(archive.StrictModel):
    id: str
    title: str = Field(min_length=1, max_length=240)
    target: str | None = None
    details: list[DetailChoice] = Field(max_length=200)


class Commit(archive.StrictModel):
    confirmation: str = Field(pattern=archive.DIGEST)
    entries: list[EntryChoice] = Field(max_length=500)
    allow_partial: bool = False


class ApplyUpdate(archive.StrictModel):
    availability: str
    approve_conflicts: bool = False
    reconcile_source: bool = False
    replacement_body: str | None = Field(default=None, max_length=archive.MAX_BYTES)


def _aliases(finding):
    return [item["value"] for item in finding["details"] if item["kind"] == "alias"]


def _candidates(finding, saved):
    names = _names(finding | {"aliases": _aliases(finding)})
    return {identifier for identifier, row in saved.items()
            if row["category"] == finding["category"] and (identifier == finding["match"] or bool(names & _names(row)))}


def _clusters(findings, saved):
    groups = []
    for finding in findings:
        names = _names(finding | {"aliases": _aliases(finding)})
        titles = {name_key(finding["title"])}
        matches = _candidates(finding, saved)
        related = [group for group in groups if group["category"] == finding["category"]
                   and not (matches and group["matches"] and not matches & group["matches"])
                   and (group["names"] & titles or group["titles"] & names or
                        len(matches) == 1 and matches == group["matches"])]
        for group in related:
            groups.remove(group)
            names |= group["names"]
            titles |= group["titles"]
            matches |= group["matches"]
        groups.append({"category": finding["category"], "names": names, "titles": titles, "matches": matches,
                       "findings": [row for group in related for row in group["findings"]] + [finding]})
    return groups


def _slot(item):
    key = _profile_key(item["label"]) if item["kind"] in {"appearance", "personality"} else name_key(item["label"])
    return item["kind"], key


def _value_key(value):
    return name_key(value).rstrip(".")


def _classify(item, targets):
    existing = []
    for row in targets:
        doc = row["doc"]
        if item["kind"] == "alias":
            if name_key(item["value"]) in _names(row):
                return "established", [item["value"]]
        elif doc is not None and item["kind"] in {"appearance", "personality"}:
            profile = read_profile(doc)
            for field in profile.fields if profile else ():
                if _slot(item) == _slot({"kind": field.section, "label": field.label}):
                    existing.append(field.value)
                    existing.extend(change.value for change in profile.changes if change.field_id == field.id)
            if profile is None and name_key(item["value"]) in name_key(doc.body):
                return "established", [item["value"]]
        elif doc is not None and item["kind"] in DATED:
            history = read_history(doc)
            records = history.notes if item["kind"] == "note" else history.changes
            if any(record.value and name_key(record.value) == name_key(item["value"]) for record in records):
                return "established", [item["value"]]
        elif doc is not None and item["kind"] == "content" and name_key(item["value"]) in name_key(doc.body):
            return "established", [item["value"]]
    if existing:
        values = {_value_key(value) for value in existing}
        state = ("conflict" if _value_key(item["value"]) not in values else
                 "established" if len(values) == 1 else "uncertain")
        return state, list(dict.fromkeys(existing))
    return ("uncertain" if item["assessment"] in {"established", "conflict"} and not targets
            else item["assessment"]), []


def _detail_rows(cluster, targets):
    unique = {}
    for finding in cluster["findings"]:
        for detail in finding["details"]:
            slot = _slot(detail)
            key = (slot, name_key(detail["value"]), name_key(detail["related"]), name_key(detail["chapter_hint"]))
            if key in unique:
                existing = unique[key]
                if detail["evidence"] not in existing["citations"]:
                    existing["citations"].append(detail["evidence"])
                rank = {"new": 0, "established": 1, "uncertain": 2, "conflict": 3}
                if rank[detail["assessment"]] > rank[existing["assessment"]]:
                    existing["assessment"] = detail["assessment"]
            else:
                unique[key] = detail | {"id": _fingerprint(key)[:24], "citations": [detail["evidence"]]}
    counts = defaultdict(int)
    for (slot, _, _, _), item in unique.items():
        if item["kind"] in {"appearance", "personality"}:
            counts[slot] += 1
    rows = []
    for (slot, _, _, _), item in unique.items():
        state, established = _classify(item, targets)
        if counts[slot] > 1 and state != "established":
            state = "conflict"
        rows.append(item | {"state": state, "established": established})
    return rows


def review(workspace, session):
    plan = _plan(workspace, session)
    saved, hashes = _saved(workspace)
    attempts = [attempt for index in range(len(plan["batches"])) for attempt in _attempts(workspace, plan, index)]
    groups = _clusters([item for attempt in attempts for item in attempt["findings"]], saved)
    entries = []
    for group in groups:
        matching = sorted(group["matches"])
        first = group["findings"][0]
        title = first["title"]
        evidence = list({(item["evidence"]["source"], item["evidence"]["start"], item["evidence"]["end"]):
                         item["evidence"] for item in group["findings"]}.values())
        identifier = _fingerprint([group["category"], sorted(group["names"])])[:24]
        entries.append({"id": identifier, "title": title, "category": group["category"], "evidence": evidence,
                        "targets": [dict(id=key, **{name: saved[key][name] for name in ("path", "title", "status")},
                                         readable=saved[key]["doc"] is not None) for key in matching],
                        "details": _detail_rows(group, [saved[key] for key in matching])})
    return {"entries": entries, "characters": [{"id": key, "title": row["title"]} for key, row in saved.items()
                                               if row["category"] == "character" and row["doc"] is not None],
            "confirmation": _fingerprint([session, workspace.project.sha256, hashes, attempts]),
            "affected": hashes, "sources": plan["sources"]}


def _canonical_chapter(workspace, chapter):
    if not chapter or chapter not in workspace.chapters or workspace.chapters[chapter].metadata["canon_status"] != "canonical":
        raise WorkspaceError("Choose a canonical chapter for each accepted dated detail.")
    return chapter


def _details(workspace, choices, entry, target, characters):
    by_id = {detail["id"]: detail for detail in entry["details"]}
    if len({choice.id for choice in choices}) != len(choices):
        raise WorkspaceError("Select each proposed detail at most once.")
    result = []
    for choice in choices:
        item = by_id.get(choice.id)
        if item is None:
            raise WorkspaceError("A selected detail is no longer available.")
        edited = item | {key: value.strip() for key in ("label", "group", "value")
                         if (value := getattr(choice, key)) is not None}
        if not all(edited[key] for key in ("label", "group", "value")):
            raise WorkspaceError("Give accepted details a name, group and value.")
        if choice.value is not None and _value_key(choice.value) != _value_key(item["value"]):
            edited["assessment"] = "uncertain"
        state, established = _classify(edited, [target] if target else [])
        if "conflict" in {state, item["state"]} and not choice.confirm_conflict:
            raise WorkspaceError("Explicitly approve or omit each conflicting detail.")
        edited.update(state="conflict" if item["state"] == "conflict" else state,
                      established=established or item["established"])
        if edited["kind"] == "alias":
            edited["value"] = check_title(edited["value"])
            if len(edited["value"]) > 240:
                raise WorkspaceError("Use aliases of up to 240 characters.")
        if edited["kind"] in DATED:
            edited["chapter"] = _canonical_chapter(workspace, choice.chapter)
        elif choice.chapter is not None and edited["kind"] in {"appearance", "personality"}:
            edited["chapter"] = _canonical_chapter(workspace, choice.chapter)
        if edited["kind"] in DATED - {"note"}:
            if choice.phase not in {"opening", "ending"}:
                raise WorkspaceError("Choose when the accepted chapter state takes effect.")
            edited["phase"] = choice.phase
        if edited["kind"] == "relationship":
            if choice.other not in characters:
                raise WorkspaceError("Select the other character for each accepted relationship.")
            edited["other_path"] = characters[choice.other]
        result.append(edited | {"confirm_conflict": choice.confirm_conflict})
    return result


def _materialize(workspace, snapshot, path, category, details, *, doc=None, pending_chars=frozenset(),
                 availability=None, replacement_body=None):
    prefix = "migration-" + snapshot[:12] + "-"
    profile = (read_profile(doc) if doc else None) or Profile()
    history = read_history(doc) if doc and category == "character" else CharacterHistory()
    body = doc.body if doc else ""
    entry = describe_entry(path, doc) if doc else None
    aliases = entry["aliases"] if entry else []
    body_parts = []
    needs_profile = bool(doc and "profile_version" in doc.metadata)
    for item in details:
        kind, label, value = item["kind"], item["label"], item["value"]
        identifier = prefix + item["id"]
        provenance = {"snapshot": snapshot, "citations": item["citations"]}
        if kind == "alias":
            if name_key(value) not in {name_key(alias) for alias in aliases} and (
                    entry is None or name_key(value) != name_key(entry["title"])):
                aliases.append(value)
        elif kind in {"appearance", "personality"}:
            needs_profile = True
            fields = [field for field in profile.fields if _slot(item) == _slot({"kind": field.section, "label": field.label})]
            if len(fields) > 1:
                raise WorkspaceError(f"Resolve the multiple saved values for {label} in the character editor first.")
            date = item.get("chapter") or availability
            if fields:
                field = fields[0]
                if not date and _value_key(field.value) == _value_key(value):
                    continue
                if doc is None:
                    raise WorkspaceError(f"Choose one proposed value for the attribute {label}.")
                if not item["confirm_conflict"]:
                    raise WorkspaceError(f"Explicitly approve the change to {label}.")
                if date is None:
                    field.value = value
                    field.provenance = provenance
                else:
                    if (field.available_after and workspace.order.index(date) < workspace.order.index(field.available_after)):
                        raise WorkspaceError(f"Choose a change date on or after the existing availability of {label}.")
                    profile.changes = [change for change in profile.changes
                                       if (change.field_id, change.after_chapter) != (field.id, date)]
                    profile.changes.append(Change(field_id=field.id, after_chapter=date, value=value, provenance=provenance))
            else:
                profile.fields.append(ProfileField(id=identifier, section=kind, group=item["group"], label=label,
                                                   value=value, available_after=date, provenance=provenance))
        elif kind == "note":
            if not any(note.chapter_id == item["chapter"] and _value_key(note.value) == _value_key(value)
                       for note in history.notes):
                history.notes.append(ReferenceNote(id=identifier, category="other", chapter_id=item["chapter"],
                                                   value=value, import_evidence=provenance))
        elif kind in DATED:
            record = StateChange(id=identifier, chapter_id=item["chapter"], phase=item["phase"],
                                 kind={"clothing": "outfit", "equipment": "condition",
                                       "relationship": "relationship"}[kind],
                                 label=label, value=value, other_path=item.get("other_path"), import_evidence=provenance)
            same_slot = [change for change in history.changes if (change.chapter_id, change.phase, state_key(change)) ==
                         (record.chapter_id, record.phase, state_key(record))]
            if same_slot:
                if same_slot[0].value == value:
                    continue
                if not doc or not item["confirm_conflict"]:
                    raise WorkspaceError(f"Choose one value for {label} in this chapter and phase.")
                history.changes = [change for change in history.changes if change not in same_slot]
            history.changes.append(record)
        elif item["state"] != "established":
            body_parts.append(value)
    if len(aliases) > 50:
        raise WorkspaceError("Keep up to 50 aliases per entry.")
    fields = {"aliases": aliases}
    if category == "character":
        validate_history(workspace, path, history, profile, pending_characters=pending_chars)
        fields["character_history"] = history.model_dump(exclude_none=True)
        if needs_profile or doc is None:
            validate_profile(profile)
            try:
                Profile.model_validate(profile.model_dump())
            except ValidationError:
                raise WorkspaceError("The reviewed character exceeds the structured profile limits.") from None
            fields.update(profile_version=1, character_profile=profile.model_dump(mode="json"))
    if replacement_body is not None:
        body = replacement_body
    elif body_parts:
        body = "\n\n".join([*([body.rstrip()] if body.strip() else []), *body_parts]) + "\n"
    return fields, body


def commit(workspace, session, options):
    plan = _plan(workspace, session)
    snapshot = plan["id"]
    if prior := archive.read_manifest(workspace, snapshot):
        return prior
    if archive.read_manifest(workspace, snapshot, pending=True):
        raise WorkspaceError("Resume the staged import from the source archive.")
    current = review(workspace, session)
    if current["confirmation"] != options.confirmation:
        raise WorkspaceError("The saved Story Bible or analysis results changed. Reopen the draft review.")
    if not options.allow_partial and any(
            not any(run["status"] == "completed" for run in _attempts(workspace, plan, batch))
            for batch in range(len(plan["batches"]))):
        raise WorkspaceError("Confirm archiving with incomplete analysis batches.")
    saved, _ = _saved(workspace)
    entries = {row["id"]: row for row in current["entries"]}
    if len({choice.id for choice in options.entries}) != len(options.entries):
        raise WorkspaceError("Choose each import entry at most once.")
    parts, staged, targets = [], {}, set()
    reserved = [(row["category"], _names(row), key) for key, row in saved.items()]
    chosen = []
    characters = {row["id"]: saved[row["id"]]["path"] for row in current["characters"]}
    for index, choice in enumerate(options.entries):
        entry = entries.get(choice.id)
        if not entry or not choice.details:
            raise WorkspaceError("Select a reviewed entry and at least one accepted detail.")
        category, title = entry["category"], check_title(choice.title)
        if entry["targets"] and choice.target not in {row["id"] for row in entry["targets"] if row["readable"]}:
            raise WorkspaceError("Choose the existing destination for a matching entry.")
        if choice.target and (not entry["targets"] or choice.target in targets):
            raise WorkspaceError("Choose each existing destination at most once.")
        target = saved.get(choice.target) if choice.target else None
        if target:
            targets.add(choice.target)
            path = target["path"]
        else:
            folder = "directives" if category == "directive" else f"bible/{FOLDERS[category]}"
            path = f"{folder}/import-{snapshot}-{index}.md"
        if category == "character":
            characters[choice.id] = path
        chosen.append((choice, entry, category, title, target, path))

    pending_chars = frozenset(path for _, _, category, _, target, path in chosen if category == "character" and not target)
    for index, (choice, entry, category, title, target, path) in enumerate(chosen):
        details = _details(workspace, choice.details, entry, target, characters)
        aliases = [item["value"] for item in details if item["kind"] == "alias"]
        names = ({name_key(alias) for alias in aliases} - _names(target) if target else
                 _names({"title": title, "aliases": aliases}))
        if any(category == peer_category and names & peer_names and choice.target != peer_id
               for peer_category, peer_names, peer_id in reserved):
            raise WorkspaceError(f"{title} shares a title or alias with another entry. Resolve it in the draft review.")
        reserved.append((category, names, choice.target or choice.id))
        first = entry["evidence"][0]
        part = {"source": first["source"], "start": first["start"], "end": first["end"], "title": title,
                "category": category, "action": "update" if target else "create",
                "aliases": [item["value"] for item in details if item["kind"] == "alias"], "evidence": entry["evidence"]}
        if target:
            part.update(existing_path=path, existing_sha256=target["doc"].sha256, update={"details": details})
        else:
            metadata, body = _materialize(workspace, snapshot, path, category, details, pending_chars=pending_chars)
            data = new_markdown(metadata | {"title": title, "status": "draft", "import_migration": True}, body)
            parse_markdown(data.decode("utf-8"), path)
            staged[index] = data
            part.update(path=path, sha256=archive.digest(data), import_details=details)
        parts.append(part)
    originals = [archive.original_bytes(workspace, plan, index) for index in range(len(plan["sources"]))]
    return archive.publish_import(workspace, plan["label"], current | {"snapshot": snapshot}, originals, parts, staged,
                                  analysis={"session": session})


def apply_update(workspace, snapshot, index, options):
    manifest = archive.read_manifest(workspace, snapshot)
    if not manifest or not 0 <= index < len(manifest["parts"]) or "update" not in manifest["parts"][index]:
        raise WorkspaceError("Choose a saved import update.")
    part = manifest["parts"][index]
    doc = workspace.read(part["existing_path"])
    receipt = f"{snapshot}.{index}"
    applied = doc.metadata.get("applied_import_updates", [])
    if receipt in applied:
        return {"path": doc.path, "applied": True}
    if doc.sha256 != part["existing_sha256"]:
        raise WorkspaceError("The destination changed after this proposal was reviewed. Reconcile the archived evidence in the Story Bible editor.")
    state = archive.authority(workspace)
    if state.get("owner") != "novela" and (state.get("baseline") or manifest["label"] != "other") and not options.reconcile_source:
        raise WorkspaceError("Confirm that the update has been reconciled with source authority.")
    date = None if options.availability == "*" else _canonical_chapter(workspace, options.availability)
    details = part["update"]["details"]
    if any(item["confirm_conflict"] for item in details) and not options.approve_conflicts:
        raise WorkspaceError("Explicitly approve the conflicting changes before applying this update.")
    replacement_required = any(item["kind"] == "content" and item["state"] == "conflict" for item in details)
    if replacement_required and not (options.replacement_body or "").strip():
        raise WorkspaceError("Edit the full saved reference before replacing conflicting text.")
    if not replacement_required and options.replacement_body is not None:
        raise WorkspaceError("This proposal does not replace the full saved reference.")
    if date is not None and date != doc.metadata.get("available_after") and any(
            item["kind"] in {"alias", "content"} for item in details):
        raise WorkspaceError("Title aliases and reference text share the entry's availability. Choose that availability or keep the archived update.")
    saved, _ = _saved(workspace)
    names = {name_key(item["value"]) for item in details if item["kind"] == "alias"} - _names(describe_entry(doc.path, doc))
    if any(row["path"] != doc.path and row["category"] == part["category"] and _names(row) & names
           for row in saved.values()):
        raise WorkspaceError("A proposed alias now belongs to another saved entry.")
    fields, body = _materialize(workspace, snapshot, doc.path, part["category"], details, doc=doc,
                                availability=date, replacement_body=options.replacement_body)
    if "profile_version" in fields and "profile_version" not in doc.metadata:
        from .character_profiles import _original_path
        raw = doc.body.encode("utf-8")
        original = sha256(raw).hexdigest()
        path = _original_path(workspace, doc.path, original)
        if not path.exists():
            archive._save(path, raw)
        if path.read_bytes() != raw:
            raise WorkspaceError("The original character reference could not be preserved.")
        fields["profile_original"] = original
    fields.update(body=body, applied_import_updates=[*applied, receipt])
    if update_entry(workspace, doc.path, doc.sha256, fields, allow_directive=True) is None:
        raise WorkspaceError("The existing entry changed before applying the update.")
    return {"path": doc.path, "applied": True}
