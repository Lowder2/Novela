"""Paid analysis and human-reviewed migration into the Story Bible source archive."""

from contextlib import closing
from dataclasses import asdict, dataclass
import json
import re
from uuid import uuid4

from pydantic import Field

from . import bible_import as archive
from .bible import FOLDERS, check_title, describe_entry, entry_id, name_key
from .character_profiles import is_character, read_profile, reference_is_approved
from .context import estimate_tokens
from .editorial import catalog_models
from .generation import (
    GenerationError, _completion_budget, _estimated_cost, _exclusive_generation, _now, _provider_diagnostic,
    _require_direct_path, _write_result,
)
from .metadata import WorkspaceError
from .migration_findings import INSTRUCTIONS, parse_findings
from .providers import PreparedCompletion, ProviderError, TextDelta
from .workspace import Workspace

OPERATION = "story_bible_import"
UNIT_SIZE = 6000
BATCH_SIZE = 9500
MAX_BATCHES = 150
SESSION = r"^[a-f0-9]{64}\.[a-f0-9]{64}$"


class BatchRequest(archive.StrictModel):
    session: str = Field(pattern=SESSION)
    batch: int = Field(ge=0, lt=MAX_BATCHES)
    model: str = Field(min_length=1, max_length=240)
    max_completion_tokens: int | None = Field(default=None, ge=128, le=64000)


@dataclass(frozen=True)
class Pending:
    approval: str
    options: BatchRequest
    request: PreparedCompletion
    binding: str
    units: list[dict]
    match_ids: set[str]
    tokens: int
    limit: int | None


def _json(path):
    return json.loads(path.read_bytes())


def _fingerprint(value):
    return archive.digest(archive.canonical_json(value))


def _job(workspace, session, name):
    if not re.fullmatch(SESSION, session):
        raise WorkspaceError("Invalid import analysis session.")
    snapshot, plan = session.split(".")
    return archive.source_file(workspace, snapshot, f"migration-{plan}", name)


def _plan(workspace, session):
    path = _job(workspace, session, "plan.json")
    if not path.is_file():
        raise WorkspaceError("Open the import sources before analyzing or reviewing this session.")
    return _json(path)


def _source_units(options, texts):
    units = []
    for index, (source, text) in enumerate(zip(options.sources, texts)):
        if not text:
            continue
        if source.keep_whole:
            parts = []
        elif source.separator:
            parts = archive._split(source, text, index)
        else:
            parts = archive.explicit_parts(text, index)
        for part in parts or [archive.Part(source=index, start=0, end=len(text), title="")]:
            cursor = part.start
            while cursor < part.end:
                end = min(cursor + UNIT_SIZE, part.end)
                if end < part.end:
                    paragraph = text.rfind("\n\n", cursor + UNIT_SIZE // 2, end)
                    line = text.rfind("\n", cursor + UNIT_SIZE // 2, end)
                    if paragraph != -1:
                        end = paragraph + 2
                    elif line != -1:
                        end = line + 1
                if text[cursor:end].strip():
                    units.append({"id": f"S{len(units) + 1}", "source": index, "start": cursor, "end": end,
                                  "category": part.category, "title": part.title if part.category else ""})
                cursor = end
    batches, size = [], 0
    for unit in units:
        length = unit["end"] - unit["start"]
        if not batches or size + length > BATCH_SIZE or len(batches[-1]) >= 6:
            batches.append([])
            size = 0
        batches[-1].append(unit)
        size += length
    if len(batches) > MAX_BATCHES:
        raise WorkspaceError("These sources need more than 150 analysis batches. Analyze fewer sources at a time.")
    return batches


def start(workspace, options):
    if options.parts is not None:
        raise WorkspaceError("AI import analyzes sources before choosing entry drafts.")
    snapshot, infos, originals, texts = archive.decode_sources(options)
    if manifest := archive.read_manifest(workspace, snapshot):
        return {"already_imported": True, "snapshot": snapshot, "manifest": manifest}
    if archive.read_manifest(workspace, snapshot, pending=True):
        raise WorkspaceError("Resume the staged import from the source archive.")
    if any("issue" in info for info in infos):
        return {"snapshot": snapshot, "sources": infos}
    batches = _source_units(options, texts)
    key = _fingerprint({"version": 1, "label": options.label, "sources": infos, "batches": batches})
    session = f"{snapshot}.{key}"
    target = _job(workspace, session, "plan.json")
    if not target.exists():
        for index, data in enumerate(originals):
            path = archive.source_file(workspace, snapshot, f"original-{index}.bin")
            if not path.exists():
                archive._save(path, data)
            elif path.read_bytes() != data:
                raise WorkspaceError("The staged source bytes changed.")
        archive._save(target, archive.canonical_json({"id": snapshot, "session": session, "label": options.label,
                                                     "sources": infos, "batches": batches}))
    return analysis_status(workspace, session)


def _attempts(workspace, plan, batch):
    path = _job(workspace, plan["session"], f"batch-{batch}.json")
    runs = _json(path) if path.exists() else []
    for run_id in runs:
        if not re.fullmatch(r"[0-9a-f]{32}", run_id):
            raise WorkspaceError("Invalid migration run record.")
        result = workspace.root / "runs" / run_id / "result.json"
        _require_direct_path(result)
        yield _json(result)


def analysis_status(workspace, session):
    plan = _plan(workspace, session)
    batches = []
    for index, units in enumerate(plan["batches"]):
        attempts = [{key: value for key, value in attempt.items() if key != "findings"}
                    | {"finding_count": len(attempt["findings"])}
                    for attempt in _attempts(workspace, plan, index)]
        batches.append({"index": index, "units": units, "attempts": attempts,
                        "status": attempts[-1]["status"] if attempts else "pending",
                        "successful": any(attempt["status"] == "completed" for attempt in attempts)})
    return {"session": session, "snapshot": plan["id"], "sources": plan["sources"], "batches": batches,
            "already_imported": archive.read_manifest(workspace, plan["id"]) is not None}


def raw_response(workspace, session, run_id):
    plan = _plan(workspace, session)
    if not any(run["run_id"] == run_id for batch in range(len(plan["batches"])) for run in _attempts(workspace, plan, batch)):
        raise WorkspaceError("This response does not belong to the import session.")
    path = workspace.root / "runs" / run_id / "response.md"
    if not path.exists():
        return {"text": ""}
    _require_direct_path(path)
    return {"text": path.read_bytes().decode("utf-8")}


def _saved(workspace):
    entries, hashes = {}, {}
    for path in workspace.document_paths():
        if not path.startswith(("bible/", "directives/")):
            continue
        hashes[path] = archive.digest(workspace.resolve(path).read_bytes())
        try:
            doc = workspace.read(path)
        except WorkspaceError:
            doc = None
        row = describe_entry(path, doc)
        if path.startswith("directives/"):
            row["category"] = "directive"
        entries[entry_id(path)] = row | {"doc": doc}
    return entries, hashes


def _names(entry):
    return {name_key(name) for name in [entry["title"], *entry.get("aliases", [])]} - {""}


def _contains(text, name):
    return bool(re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", text))


def _comparison(workspace, entries, units):
    body = name_key("\n".join(unit["text"] for unit in units))
    matches, nearby, omitted = [], [], []
    remaining = 10000
    for identifier, row in entries.items():
        identity = {key: row[key] for key in ("title", "aliases", "category", "status")}
        identity["id"] = identifier
        if not any(_contains(body, name) for name in _names(row)):
            nearby.append(identity)
            continue
        doc = row["doc"]
        if doc is not None and row["status"] in {"canon", "approved"}:
            try:
                if doc.metadata.get("canon_status") not in {None, "canonical"}:
                    raise WorkspaceError("Noncanonical reference.")
                archive.assert_reviewed(workspace, doc)
                profile = read_profile(doc) if is_character(doc.path) else None
                if profile and not reference_is_approved(doc, profile):
                    raise WorkspaceError("The saved profile is awaiting review.")
            except WorkspaceError:
                omitted.append(row["title"])
            else:
                established = ({"fields": [{"kind": field.section, "label": field.label, "value": field.value,
                                           "available_after": field.available_after}
                                          for field in profile.fields if field.visibility == "eligible"]}
                               if profile else {"text": doc.body})
                size = len(archive.canonical_json(established))
                if size <= remaining:
                    identity["established"] = established
                    identity["available_after"] = row["available_after"]
                    remaining -= size
                else:
                    omitted.append(row["title"])
        matches.append(identity)
    # Include the compact identity index when it fits, with exact mentioned names first.
    remaining = 12000
    chosen = []
    for identity in matches + nearby:
        size = len(archive.canonical_json({key: value for key, value in identity.items() if key != "established"}))
        if size <= remaining:
            chosen.append(identity)
            remaining -= size
        elif identity in matches:
            omitted.append(identity["title"])
    warnings = []
    if len(chosen) < len(entries):
        warnings.append(f"{len(entries) - len(chosen)} saved identities were left out of this request. "
                        "Local review still checks all saved names and aliases.")
    if omitted:
        warnings.append("Saved reference text or fields were unavailable for remote comparison: " + ", ".join(omitted))
    return chosen, warnings


class BibleMigration:
    def __init__(self, service):
        self.service = service
        self.pending: Pending | None = None

    def _inputs(self, options):
        _require_direct_path(self.service._root)
        workspace = Workspace(self.service._root)
        plan = _plan(workspace, options.session)
        if options.batch >= len(plan["batches"]):
            raise WorkspaceError("Choose an available analysis batch.")
        if archive.read_manifest(workspace, plan["id"]) or archive.read_manifest(workspace, plan["id"], pending=True):
            raise WorkspaceError("These sources already have a saved or staged import.")
        if any(run["status"] == "completed" for run in _attempts(workspace, plan, options.batch)):
            raise WorkspaceError("This batch already completed.")
        units = plan["batches"][options.batch]
        texts = {index: archive.original_text(workspace, plan, index) for index in {unit["source"] for unit in units}}
        units = [unit | {"text": texts[unit["source"]][unit["start"]:unit["end"]]} for unit in units]
        entries, hashes = _saved(workspace)
        binding = _fingerprint([plan, options.batch, workspace.project.sha256, hashes])
        return workspace, plan, units, entries, binding

    def prepare(self, options):
        with _exclusive_generation():
            self.pending = None
            workspace, _, units, entries, binding = self._inputs(options)
            model = catalog_models(self.service._catalog).get(options.model)
            if model is None:
                raise GenerationError("Load the provider catalog and choose an available model.")
            comparison, warnings = _comparison(workspace, entries, units)
            data = {"sources": units, "saved_identities": comparison}
            messages = [{"role": "system", "content": INSTRUCTIONS},
                        {"role": "user", "content": archive.canonical_json(data).decode("utf-8")}]
            limit = self.service.completion_limits.effective(options.max_completion_tokens)
            request = self.service._provider.prepare_completion(model.id, messages, limit)
            tokens = estimate_tokens(request.body.decode("utf-8"))
            budget = _completion_budget(tokens, limit, model)
            if budget["status"] == "exceeded":
                raise GenerationError("This batch exceeds the model capacity. Choose a larger model or a smaller completion ceiling.")
            self.pending = Pending(uuid4().hex, options, request, binding, units,
                                   {row["id"] for row in comparison}, tokens, limit)
            return {"approval_id": self.pending.approval, "provider_url": request.url, "model": model.id,
                    "response_label": "Markdown findings", "request_preview": request.payload(), "warnings": warnings,
                    "estimated_input_tokens": tokens, "max_completion_tokens": limit,
                    "estimated_cost_usd": budget["estimated_cost_usd"], "max_cost_usd": budget["max_cost_usd"]}

    def stream(self, approval, cancelled=None):
        with _exclusive_generation():
            pending = self.pending
            if pending is None or pending.approval != approval:
                raise GenerationError("Approve the current import analysis preview first.")
            self.pending = None
            workspace, plan, _, _, binding = self._inputs(pending.options)
            if binding != pending.binding:
                raise GenerationError("The import comparison changed. Prepare a fresh request preview.")
            model = catalog_models(self.service.refresh_models()).get(pending.request.requested_model)
            if model is None or _completion_budget(pending.tokens, pending.limit, model)["status"] == "exceeded":
                raise GenerationError("The model or its capacity changed. Prepare a fresh request preview.")
            if self._inputs(pending.options)[-1] != binding:
                raise GenerationError("The import comparison changed. Prepare a fresh request preview.")
            yield from self._run(workspace, plan, pending, model, cancelled)

    def _run(self, workspace, plan, pending, model, cancelled):
        runs = workspace.root / "runs"
        runs.mkdir(exist_ok=True)
        _require_direct_path(runs)
        run_id = uuid4().hex
        directory = runs / run_id
        directory.mkdir()
        batch = pending.options.batch
        record = {"operation": OPERATION, "run_id": run_id, "schema_version": 1, "session": plan["session"],
                  "batch": batch, "requested_model": model.id, "provider_url": pending.request.url,
                  "payload_sha256": archive.digest(pending.request.body), "comparison_sha256": pending.binding}
        archive._save(directory / "request.json", archive.canonical_json(record))
        result = record | {"chapter_id": None, "status": "running", "started_at": _now(), "finished_at": None,
                           "findings": [], "usage": None, "estimated_cost_usd": None, "error": None}
        _write_result(directory, result)
        path = _job(workspace, plan["session"], f"batch-{batch}.json")
        attempts = _json(path) if path.exists() else []
        archive._save(path, archive.canonical_json([*attempts, run_id]))
        raw = ""
        try:
            yield "start", {"run_id": run_id}
            if cancelled is not None and cancelled.is_set():
                result["status"] = "cancelled"
            else:
                with closing(self.service._provider.stream_completion(pending.request)) as events:
                    for event in events:
                        if isinstance(event, TextDelta):
                            raw += event.text
                            if len(raw) > 250000:
                                raise GenerationError("The Markdown response exceeded the local analysis limit.")
                        else:
                            result.update(status=event.status, finish_reason=event.finish_reason,
                                          resolved_model=event.resolved_model,
                                          usage=asdict(event.usage) if event.usage else None,
                                          estimated_cost_usd=_estimated_cost(model.pricing_usd_per_million, event.usage)
                                          if event.resolved_model in {None, model.id} else None,
                                          error=_provider_diagnostic(event.error) if event.error else None)
                            break
                        if cancelled is not None and cancelled.is_set():
                            result["status"] = "cancelled"
                            break
        except ProviderError as error:
            result.update(status="failed", error=_provider_diagnostic(error))
        except GenerationError as error:
            result.update(status="failed", error={"message": str(error)})
        finally:
            findings, rejected = parse_findings(raw, pending.units, pending.match_ids)
            status = result["status"]
            if status == "running" or result.get("finish_reason") == "length":
                status = "incomplete"
            if status == "completed" and rejected:
                status = "partial" if findings else "failed"
            if status in {"incomplete", "failed"} and findings:
                status = "partial"
            if rejected and result["error"] is None:
                result["error"] = {"message": "Some Markdown findings were missing or could not be verified against the source."}
            result.update(status=status, findings=findings, rejected_findings=rejected, finished_at=_now())
            archive._save(directory / "response.md", raw.encode("utf-8"))
            _write_result(directory, result)
        yield "done", result
