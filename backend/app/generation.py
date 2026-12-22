"""Author-approved draft generation and workspace-local run records."""

import json
from collections.abc import Generator
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from hashlib import sha256
from io import StringIO
from pathlib import Path
import re
from threading import Event, Lock
from uuid import uuid4

from .chapter_records import (
    BIBLE_INSTRUCTION, CHARACTER_INSTRUCTION, INSTRUCTION, PROPOSAL_INSTRUCTION, ChapterAnalysis, ExtendedAnalysis,
    body_digest, prose_word_count, read_summary, save_analysis,
)
from .continuity import ExcerptChoice, selected_excerpts
from .context import ChapterBibleContext, build_context, chapter_bible_context, estimate_tokens
from .character_profiles import ProfileChoice
from .metadata import WorkspaceError, manuscript_bytes
from .providers import (
    ModelInfo, OpenAIProvider, PreparedCompletion, ProviderError, TextDelta, TokenUsage,
    supports_response_schema,
)
from .settings import CompletionLimits
from .workspace import ChapterInsertion, DraftMode, Workspace, replace_file


class GenerationError(Exception):
    """An approval, catalog, budget or storage failure visible to the author."""


@dataclass(frozen=True)
class _PendingDraft:
    approval_id: str
    request: PreparedCompletion
    chapter_id: str
    source_hashes: tuple[tuple[str, str], ...]
    estimated_total_tokens: int
    capacity_limit: int | None
    retain_prompt: bool
    operation: str
    draft_mode: DraftMode
    selection: list[int] | None
    target_words: int
    summary_sha256: str | None = None
    continuity: tuple[ExcerptChoice, ...] = ()
    propose_continuity: bool = False
    editorial: bool = False
    structured_analysis: bool = False
    chapter_bible: ChapterBibleContext | None = None
    insertion: ChapterInsertion | None = None


_generation_lock = Lock()


@contextmanager
def _exclusive_generation():
    if not _generation_lock.acquire(blocking=False):
        raise GenerationError("Another generation operation is in progress.")
    try:
        yield
    finally:
        _generation_lock.release()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _require_direct_path(path: Path) -> None:
    try:
        if path.resolve(strict=True) == path:
            return
    except (OSError, RuntimeError):
        raise GenerationError("A run storage path is missing or cannot be resolved.") from None
    raise GenerationError("Redirected run storage paths are unsupported.")


def _write_result(directory: Path, result: dict) -> None:
    replace_file(directory / "result.json", (json.dumps(result, indent=2) + "\n").encode("utf-8"))


def _provider_diagnostic(error: ProviderError) -> dict:
    return {
        "message": str(error),
        "http_status": error.http_status,
        "retry_after": error.retry_after,
    }


def _estimated_cost(rates: dict[str, float] | None, usage: TokenUsage | None) -> float | None:
    if not rates or usage is None or usage.prompt_tokens is None or usage.completion_tokens is None:
        return None
    cache_reads = usage.cache_read_tokens or 0
    short_writes, long_writes = usage.cache_write_5m_tokens or 0, usage.cache_write_1h_tokens or 0
    writes = usage.cache_write_tokens if usage.cache_write_tokens is not None else short_writes + long_writes
    if short_writes + long_writes > writes or cache_reads + writes > usage.prompt_tokens:
        return None
    if "cache_write_1h" in rates and writes and short_writes + long_writes != writes:
        return None
    if ((cache_reads and "cache_input" not in rates) or (long_writes and "cache_write_1h" not in rates)):
        return None
    write_rate = rates.get("cache_write", rates["input"])
    return (
        (usage.prompt_tokens - cache_reads - writes) * rates["input"]
        + usage.completion_tokens * rates["output"]
        + cache_reads * rates.get("cache_input", 0)
        + (writes - long_writes) * write_rate
        + long_writes * rates.get("cache_write_1h", 0)
    ) / 1_000_000


def _completion_budget(
    input_tokens: int, limit: int | None, model: ModelInfo | None, *,
    margin: int = 256, capacity_limit: int | None = None,
) -> dict:
    catalog_capacity = model.context_capacity if model else None
    capacity = min((value for value in (capacity_limit, catalog_capacity) if value is not None), default=None)
    total = input_tokens + (limit or 0) + margin
    rates = model.pricing_usd_per_million if model else None
    # Pricing the entire context window at the highest known token rate avoids
    # understating the scenario when the prompt token estimate is off.
    maximum = (catalog_capacity * max(rates.values()) / 1_000_000
               if limit is None and catalog_capacity is not None and rates else None)
    return {
        "estimated_input_tokens": input_tokens, "reserved_completion_tokens": limit, "safety_margin": margin,
        "estimated_total_tokens": total, "context_capacity": capacity,
        "status": "unknown" if capacity is None else "exceeded" if total > capacity else "within",
        "estimated_cost_usd": _estimated_cost(rates, TokenUsage(input_tokens, limit)) if limit is not None else None,
        "max_cost_usd": maximum,
    }


def _candidate_checks(text: str, result: dict) -> dict:
    visible_words = prose_word_count(text)
    warnings = []
    if not visible_words:
        warnings.append("No visible prose was returned.")
        usage = result.get("usage") or {}
        reasoning = usage.get("reasoning_tokens")
        if (result.get("finish_reason") == "length" and reasoning
                and reasoning == usage.get("completion_tokens")):
            warnings.append("Reported reasoning used the completion budget.")
        if result["status"] == "completed":
            result = result | {"status": "incomplete"}
    else:
        intro = re.match(
            r"(?:(?:sure|certainly|of course)[!,.]?\s+)?"
            r"here(?:['\u2019]s| is) (?:your|the|a) (?:draft|chapter|scene|continuation|revision|replacement|answer)"
            r"(?: prose)?(?:[ \t]+you requested)?[!:][ \t]*(?:\r?\n|$)",
            text.lstrip(), re.IGNORECASE,
        )
        stripped = text.strip()
        fence = re.match(
            r"(\x60{3,}|~{3,})[^\r\n]*\r?\n(?:.*?\r?\n)?[ \t]*\1[ \t]*(?=\r?\n|$)",
            stripped, re.DOTALL,
        )
        if intro or (fence and fence.end() == len(stripped)):
            warnings.append("Possible assistant introduction or formatting wrapper.")
        if result.get("finish_reason") == "length":
            warnings.append("The provider reached its output limit. The prose may be truncated.")
        target = result.get("target_words")
        if result["status"] == "completed" and target and target != visible_words:
            warnings.append(f"Returned {visible_words:,} words against a target of {target:,}. Length is approximate.")
    return result | {"candidate_warnings": warnings, "word_count": visible_words}


def merge_candidate(body: str, candidate: str, request: dict) -> str:
    operation = request["operation"]
    newline = "\r\n" if "\r\n" in body and "\n" not in body.replace("\r\n", "") else "\n"
    if operation == "draft":
        return candidate
    if operation == "continue":
        if not body:
            return candidate
        separator = "" if body.endswith(newline * 2) else newline if body.endswith(newline) else newline * 2
        return body + separator + candidate
    selection = request.get("selection")
    if (operation != "revise" or not isinstance(selection, list) or len(selection) != 2
            or any(type(index) is not int for index in selection)
            or not 0 <= selection[0] < selection[1] <= len(body)):
        raise GenerationError("The saved revision selection is invalid.")
    start, end = selection
    if request.get("editorial_revision"):
        if "\n" in body[start:end]:
            newline = "\r\n" if "\r\n" in body[start:end] else "\n"
        candidate = candidate.replace("\r\n", "\n").replace("\n", newline)
    return body[:start] + candidate + body[end:]


class DraftGeneration:
    """A backend service bound to one explicitly opened workspace and provider."""

    def __init__(
        self, root: Path | str, provider: OpenAIProvider, completion_limits: CompletionLimits = CompletionLimits(),
    ) -> None:
        try:
            self._root = Path(root).resolve(strict=True)
        except (OSError, RuntimeError):
            raise GenerationError("The workspace root cannot be resolved.") from None
        if not self._root.is_dir():
            raise GenerationError("The workspace root must be a directory.")
        self._provider = provider
        self.completion_limits = completion_limits
        self._pending: _PendingDraft | None = None
        self._catalog: list[ModelInfo] = []
        from .editorial import EditorialReview
        from .character_analysis import CharacterAnalysis
        from .bible_migration import BibleMigration
        self.editorial = EditorialReview(self)
        self.character_analysis = CharacterAnalysis(self)
        self.bible_migration = BibleMigration(self)

    def configure_completion_limits(self, limits: CompletionLimits) -> None:
        if self.completion_limits != limits:
            self.completion_limits = limits
            self._pending = None
            self.editorial.invalidate_preview()
            self.character_analysis.pending = None
            self.bible_migration.pending = None

    def refresh_models(self) -> list[ModelInfo]:
        self._catalog = self._provider.list_models()
        return self._catalog

    def prepare(
        self, chapter_id: str | None = None, *, model: str,
        instruction: str | None = None,
        target_words: int = 1000, model_profile: str | None = None,
        max_completion_tokens: int | None = None, context_capacity: int | None = None,
        safety_margin: int = 256, retain_prompt: bool = False,
        operation: str = "draft", selection: tuple[int, int] | None = None,
        draft_mode: DraftMode | None = None,
        manuscript_sha256: str | None = None,
        context_paths: list[str] | None = None,
        context_hashes: dict[str, str] | None = None,
        project_sha256: str | None = None,
        continuity: list[ExcerptChoice] | None = None,
        profiles: list[ProfileChoice] | None = None,
        new_chapter_position: int | None = None,
        writing_action: str | None = None,
    ) -> dict:
        """Preview offline. A new preview replaces the previous pending approval."""
        with _exclusive_generation():
            _require_direct_path(self._root)
            if type(retain_prompt) is not bool:
                raise GenerationError("Prompt retention requires an explicit Boolean choice.")
            workspace = Workspace(self._root)
            if project_sha256 is not None and project_sha256 != workspace.project.sha256:
                raise WorkspaceError("Project metadata changed; refresh the context choices before previewing")
            insertion = None
            if new_chapter_position is not None:
                if (chapter_id is not None or operation != "draft" or not project_sha256 or manuscript_sha256 is not None
                        or draft_mode not in (None, "quick") or writing_action is not None):
                    raise WorkspaceError("A new chapter draft needs a current project and its own insertion position.")
                insertion = workspace.plan_chapter(new_chapter_position)
                workspace = workspace.with_planned_chapter(insertion)
                chapter_id = insertion.chapter_id
                draft_mode = "quick"
            if chapter_id not in workspace.chapters:
                raise WorkspaceError("Target chapter is not in project chapter_order")
            chapter = workspace.chapters[chapter_id]
            if chapter.metadata["status"].strip().casefold() == "locked":
                raise WorkspaceError("The target chapter is locked.")
            if writing_action is not None:
                if operation != "draft" or writing_action not in ("draft_empty", "redraft"):
                    raise WorkspaceError("Choose a valid writing action for this draft.")
                if bool(chapter.body.strip()) != (writing_action == "redraft"):
                    raise WorkspaceError("The target chapter's prose does not match the writing action. Reload it and choose again.")
            limit = self.completion_limits.effective(max_completion_tokens)
            catalog_model = next((item for item in self._catalog if item.id == model and item.offline is not True), None)
            catalog_capacity = catalog_model.context_capacity if catalog_model else None
            preview = build_context(
                workspace, chapter_id, model=model, instruction=instruction,
                target_words=target_words, model_profile=model_profile,
                max_completion_tokens=limit, safety_margin=safety_margin,
                context_capacity=context_capacity if context_capacity is not None else catalog_capacity,
                operation=operation, selection=selection,
                manuscript_sha256=manuscript_sha256, draft_mode=draft_mode,
                context_paths=context_paths, context_hashes=context_hashes,
                continuity=continuity, profiles=profiles,
            )
            request = self._provider.prepare_completion(**preview["request_preview"])
            input_tokens = estimate_tokens(request.body.decode("utf-8"))
            budget = _completion_budget(input_tokens, limit, catalog_model, margin=safety_margin, capacity_limit=context_capacity)
            if budget["status"] == "exceeded" and preview["budget"]["status"] != "exceeded":
                preview["warnings"].append("The full request estimate exceeds the context capacity.")
            self._pending = _PendingDraft(
                uuid4().hex, request, chapter_id, tuple(preview["source_hashes"].items()),
                budget["estimated_total_tokens"], context_capacity, retain_prompt, operation, preview["draft_mode"],
                preview.get("selection"), target_words, continuity=tuple(continuity or ()), insertion=insertion,
            )
            return preview | {
                "approval_id": self._pending.approval_id,
                "provider_url": request.url,
                "request_preview": request.payload(),
                "retain_prompt": retain_prompt,
                "budget": budget,
                "destination": {"chapter_id": chapter_id, "title": chapter.metadata["title"],
                                "position": workspace.order.index(chapter_id), "new": insertion is not None},
            }

    def discard_preview(self, approval_id: str) -> None:
        with _exclusive_generation():
            if self._pending is not None and self._pending.approval_id == approval_id:
                self._pending = None

    def prepare_chapter_record(
        self, chapter_id: str, model: str, source_body_sha256: str, regenerate: bool = False,
        propose_continuity: bool = False, excluded_bible_paths: list[str] | None = None,
    ) -> dict:
        with _exclusive_generation():
            _require_direct_path(self._root)
            workspace = Workspace(self._root)
            chapter = workspace.chapters.get(chapter_id)
            if chapter is None:
                raise WorkspaceError("Chapter not found.")
            digest = body_digest(chapter.body)
            if source_body_sha256 != digest:
                raise GenerationError("The saved manuscript changed. Reopen the chapter before finishing it.")
            if not prose_word_count(chapter.body):
                raise WorkspaceError("Save some manuscript prose before finishing this chapter.")
            summary = read_summary(workspace, chapter_id)
            if summary and summary.metadata["source_body_sha256"] == digest and not regenerate:
                raise GenerationError("This chapter already has a current summary. Choose Regenerate to replace it.")
            model_info = next((item for item in self._catalog if item.id == model), None)
            structured = supports_response_schema(model_info)
            analysis_model = ExtendedAnalysis if propose_continuity else ChapterAnalysis
            limit = self.completion_limits.effective(None)
            bible = chapter_bible_context(workspace, chapter_id, tuple(excluded_bible_paths or ()))
            request = self._provider.prepare_completion(model, [
                {"role": "system", "content": INSTRUCTION + BIBLE_INSTRUCTION + CHARACTER_INSTRUCTION
                    + (PROPOSAL_INSTRUCTION if propose_continuity else "")},
                {"role": "user", "content": chapter.body},
                {"role": "user", "content": json.dumps({"story_bible": bible.rows}, ensure_ascii=False, separators=(",", ":"))},
            ], limit, response_schema=analysis_model.model_json_schema() if structured else None)
            input_tokens = estimate_tokens(request.body.decode("utf-8"))
            budget = _completion_budget(input_tokens, limit, model_info)
            self._pending = _PendingDraft(
                uuid4().hex, request, chapter_id, ((chapter.path, digest),),
                budget["estimated_total_tokens"], budget["context_capacity"],
                False, "chapter_record", "quick", None, 0, summary.sha256 if summary else None,
                propose_continuity=propose_continuity, structured_analysis=structured, chapter_bible=bible,
            )
            warnings = list(bible.warnings)
            if budget["status"] == "unknown":
                warnings.append("Model context capacity is unknown.")
            elif budget["status"] == "exceeded":
                warnings.append("The request exceeds model capacity. Deselect Story Bible contents or choose a model with more capacity, then preview again.")
            return {
                "approval_id": self._pending.approval_id, "provider_url": request.url,
                "request_preview": request.payload(),
                "manifest": [{"path": chapter.path, "estimated_tokens": estimate_tokens(chapter.body)}, *bible.manifest],
                "warnings": warnings,
                "budget": budget,
            }

    def run(self, approval_id: str) -> dict:
        """Consume an explicitly approved preview, stream synchronously, and return the run result."""
        with closing(self.stream(approval_id)) as events:
            for kind, data in events:
                if kind == "done":
                    return data
        raise GenerationError("The generation ended without a result.")

    def stream(self, approval_id: str, cancelled: Event | None = None) -> Generator[tuple[str, dict], None, None]:
        """Yield run events as durable progress is made. Close to stop a partial run."""
        with _exclusive_generation():
            draft = self._pending
            if draft is None or approval_id != draft.approval_id:
                raise GenerationError("Approve the current draft preview before generating.")
            self._pending = None
            self._verify_sources(draft)
            model = self._verify_catalog(draft)
            workspace = self._verify_sources(draft)
            try:
                if draft.insertion is not None:
                    if cancelled is not None and cancelled.is_set():
                        return
                    plan = draft.insertion
                    workspace.insert_chapter(plan.title, plan.position, chapter_id=plan.chapter_id)
                    self._verify_sources(replace(draft, insertion=None))
                yield from self._save_run(draft, model, cancelled)
            except OSError:
                raise GenerationError("The generation run could not be saved.") from None

    def _verify_sources(self, draft: _PendingDraft) -> Workspace:
        _require_direct_path(self._root)
        try:
            workspace = Workspace(self._root)
            if draft.operation == "chapter_record":
                chapter = workspace.chapters[draft.chapter_id]
                if ((chapter.path, body_digest(chapter.body)),) != draft.source_hashes:
                    raise WorkspaceError("The saved manuscript body changed.")
                summary = read_summary(workspace, draft.chapter_id)
                if (summary.sha256 if summary else None) != draft.summary_sha256:
                    raise WorkspaceError("The summary changed.")
                if draft.chapter_bible is not None:
                    current = chapter_bible_context(workspace, draft.chapter_id, draft.chapter_bible.excluded_paths)
                    if current.sha256 != draft.chapter_bible.sha256:
                        raise WorkspaceError("The Story Bible changed.")
            else:
                source = workspace.with_planned_chapter(draft.insertion) if draft.insertion else workspace
                selected_excerpts(source, draft.chapter_id, list(draft.continuity))
                for path, expected in draft.source_hashes:
                    if source.read(path).sha256 != expected:
                        raise WorkspaceError("A preview source changed.")
        except (WorkspaceError, KeyError):
            raise GenerationError("Workspace sources changed or became invalid. Prepare a new preview.") from None
        return workspace

    def _verify_catalog(self, draft: _PendingDraft) -> ModelInfo:
        if draft.capacity_limit is not None and draft.estimated_total_tokens > draft.capacity_limit:
            raise GenerationError("The estimated request exceeds the supplied context limit.")
        matches = [model for model in self.refresh_models()
                   if model.id == draft.request.requested_model]
        if len(matches) != 1 or matches[0].offline is True:
            raise GenerationError("The selected model is unavailable in the provider catalog.")
        if draft.operation == "chapter_record" and supports_response_schema(matches[0]) != draft.structured_analysis:
            raise GenerationError("Analysis model capabilities changed. Prepare a new preview.")
        capacity = matches[0].context_capacity
        if capacity is None:
            raise GenerationError("The provider catalog does not specify this model's context capacity.")
        if draft.estimated_total_tokens > capacity:
            raise GenerationError("The estimated request exceeds the selected model's context capacity.")
        return matches[0]

    def _save_run(
        self, draft: _PendingDraft, model: ModelInfo, cancelled: Event | None,
    ) -> Generator[tuple[str, dict], None, None]:
        runs = self._root / "runs"
        runs.mkdir(exist_ok=True)
        _require_direct_path(runs)
        run_id = uuid4().hex
        directory = runs / run_id
        directory.mkdir()
        request = {
            "schema_version": 1,
            "run_id": run_id,
            "chapter_id": draft.chapter_id,
            "operation": draft.operation,
            "draft_mode": draft.draft_mode,
            "selection": draft.selection,
            "provider_url": draft.request.url,
            "requested_model": draft.request.requested_model,
            "payload_sha256": sha256(draft.request.body).hexdigest(),
            "source_hashes": dict(draft.source_hashes),
            "estimated_total_tokens": draft.estimated_total_tokens,
            "catalog_context_capacity": model.context_capacity,
            "pricing_usd_per_million": model.pricing_usd_per_million,
        }
        record_run = draft.operation == "chapter_record"
        if record_run:
            request["source_body_sha256"] = draft.source_hashes[0][1]
            del request["source_hashes"], request["draft_mode"], request["selection"]
            if draft.chapter_bible is not None:
                request["story_bible_sha256"] = draft.chapter_bible.sha256
                request["story_bible_sources"] = draft.chapter_bible.source_hashes
        if draft.editorial:
            request["editorial_revision"] = True
        if draft.continuity:
            request["continuity"] = [choice.model_dump() for choice in draft.continuity]
        if draft.retain_prompt:
            request["payload"] = draft.request.payload()
        result = {
            "schema_version": 1,
            "run_id": run_id,
            "chapter_id": draft.chapter_id,
            "status": "running",
            "operation": draft.operation,
            "draft_mode": draft.draft_mode,
            "target_words": draft.target_words,
            "word_count": 0,
            "started_at": _now(),
            "finished_at": None,
            "requested_model": draft.request.requested_model,
            "resolved_model": None,
            "finish_reason": None,
            "request_id": None,
            "inference_request_id": None,
            "usage": None,
            "estimated_cost_usd": None,
            "error": None,
        }
        if record_run:
            del result["draft_mode"], result["target_words"]
        _write_result(directory, result)
        has_text = False
        words = 0
        inside_word = False
        try:
            with (directory / "request.json").open("x", encoding="utf-8") as stream:
                json.dump(request, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
            output = StringIO() if record_run else (directory / "candidate.md").open("x", encoding="utf-8", newline="\n")
            with output as candidate:
                yield "start", {"run_id": run_id, "chapter_id": draft.chapter_id}
                with closing(self._provider.stream_completion(draft.request)) as events:
                    while cancelled is None or not cancelled.is_set():
                        event = next(events, None)
                        if cancelled is not None and cancelled.is_set():
                            result.update(status="cancelled")
                            break
                        if event is None:
                            raise ProviderError("The stream ended without a terminal result.")
                        if isinstance(event, TextDelta):
                            words += len(re.findall(r"\S+", event.text))
                            if inside_word and event.text and not event.text[0].isspace():
                                words -= 1
                            if event.text:
                                inside_word = not event.text[-1].isspace()
                            candidate.write(event.text)
                            candidate.flush()
                            has_text = has_text or bool(event.text)
                            if record_run:
                                if candidate.tell() > 100_000:
                                    raise WorkspaceError("The chapter record response is too large.")
                            else:
                                yield "delta", {"text": event.text}
                        else:
                            result.update(
                                status=event.status,
                                resolved_model=event.resolved_model,
                                finish_reason=event.finish_reason,
                                request_id=event.request_id,
                                inference_request_id=event.inference_request_id,
                                usage=asdict(event.usage) if event.usage is not None else None,
                                estimated_cost_usd=_estimated_cost(
                                    model.pricing_usd_per_million, event.usage
                                ) if event.resolved_model in (None, model.id) else None,
                                error=_provider_diagnostic(event.error) if event.error is not None else None,
                            )
                            if record_run and event.finish_reason == "length" and not result["error"]:
                                result["error"] = {"message": "The provider reached its output limit before completing the chapter record."}
                            break
                    else:
                        result.update(status="cancelled")
                if record_run and result["status"] == "completed":
                    saved = save_analysis(
                        self._root, draft.chapter_id, draft.source_hashes[0][1], draft.summary_sha256,
                        directory, candidate.getvalue(), cancelled, draft.propose_continuity, draft.chapter_bible,
                    )
                    if not saved:
                        result.update(status="cancelled")
        except WorkspaceError as error:
            result.update(status="failed", error={"message": str(error)})
        except ProviderError as error:
            result.update(
                status="incomplete" if has_text else "failed",
                request_id=error.request_id, inference_request_id=error.inference_request_id,
                error=_provider_diagnostic(error),
            )
        except (KeyboardInterrupt, GeneratorExit):
            result.update(status="cancelled")
            raise
        except (OSError, UnicodeError):
            result.update(
                status="incomplete" if has_text else "failed",
                error={"message": "The local generation run could not be written."},
            )
            raise GenerationError("The generation run could not be saved.") from None
        finally:
            if result["status"] != "running":
                result["finished_at"] = _now()
                result["word_count"] = words
                if not record_run:
                    path = directory / "candidate.md"
                    text = ""
                    if path.exists() or path.is_symlink():
                        _require_direct_path(path)
                        text = path.read_bytes().decode("utf-8")
                    result = _candidate_checks(text, result)
                _write_result(directory, result)
        yield "done", result

    def _run_directory(self, run_id: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{32}", run_id):
            raise FileNotFoundError("Run not found.")
        directory = self._root / "runs" / run_id
        if not directory.is_dir():
            raise FileNotFoundError("Run not found.")
        _require_direct_path(directory)
        return directory

    def _read_request(self, run_id: str) -> dict:
        path = self._run_directory(run_id) / "request.json"
        _require_direct_path(path)
        return json.loads(path.read_bytes())

    def read_candidate(self, run_id: str) -> dict:
        """Read the status and visible candidate without exposing the retained prompt."""
        directory = self._run_directory(run_id)
        result_path = directory / "result.json"
        _require_direct_path(result_path)
        with result_path.open(encoding="utf-8") as stream:
            result = json.load(stream)
        if result.get("operation", "draft") not in {"draft", "continue", "revise"}:
            raise FileNotFoundError("Draft run not found.")
        candidate = directory / "candidate.md"
        if candidate.exists() or candidate.is_symlink():
            _require_direct_path(candidate)
            text = candidate.read_bytes().decode("utf-8")
        else:
            text = ""
        return {"result": _candidate_checks(text, result) if result.get("finished_at") else result, "candidate": text}

    def list_candidates(self, chapter_id: str) -> list[dict]:
        runs = self._root / "runs"
        if not runs.exists() and not runs.is_symlink():
            return []
        _require_direct_path(runs)
        results = []
        for directory in runs.iterdir():
            if not re.fullmatch(r"[0-9a-f]{32}", directory.name):
                continue
            _require_direct_path(directory)
            path = directory / "result.json"
            if not path.exists():
                continue
            _require_direct_path(path)
            result = json.loads(path.read_text(encoding="utf-8"))
            if result["chapter_id"] == chapter_id and result.get("operation", "draft") in {"draft", "continue", "revise"}:
                results.append(result)
        return sorted(results, key=lambda result: result["started_at"], reverse=True)

    def reject(self, run_id: str) -> dict:
        with _exclusive_generation():
            directory = self._run_directory(run_id)
            result = self.read_candidate(run_id)["result"]
            if result["status"] == "running" or result.get("accepted_at") or (directory / "previous.md").exists():
                raise GenerationError("This candidate cannot be rejected.")
            if not result.get("rejected_at"):
                result["rejected_at"] = _now()
                _write_result(directory, result)
            return result

    def restore(self, run_id: str) -> dict:
        with _exclusive_generation():
            directory = self._run_directory(run_id)
            review = self.read_candidate(run_id)
            result = review["result"]
            backup = directory / "previous.md"
            if (result["status"] != "completed" or not review["candidate"].strip()
                    or result.get("accepted_at") or backup.exists() or backup.is_symlink()):
                raise GenerationError("Only a completed, unaccepted candidate with draft text can be restored.")
            if result.pop("rejected_at", None) is not None:
                _write_result(directory, result)
            return result

    def accept(self, run_id: str) -> dict:
        """Apply the candidate to its target while preserving the current front matter."""
        with _exclusive_generation():
            directory = self._run_directory(run_id)
            review = self.read_candidate(run_id)
            result, candidate = review["result"], review["candidate"]
            if result["status"] != "completed" or result.get("rejected_at") or not candidate.strip():
                raise GenerationError("Only a completed run with draft text can be accepted.")
            request = self._read_request(run_id)
            chapter_id = request["chapter_id"]
            operation = request["operation"]
            if (request["run_id"] != run_id or result["run_id"] != run_id
                    or result["chapter_id"] != chapter_id or operation not in {"draft", "continue", "revise"}
                    or result.get("operation", "draft") != operation):
                raise GenerationError("The draft run records do not agree.")
            workspace = Workspace(self._root)
            chapter = workspace.chapters.get(chapter_id)
            project_matches = workspace.project.sha256 == request["source_hashes"].get(workspace.project.path)
            backup = directory / "previous.md"
            if project_matches and chapter and chapter.sha256 == result.get("pending_manuscript_sha256"):
                _require_direct_path(backup)
                if not backup.is_file():
                    raise GenerationError("The previous manuscript snapshot is missing.")
                return self._finish_acceptance(directory, result, chapter.sha256)
            if request.get("editorial_revision"):
                for path, expected in request["source_hashes"].items():
                    if workspace.read(path).sha256 != expected:
                        raise GenerationError("An editorial revision source changed. Preview a fresh replacement.")
            if not project_matches:
                raise GenerationError("Project metadata changed since the preview. Generate a fresh candidate.")
            if result.get("accepted_at"):
                raise GenerationError("This candidate has already been accepted.")
            if chapter is None:
                raise GenerationError("The target chapter is no longer in this workspace.")
            if chapter.metadata["status"].strip().casefold() == "locked":
                raise GenerationError("The target chapter is locked.")
            base_hash = request["source_hashes"].get(chapter.path)
            if base_hash is None:
                raise GenerationError("The draft run is missing its manuscript source.")
            if operation != "continue" and chapter.sha256 != base_hash:
                raise GenerationError("The manuscript changed since the preview. Generate a fresh candidate.")
            try:
                selected_excerpts(workspace, chapter_id, [
                    ExcerptChoice.model_validate(choice) for choice in request.get("continuity", [])
                ])
            except ValueError:
                raise GenerationError("Selected continuity changed. Prepare a fresh candidate.") from None
            target = workspace.resolve(chapter.path)
            original = target.read_bytes()
            if sha256(original).hexdigest() != chapter.sha256:
                raise GenerationError("The manuscript changed while preparing acceptance.")
            body = merge_candidate(chapter.body, candidate, request)
            updated = manuscript_bytes(original, chapter, body)
            updated_hash = sha256(updated).hexdigest()
            if backup.exists() or backup.is_symlink():
                _require_direct_path(backup)
                if backup.read_bytes() != original:
                    raise GenerationError("The previous manuscript snapshot does not match the draft base.")
            else:
                replace_file(backup, original)
            if updated != original:
                # Record the intended bytes before replacing the manuscript so a retry can finish the receipt.
                result["pending_manuscript_sha256"] = updated_hash
                _write_result(directory, result)
            if workspace.resolve(chapter.path).read_bytes() != original:
                raise GenerationError("The manuscript changed while preparing acceptance.")
            replace_file(target, updated)
            return self._finish_acceptance(directory, result, updated_hash)

    @staticmethod
    def _finish_acceptance(directory: Path, result: dict, manuscript_hash: str) -> dict:
        result.pop("pending_manuscript_sha256", None)
        result["accepted_at"] = _now()
        _write_result(directory, result)
        return {"run_id": result["run_id"], "chapter_id": result["chapter_id"], "sha256": manuscript_hash}

    def recover_interrupted(self) -> int:
        """Mark persisted running records incomplete when opening a workspace after restart."""
        with _exclusive_generation():
            runs = self._root / "runs"
            if not runs.exists() and not runs.is_symlink():
                return 0
            _require_direct_path(runs)
            recovered = 0
            for directory in runs.iterdir():
                if not re.fullmatch(r"[0-9a-f]{32}", directory.name):
                    continue
                _require_direct_path(directory)
                path = directory / "result.json"
                if not path.exists() and not path.is_symlink():
                    continue
                _require_direct_path(path)
                with path.open(encoding="utf-8") as stream:
                    result = json.load(stream)
                if result["status"] == "running":
                    result.update(
                        status="incomplete", finished_at=_now(),
                        error={"message": "Novela stopped before the generation finished."},
                    )
                    for review_pass in result.get("passes", []):
                        if review_pass["status"] in {"queued", "running"}:
                            review_pass["status"] = "incomplete"
                    _write_result(directory, result)
                    recovered += 1
            return recovered
