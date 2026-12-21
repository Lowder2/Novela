"""Lossless offline Story Bible snapshots, reconciliation and author review."""

import base64
import binascii
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .bible import Category, FOLDERS, check_availability, check_title, describe_entry, name_key, update_entry
from .metadata import Document, WorkspaceError, new_markdown, parse_markdown
from .workspace import Workspace, replace_file

SourceLabel = Literal["paige", "working", "other"]
Encoding = Literal["utf-8", "windows-1252"]
ImportCategory = Category | Literal["directive"]
MAX_BYTES = 4 * 1024 * 1024
CATEGORIES = {**{key: key for key in FOLDERS}, **{folder: key for key, folder in FOLDERS.items()},
              "writing rules": "directive", "writing directive": "directive", "writing directives": "directive",
              "writing rule": "directive", "directives": "directive", "world lore": "lore"}
SUBSECTIONS = {"appearance", "physical appearance", "personality", "voice", "outfits", "relationships",
               "background", "history", "notes", "measurements", "anatomy", "adult details", "traits"}
IMPORTED = re.compile(r"/import-([a-f0-9]{64})-([0-9]+)\.md$")
DIGEST = r"^[a-f0-9]{64}$"


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Source(StrictModel):
    name: str = Field(min_length=1, max_length=240)
    encoded: str | None = Field(default=None, max_length=MAX_BYTES * 2)
    pasted: str | None = Field(default=None, max_length=MAX_BYTES)
    encoding: Encoding | None = None
    separator: str | None = Field(default=None, min_length=1, max_length=120)
    keep_whole: bool = False
    preserve_raw: bool = False


class Part(StrictModel):
    source: int = Field(ge=0)
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    title: str = Field(max_length=240)
    category: ImportCategory | None = None
    aliases: list[str] = Field(default_factory=list, max_length=50)
    action: Literal["unassigned", "skip", "create", "separate", "link", "merge", "update"] = "unassigned"
    existing_path: str | None = None
    merged_body: str | None = Field(default=None, max_length=MAX_BYTES)


class ImportRequest(StrictModel):
    label: SourceLabel
    sources: list[Source] = Field(min_length=1, max_length=12)
    parts: list[Part] | None = Field(default=None, max_length=500)
    require_availability: bool = False


class CommitRequest(ImportRequest):
    confirmation: str = Field(pattern=DIGEST)


class AuthorityRequest(StrictModel):
    baseline: str | None = Field(default=None, pattern=DIGEST)
    project_sha256: str = Field(pattern=DIGEST)
    confirmed: bool


class ReviewChoice(StrictModel):
    path: str
    sha256: str = Field(pattern=DIGEST)
    available_after: str | None = None
    resolution: bool = False
    availability_confirmed: bool = False


class ReviewRequest(StrictModel):
    project_sha256: str = Field(pattern=DIGEST)
    entries: list[ReviewChoice] = Field(min_length=1, max_length=200)


def digest(data: bytes) -> str:
    return sha256(data).hexdigest()


def canonical_json(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def source_file(workspace: Workspace, *parts: str) -> Path:
    path = workspace.root.joinpath(".novela-sources", *parts)
    # All components are generated or validated by the caller.
    if path.resolve() != path or not path.is_relative_to(workspace.root / ".novela-sources"):
        raise WorkspaceError("The source archive was redirected.")
    return path


def read_manifest(workspace: Workspace, snapshot: str, *, pending: bool = False) -> dict | None:
    if not re.fullmatch(DIGEST, snapshot):
        raise WorkspaceError("Invalid source snapshot.")
    path = source_file(workspace, snapshot, "pending.json" if pending else "manifest.json")
    if not path.exists():
        return None
    try:
        return json.loads(path.read_bytes())
    except (UnicodeError, ValueError) as error:
        raise WorkspaceError("The source manifest is damaged.") from error


def _decode(source: Source) -> tuple[dict, bytes, str | None]:
    check_title(source.name)
    if (source.encoded is None) == (source.pasted is None):
        raise WorkspaceError("Provide one uploaded file or one pasted representation per source.")
    try:
        raw = source.pasted.encode("utf-8") if source.pasted is not None else base64.b64decode(source.encoded, validate=True)
    except (binascii.Error, UnicodeError) as error:
        raise WorkspaceError("Invalid source bytes.") from error
    if not raw or len(raw) > MAX_BYTES:
        raise WorkspaceError("Each source must contain 1 byte to 4 MiB.")
    encoding = "utf-8" if source.pasted is not None else source.encoding or "utf-8"
    unfamiliar = source.pasted is None and Path(source.name).suffix.lower() not in {".txt", ".md", ".markdown"}
    info = {"name": source.name, "encoding": encoding, "bytes": len(raw), "sha256": digest(raw),
            "pasted": source.pasted is not None, "raw": source.preserve_raw}
    if source.preserve_raw:
        return info | {"encoding": None, "notice": "Archived as original bytes without text conversion."}, raw, None
    if unfamiliar:
        return info | {"issue": "Unknown export format. Preserve raw bytes or supply a text or Markdown export."}, raw, None
    codec = "utf-8-sig" if encoding == "utf-8" else "cp1252"
    try:
        text = raw.decode(codec)
    except UnicodeError:
        info["issue"] = "Decoding failed. Inspect the Windows-1252 sample or preserve the original bytes."
        try:
            info["windows_sample"] = raw[:512].decode("cp1252")
        except UnicodeError:
            pass
        return info, raw, None
    if "\x00" in text:
        return info | {"issue": "The file contains binary data. Preserve it as raw bytes."}, raw, None
    if raw.startswith(b"\xef\xbb\xbf") and encoding == "utf-8":
        info["encoding"] = "utf-8-bom"
    return info | {"sample": text[:512]}, raw, text


def explicit_parts(text: str, index: int) -> list[Part]:
    """Recognize exported entry metadata without interpreting the prose."""
    boundaries = []
    offset = 0
    previous = None
    fence = None
    for line in text.splitlines(keepends=True):
        start, offset = offset, offset + len(line)
        clean = line.strip()
        if match := re.match(r"^(`{3,}|~{3,})", clean):
            marker = match[1][0]
            fence = None if fence == marker else fence or marker
            previous = None
            continue
        if fence or not clean:
            continue
        marker = re.fullmatch(r"(?:[-*+]\s+)?[*_]{0,2}Type[*_]{0,2}\s*:\s*[*_]{0,2}\s*(.+?)\s*[*_]{0,2}",
                              clean, re.I)
        if marker is None:
            previous = (start, clean)
            continue
        category = CATEGORIES.get(name_key(marker[1].strip()))
        if category is None:
            previous = None
            continue
        title = ""
        if previous:
            candidate = re.fullmatch(r"(?:(?:#{1,6}|[-*+])\s+)?(?:[*_]{0,2}(?:Title|Name)\s*:[*_]{0,2}\s*)?(.+)",
                                     previous[1], re.I)
            if candidate and (previous[1].startswith("#") or re.match(r"^[*_]*(Title|Name)\s*:", previous[1], re.I)
                              or (len(candidate[1]) <= 100 and candidate[1] == candidate[1].title()
                                  and not re.search(r"[.!?:]$", candidate[1]))):
                proposal = candidate[1].strip(" *_#")
                if name_key(proposal) not in CATEGORIES:
                    start, title = previous[0], proposal
        boundaries.append((start, title[:240], category))
        previous = None
    if not boundaries:
        return []
    if boundaries[0][0]:
        boundaries.insert(0, (0, "Introduction", None))
    return [Part(source=index, start=start, end=boundaries[position + 1][0]
                 if position + 1 < len(boundaries) else len(text), title=title, category=category)
            for position, (start, title, category) in enumerate(boundaries)]


def _split(source: Source, text: str, index: int) -> list[Part]:
    if not source.keep_whole and source.separator is None and (explicit := explicit_parts(text, index)):
        return explicit
    boundaries: list[tuple[int, str, str | None]] = [(0, source.name, None)]
    category = None
    group_level = 0
    entry_level = 0
    offset = 0
    fence = None
    lines = text.splitlines(keepends=True)
    if not source.keep_whole:
        for number, line in enumerate(lines):
            clean = line.strip()
            current, offset = offset, offset + len(line)
            if source.separator is not None:
                if clean == source.separator:
                    boundaries.append((current, "", category))
                continue
            if clean.startswith(("~~~", "\x60\x60\x60")):
                marker = clean[:3]
                fence = None if fence == marker else fence or marker
                continue
            if fence or not clean:
                continue
            heading = re.fullmatch(r"(#{1,6})[ \t]+(.+?)(?:[ \t]+#+)?[ \t]*", clean)
            standalone = (number + 2 < len(lines) and not lines[number + 1].strip()
                          and (number == 0 or not lines[number - 1].strip())
                          and len(clean) <= 100 and not clean.startswith(("-", "*", ">", "["))
                          and not re.search(r"[.!?:]$", clean)
                          and any(letter.isupper() for letter in clean[:1])
                          and clean == clean.title())
            if not heading and not (standalone and (group_level == 0 or category is not None)):
                continue
            level, title = (len(heading[1]), heading[2].strip()) if heading else (group_level + 1, clean)
            key = name_key(title)
            if key in CATEGORIES and (not entry_level or level <= entry_level):
                category, group_level, entry_level = CATEGORIES[key], level, 0
                boundaries.append((current, title, None))
            elif key not in SUBSECTIONS and (not entry_level or level <= entry_level):
                if group_level and level <= group_level:
                    category, group_level = None, level
                entry_level = level
                boundaries.append((current, title, category))
    deduped = list({point[0]: point for point in boundaries}.values())
    parts = []
    for number, (start, title, kind) in enumerate(deduped):
        end = deduped[number + 1][0] if number + 1 < len(deduped) else len(text)
        if end <= start:
            continue
        if not title:
            title = next((line.strip().lstrip("# ") for line in text[start:end].splitlines()
                          if line.strip() and line.strip() != source.separator), source.name)
        has_content = (name_key(title) not in {"contents", "table of contents", "index"} and
                       any(line.strip() and not re.match(r"\s*(?:[-*+]|\[|\d+[.)]\s)", line)
                           for line in text[start:end].splitlines()[1:]))
        parts.append(Part(source=index, start=start, end=end, title=title[:240],
                          category=kind if has_content else None))
    return parts


def authority(workspace: Workspace) -> dict:
    value = workspace.project.metadata.get("bible_authority", {})
    if not isinstance(value, dict):
        raise WorkspaceError("Story Bible authority needs repair.")
    return value


def provenance(workspace: Workspace, path: str) -> tuple[dict, dict] | None:
    link = IMPORTED.search(path)
    if not link:
        return None
    manifest = read_manifest(workspace, link[1])
    if manifest is None:
        raise WorkspaceError(f"{path}: Story Bible import is incomplete. Open Story Bible Import to resume.")
    index = int(link[2])
    if index >= len(manifest["parts"]) or manifest["parts"][index].get("path") != path:
        raise WorkspaceError("The imported entry does not match its source manifest.")
    return manifest, manifest["parts"][index]


def assert_reviewed(workspace: Workspace, document: Document) -> None:
    source = provenance(workspace, document.path)
    if source is None:
        return
    manifest, _ = source
    review = document.metadata.get("import_review")
    if not isinstance(review, dict) or review.get("content") != reference_digest(document):
        raise WorkspaceError(f"{document.path}: review the current imported reference before using it.")
    current = authority(workspace)
    baseline = current.get("baseline")
    if (review.get("baseline") != baseline or
            (current.get("owner") != "novela" and
             ((baseline is not None and manifest["id"] != baseline and not review.get("resolved")) or
              (baseline is None and manifest["label"] != "other")))):
        raise WorkspaceError(f"{document.path}: resolve the source against the selected Paige baseline before reuse.")


def reference_digest(document: Document) -> str:
    if document.metadata.get("import_migration"):
        return digest(canonical_json({"body": document.body, **{key: document.metadata.get(key) for key in
                                     ("aliases", "character_profile", "character_history")}}))
    if "profile_version" in document.metadata:
        return digest(canonical_json({"body": document.body, "profile": document.metadata.get("character_profile")}))
    return digest(document.body.encode("utf-8"))


def decode_sources(options: ImportRequest) -> tuple[str, list, list, list]:
    decoded = [_decode(source) for source in options.sources]
    infos, originals, texts = map(list, zip(*decoded))
    if sum(info["bytes"] for info in infos) > 12 * 1024 * 1024:
        raise WorkspaceError("A batch may contain up to 12 MiB of source bytes.")
    snapshot = digest(canonical_json([info["sha256"] for info in infos]))
    return snapshot, infos, originals, texts


def preview_import(workspace: Workspace, options: ImportRequest) -> tuple[dict, list[bytes]]:
    snapshot, infos, originals, texts = decode_sources(options)
    prior = read_manifest(workspace, snapshot)
    if prior is not None:
        return {"already_imported": True, "snapshot": snapshot, "manifest": prior}, originals
    parts = options.parts if options.parts is not None else [
        part for index, (source, text) in enumerate(zip(options.sources, texts)) if text is not None
        for part in _split(source, text, index)
    ]
    if len(parts) > 500:
        raise WorkspaceError("Use Keep whole or import a smaller batch.")
    cursors = [0] * len(texts)
    rows = []
    hashes: dict[str, str] = {}
    saved = []
    for path in workspace.document_paths():
        if not path.startswith(("bible/", "directives/")):
            continue
        imported = IMPORTED.search(path)
        if imported and imported[1] == snapshot:
            continue
        hashes[path] = digest(workspace.resolve(path).read_bytes())
        try:
            doc = workspace.read(path)
        except WorkspaceError:
            doc = None
        saved.append(describe_entry(path, doc) | {"body": doc.body if doc else None})
    for part in parts:
        if (part.source >= len(texts) or texts[part.source] is None
                or part.start != cursors[part.source] or not part.start < part.end <= len(texts[part.source])):
            raise WorkspaceError("Split decisions must cover each decoded source in order without gaps or overlap.")
        text = texts[part.source][part.start:part.end]
        cursors[part.source] = part.end
        names = {name_key(value) for value in [part.title, *part.aliases]} - {""}
        matches = [entry for entry in saved if names & {name_key(value) for value in [entry["title"], *entry["aliases"]]}]
        rows.append(part.model_dump() | {"text": text, "matches": matches, "_names": names})
    if any(text is not None and cursors[index] != len(text) for index, text in enumerate(texts)):
        raise WorkspaceError("Split decisions must account for the entire decoded source.")
    issues = []
    for index, (part, row) in enumerate(zip(parts, rows)):
        names = row.pop("_names")
        row["batch_matches"] = [other for other, peer in enumerate(parts) if other != index and
                                names & {name_key(value) for value in [peer.title, *peer.aliases]}]
        if part.action in {"unassigned", "skip"}:
            continue
        if not part.title.strip() or not part.category:
            issues.append(f"Section {index + 1}: choose a title and category.")
        if part.action == "create" and (row["matches"] or row["batch_matches"]):
            issues.append(f"Section {index + 1}: choose how to handle the possible duplicate.")
        if part.action in {"link", "merge", "update"} and not any(match["path"] == part.existing_path and match["body"] is not None
                                                          for match in row["matches"]):
            issues.append(f"Section {index + 1}: choose a readable saved match.")
        if part.action in {"merge", "update"} and not (part.merged_body or "").strip():
            issues.append(f"Section {index + 1}: supply the reviewed replacement text.")
        if part.action == "update" and part.existing_path:
            actual = "directive" if part.existing_path.startswith("directives/") else next(
                (key for key, folder in FOLDERS.items() if part.existing_path.startswith(f"bible/{folder}/")), None)
            if not actual or part.category != actual:
                issues.append(f"Section {index + 1}: use the saved entry's category for an update.")
    binding = {"snapshot": snapshot, "workspace": str(workspace.root), "project": workspace.project.sha256,
               "source": options.model_dump(exclude={"parts", "confirmation"}), "parts": [part.model_dump() for part in parts],
               "affected": hashes}
    return {"snapshot": snapshot, "label": options.label, "sources": infos, "parts": rows,
            "issues": issues, "confirmation": digest(canonical_json(binding)),
            "project_sha256": workspace.project.sha256, "affected": hashes}, originals


def _save(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    replace_file(path, data)


def commit_import(workspace: Workspace, options: CommitRequest) -> dict:
    preview, originals = preview_import(workspace, options)
    if preview.get("already_imported"):
        return preview["manifest"]
    if options.confirmation != preview["confirmation"]:
        raise WorkspaceError("The import preview changed. Review the current sources and decisions again.")
    if preview["issues"] or any("issue" in source for source in preview["sources"]):
        raise WorkspaceError("Resolve the source and split issues before archiving.")
    snapshot = preview["snapshot"]
    pending = source_file(workspace, snapshot, "pending.json")
    if existing := read_manifest(workspace, snapshot, pending=True):
        if existing["confirmation"] != options.confirmation:
            raise WorkspaceError("Resume the existing staged import from its saved decisions.")
        return resume_import(workspace, snapshot)
    parts, staged = [], {}
    for index, row in enumerate(preview["parts"]):
        part = Part.model_validate({key: row[key] for key in Part.model_fields})
        record = part.model_dump(exclude={"merged_body"})
        if part.action in {"create", "separate", "merge"}:
            folder = "directives" if part.category == "directive" else f"bible/{FOLDERS[part.category]}"
            path = f"{folder}/import-{snapshot}-{index}.md"
            fields = {"title": check_title(part.title), "status": "draft"}
            if part.aliases:
                fields["aliases"] = part.aliases
            body = part.merged_body if part.action == "merge" else row["text"]
            data = new_markdown(fields, body)
            parse_markdown(data.decode("utf-8"), path)
            staged[index] = data
            record |= {"path": path, "sha256": digest(data)}
        if part.existing_path and part.action in {"link", "merge", "update"}:
            record["existing_sha256"] = preview["affected"][part.existing_path]
            if part.action != "update":
                content = workspace.resolve(part.existing_path).read_bytes()
                _save(source_file(workspace, snapshot, f"comparison-{index}.bin"), content)
        if part.action == "update":
            record["update"] = {"replacement_body": part.merged_body, "details": [{
                "id": f"manual-{index}", "kind": "content", "label": "Reviewed replacement", "value": part.merged_body,
                "state": "conflict", "confirm_conflict": True, "established": [],
                "citations": [{"source": part.source, "start": part.start, "end": part.end, "quote": row["text"]}],
            }]}
        parts.append(record)
    return publish_import(workspace, options.label, preview, originals, parts, staged,
                          require_availability=options.require_availability)


def publish_import(workspace, label, preview, originals, parts, staged, *, analysis=None, require_availability=False):
    snapshot = preview["snapshot"]
    infos = [{key: value for key, value in info.items() if key not in {"sample", "notice"}}
             for info in preview["sources"]]
    manifest = {"version": 1, "id": snapshot, "label": label, "sources": infos, "parts": parts,
                "archived_at": datetime.now(timezone.utc).isoformat(), "confirmation": preview["confirmation"],
                "project_sha256": workspace.project.sha256, "affected": preview["affected"]}
    if analysis is not None:
        manifest["analysis"] = analysis
    if require_availability:
        manifest["require_availability"] = True
    for index, raw in enumerate(originals):
        _save(source_file(workspace, snapshot, f"original-{index}.bin"), raw)
    for index, part in enumerate(parts):
        if "update" in part:
            saved = workspace.resolve(part["existing_path"]).read_bytes()
            if digest(saved) != part["existing_sha256"]:
                raise WorkspaceError("The destination changed before its draft update could be archived.")
            _save(source_file(workspace, snapshot, f"comparison-{index}.bin"), saved)
    for index, data in staged.items():
        _save(source_file(workspace, snapshot, f"entry-{index}.bin"), data)
    _save(source_file(workspace, snapshot, "pending.json"), canonical_json(manifest))
    return resume_import(workspace, snapshot)


def resume_import(workspace: Workspace, snapshot: str) -> dict:
    if manifest := read_manifest(workspace, snapshot):
        return manifest
    manifest = read_manifest(workspace, snapshot, pending=True)
    if manifest is None:
        raise WorkspaceError("No staged import is available. Preview the original sources again.")
    if manifest["project_sha256"] != workspace.project.sha256:
        raise WorkspaceError("Project metadata changed. Restore the staged project's metadata to resume.")
    for path, expected in manifest["affected"].items():
        if digest(workspace.resolve(path).read_bytes()) != expected:
            raise WorkspaceError("A saved entry changed. Restore its staged version before resuming.")
    for index in range(len(manifest["sources"])):
        original_bytes(workspace, manifest, index)
    writes = []
    for index, entry in enumerate(manifest["parts"]):
        if "path" not in entry:
            continue
        path = workspace.resolve(entry["path"], missing_ok=True)
        data = source_file(workspace, snapshot, f"entry-{index}.bin").read_bytes()
        if digest(data) != entry["sha256"] or path.exists() and path.read_bytes() != data:
            raise WorkspaceError("A staged entry changed. No existing entry was replaced.")
        writes.append((path, data))
    for path, data in writes:
        if not path.exists():
            _save(path, data)
    _save(source_file(workspace, snapshot, "manifest.json"), canonical_json(manifest))
    return manifest


def rollback_import(workspace: Workspace, snapshot: str) -> None:
    if read_manifest(workspace, snapshot) is not None:
        raise WorkspaceError("Only an interrupted import can be rolled back.")
    manifest = read_manifest(workspace, snapshot, pending=True)
    if manifest is None:
        raise WorkspaceError("No interrupted import is available.")
    targets = []
    for part in manifest["parts"]:
        if "path" not in part:
            continue
        target = workspace.resolve(part["path"], missing_ok=True)
        if target.exists():
            if digest(target.read_bytes()) != part["sha256"]:
                raise WorkspaceError("A staged entry was edited. Preserve that file before rolling back.")
            targets.append(target)
    for target in targets:
        target.unlink()
    pending = source_file(workspace, snapshot, "pending.json")
    archived = source_file(workspace, snapshot, "rolled-back-" + manifest["confirmation"] + ".json")
    pending.replace(archived)


def original_bytes(workspace: Workspace, manifest: dict, index: int) -> bytes:
    if not 0 <= index < len(manifest["sources"]):
        raise WorkspaceError("Source file does not exist.")
    data = source_file(workspace, manifest["id"], f"original-{index}.bin").read_bytes()
    if digest(data) != manifest["sources"][index]["sha256"]:
        raise WorkspaceError("The archived source bytes changed.")
    return data


def original_text(workspace: Workspace, manifest: dict, index: int) -> str | None:
    data = original_bytes(workspace, manifest, index)
    encoding = manifest["sources"][index]["encoding"]
    return data.decode({"utf-8": "utf-8", "utf-8-bom": "utf-8-sig", "windows-1252": "cp1252"}[encoding]) if encoding else None


def snapshots(workspace: Workspace) -> dict:
    root = source_file(workspace)
    manifests, pending, analyses = [], [], []
    for folder in sorted(root.iterdir()) if root.is_dir() else []:
        if not re.fullmatch(DIGEST, folder.name):
            continue
        if manifest := read_manifest(workspace, folder.name):
            entries = []
            for part in manifest["parts"]:
                if "path" not in part:
                    continue
                try:
                    doc = workspace.read(part["path"])
                    try:
                        assert_reviewed(workspace, doc)
                        reviewed = True
                    except WorkspaceError:
                        reviewed = False
                    entries.append(describe_entry(doc.path, doc) | {"sha256": doc.sha256, "reviewed": reviewed,
                                                                    "body": doc.body})
                except WorkspaceError:
                    entries.append({"path": part["path"], "status": "missing", "title": part["title"]})
            records = []
            for index, part in enumerate(manifest["parts"]):
                if "update" in part:
                    try:
                        doc = workspace.read(part["existing_path"])
                        applied = f'{manifest["id"]}.{index}' in doc.metadata.get("applied_import_updates", [])
                        changed = doc.sha256 != part["existing_sha256"]
                    except WorkspaceError:
                        applied, changed = False, True
                    part = part | {"update_status": "applied" if applied else "changed" if changed else "ready"}
                records.append(part)
            manifests.append(manifest | {"entries": entries, "parts": records})
        elif read_manifest(workspace, folder.name, pending=True):
            pending.append(folder.name)
        else:
            for job in folder.iterdir():
                if re.fullmatch(r"migration-[a-f0-9]{64}", job.name):
                    plan = source_file(workspace, folder.name, job.name, "plan.json")
                    if plan.is_file():
                        data = json.loads(plan.read_bytes())
                        analyses.append({"session": data["session"], "sources": [item["name"] for item in data["sources"]]})
    current = authority(workspace)
    counts = {}
    for item in manifests:
        if current.get("baseline") and item["id"] != current["baseline"]:
            try:
                rows = compare(workspace, item["id"])["rows"]
                counts[item["id"]] = sum(row["state"] != "same" for row in rows)
            except (OSError, WorkspaceError):
                counts[item["id"]] = None
    return {"authority": current, "snapshots": manifests, "pending": pending, "analyses": analyses,
            "comparison_counts": counts,
            "project_sha256": workspace.project.sha256}


def compare(workspace: Workspace, reference: str) -> dict:
    baseline = authority(workspace).get("baseline")
    left = read_manifest(workspace, baseline) if baseline else None
    right = read_manifest(workspace, reference)
    if not left or not right:
        raise WorkspaceError("Select a Paige baseline and a comparison snapshot.")
    def records(manifest: dict) -> list[dict]:
        texts = [original_text(workspace, manifest, index) for index in range(len(manifest["sources"]))]
        return [part | {"text": texts[part["source"]][part["start"]:part["end"]]}
                for part in manifest["parts"] if part["category"] and texts[part["source"]] is not None]
    before, after = records(left), records(right)
    names = lambda part: {name_key(value) for value in [part["title"], *part["aliases"]]}
    rows = []
    used = set()
    for part in before:
        matches = [(index, candidate) for index, candidate in enumerate(after) if names(part) & names(candidate)]
        used.update(index for index, _ in matches)
        uncertain = len(matches) > 1 or sum(bool(names(part) & names(candidate)) for candidate in before) > 1
        state = ("uncertain" if uncertain else "omitted" if not matches else
                 "same" if part["text"] == matches[0][1]["text"] else "different")
        rows.append({"state": state, "baseline": part, "reference": [candidate for _, candidate in matches]})
    rows.extend({"state": "added", "baseline": None, "reference": [part]}
                for index, part in enumerate(after) if index not in used)
    return {"baseline": baseline, "reference": reference, "rows": rows}


def set_authority(workspace: Workspace, options: AuthorityRequest, *, transfer: bool) -> None:
    current = authority(workspace)
    baseline = options.baseline
    snapshot = read_manifest(workspace, baseline) if baseline is not None else None
    if not options.confirmed or snapshot is None or snapshot["label"] != "paige":
        raise WorkspaceError("Explicitly confirm a saved Paige baseline.")
    if current.get("owner") == "novela":
        raise WorkspaceError("Authority has already been transferred. The transfer record is preserved.")
    if transfer and baseline != current.get("baseline"):
        raise WorkspaceError("Confirm the currently selected baseline before transferring authority.")
    fields = {"baseline": baseline, "owner": "novela" if transfer else "paige",
              "confirmed_at": datetime.now(timezone.utc).isoformat()}
    workspace.update_project({"bible_authority": fields})


def approve(workspace: Workspace, options: ReviewRequest) -> None:
    state = authority(workspace)
    baseline = state.get("baseline")
    plans = []
    if len({choice.path for choice in options.entries}) != len(options.entries):
        raise WorkspaceError("Select each entry only once.")
    for choice in options.entries:
        doc = workspace.read(choice.path)
        source = provenance(workspace, choice.path)
        if source is None or doc.sha256 != choice.sha256:
            raise WorkspaceError("The imported entry changed. Reopen it before approval.")
        if doc.metadata.get("canon_status") not in {None, "canonical"}:
            raise WorkspaceError("A noncanonical entry cannot be approved for context.")
        check_availability(workspace, choice.available_after)
        manifest, part = source
        if (manifest.get("analysis") or manifest.get("require_availability")) and not choice.availability_confirmed:
            raise WorkspaceError("Explicitly choose when this imported entry becomes available.")
        if ((manifest.get("analysis") or manifest.get("require_availability")) and choice.available_after
                and workspace.chapters[choice.available_after].metadata["canon_status"] != "canonical"):
            raise WorkspaceError("Choose a canonical chapter for imported availability.")
        original = original_text(workspace, manifest, part["source"])
        changed = (original is None or doc.body != original[part["start"]:part["end"]]
                   or "profile_version" in doc.metadata)
        conflict = ((baseline != manifest["id"] or changed) and not choice.resolution
                    if baseline else manifest["label"] != "other")
        if state.get("owner") != "novela" and conflict:
            raise WorkspaceError("Resolve this conflict against the selected Paige baseline before approval.")
        fields = {"status": "approved" if choice.path.startswith("directives/") else "canon",
                  "available_after": choice.available_after,
                  "import_review": {"content": reference_digest(doc), "baseline": baseline,
                                    "resolved": choice.resolution}}
        if manifest.get("analysis") and "profile_version" in doc.metadata:
            from .character_profiles import blocked_values, ensure_free_text, read_profile, review_digest
            profile = read_profile(doc)
            ensure_free_text(doc.body, blocked_values(profile))
            fields["profile_review"] = review_digest(profile, doc.body)
        plans.append((choice, fields))
    for choice, fields in plans:
        if update_entry(workspace, choice.path, choice.sha256, fields, allow_directive=True) is None:
            raise WorkspaceError("The imported entry changed during approval.")
