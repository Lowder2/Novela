"""Author-approved draft generation and workspace-local run records."""

import json
from collections.abc import Generator
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from threading import Lock
from uuid import uuid4

from .context import build_context, estimate_tokens
from .metadata import WorkspaceError
from .providers import OpenAIProvider, PreparedCompletion, ProviderError, TextDelta
from .workspace import Workspace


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


def _replace_file(path: Path, contents: bytes) -> None:
    _require_direct_path(path.parent)
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(contents)
            stream.close()
            temporary.replace(path)
        finally:
            stream.close()
            temporary.unlink(missing_ok=True)


def _write_result(directory: Path, result: dict) -> None:
    _replace_file(directory / "result.json", (json.dumps(result, indent=2) + "\n").encode("utf-8"))


def _provider_diagnostic(error: ProviderError) -> dict:
    return {
        "message": str(error),
        "http_status": error.http_status,
        "retry_after": error.retry_after,
    }


class DraftGeneration:
    """A backend service bound to one explicitly opened workspace and provider."""

    def __init__(self, root: Path | str, provider: OpenAIProvider) -> None:
        try:
            self._root = Path(root).resolve(strict=True)
        except (OSError, RuntimeError):
            raise GenerationError("The workspace root cannot be resolved.") from None
        if not self._root.is_dir():
            raise GenerationError("The workspace root must be a directory.")
        self._provider = provider
        self._pending: _PendingDraft | None = None

    def prepare(
        self, chapter_id: str, *, model: str,
        instruction: str = "Draft the chapter from its approved outline.",
        target_words: int = 1000, model_profile: str | None = None,
        max_completion_tokens: int = 2048, context_capacity: int | None = None,
        safety_margin: int = 256, retain_prompt: bool = False,
    ) -> dict:
        """Preview offline. A new preview replaces the previous pending approval."""
        with _exclusive_generation():
            _require_direct_path(self._root)
            if type(retain_prompt) is not bool:
                raise GenerationError("Prompt retention requires an explicit Boolean choice.")
            preview = build_context(
                self._root, chapter_id, model=model, instruction=instruction,
                target_words=target_words, model_profile=model_profile,
                max_completion_tokens=max_completion_tokens, safety_margin=safety_margin,
                context_capacity=context_capacity,
            )
            request = self._provider.prepare_completion(**preview["request_preview"])
            input_tokens = estimate_tokens(request.body.decode("utf-8"))
            total_tokens = input_tokens + max_completion_tokens + safety_margin
            budget = preview["budget"]
            budget.update(estimated_input_tokens=input_tokens, estimated_total_tokens=total_tokens)
            if context_capacity is not None and total_tokens > context_capacity:
                if budget["status"] != "exceeded":
                    preview["warnings"].append("The full request estimate exceeds the supplied capacity.")
                budget["status"] = "exceeded"
            self._pending = _PendingDraft(
                uuid4().hex, request, chapter_id, tuple(preview["source_hashes"].items()),
                total_tokens, context_capacity, retain_prompt,
            )
            return preview | {
                "approval_id": self._pending.approval_id,
                "provider_url": request.url,
                "request_preview": request.payload(),
                "retain_prompt": retain_prompt,
            }

    def run(self, approval_id: str) -> dict:
        """Consume an explicitly approved preview, stream synchronously, and return the run result."""
        with closing(self.stream(approval_id)) as events:
            for kind, data in events:
                if kind == "done":
                    return data
        raise GenerationError("The generation ended without a result.")

    def stream(self, approval_id: str) -> Generator[tuple[str, dict], None, None]:
        """Yield run events as durable progress is made. Close to stop a partial run."""
        with _exclusive_generation():
            draft = self._pending
            if draft is None or approval_id != draft.approval_id:
                raise GenerationError("Approve the current draft preview before generating.")
            self._pending = None
            self._verify_sources(draft)
            capacity = self._verify_catalog(draft)
            self._verify_sources(draft)
            try:
                yield from self._save_run(draft, capacity)
            except OSError:
                raise GenerationError("The generation run could not be saved.") from None

    def _verify_sources(self, draft: _PendingDraft) -> None:
        _require_direct_path(self._root)
        try:
            workspace = Workspace(self._root)
            for path, expected in draft.source_hashes:
                if workspace.read(path).sha256 != expected:
                    raise WorkspaceError("A preview source changed.")
        except WorkspaceError:
            raise GenerationError("Workspace sources changed or became invalid. Prepare a new preview.") from None

    def _verify_catalog(self, draft: _PendingDraft) -> int:
        if draft.capacity_limit is not None and draft.estimated_total_tokens > draft.capacity_limit:
            raise GenerationError("The estimated request exceeds the supplied context limit.")
        matches = [model for model in self._provider.list_models()
                   if model.id == draft.request.requested_model]
        if len(matches) != 1 or matches[0].offline is True:
            raise GenerationError("The selected model is unavailable in the provider catalog.")
        capacity = matches[0].context_capacity
        if capacity is None:
            raise GenerationError("The provider catalog does not specify this model's context capacity.")
        if draft.estimated_total_tokens > capacity:
            raise GenerationError("The estimated request exceeds the selected model's context capacity.")
        return capacity

    def _save_run(self, draft: _PendingDraft, capacity: int) -> Generator[tuple[str, dict], None, None]:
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
            "operation": "draft",
            "provider_url": draft.request.url,
            "requested_model": draft.request.requested_model,
            "payload_sha256": sha256(draft.request.body).hexdigest(),
            "source_hashes": dict(draft.source_hashes),
            "estimated_total_tokens": draft.estimated_total_tokens,
            "catalog_context_capacity": capacity,
        }
        if draft.retain_prompt:
            request["payload"] = draft.request.payload()
        result = {
            "schema_version": 1,
            "run_id": run_id,
            "chapter_id": draft.chapter_id,
            "status": "running",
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
        _write_result(directory, result)
        has_text = False
        try:
            with (directory / "request.json").open("x", encoding="utf-8") as stream:
                json.dump(request, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
            with (directory / "candidate.md").open("x", encoding="utf-8", newline="\n") as candidate:
                yield "start", {"run_id": run_id, "chapter_id": draft.chapter_id}
                with closing(self._provider.stream_completion(draft.request)) as events:
                    for event in events:
                        if isinstance(event, TextDelta):
                            candidate.write(event.text)
                            candidate.flush()
                            has_text = has_text or bool(event.text)
                            yield "delta", {"text": event.text}
                        else:
                            result.update(
                                status=event.status,
                                resolved_model=event.resolved_model,
                                finish_reason=event.finish_reason,
                                request_id=event.request_id,
                                inference_request_id=event.inference_request_id,
                                usage=asdict(event.usage) if event.usage is not None else None,
                                error=_provider_diagnostic(event.error) if event.error is not None else None,
                            )
                            break
                    else:
                        raise ProviderError("The stream ended without a terminal result.")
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

    def read_candidate(self, run_id: str) -> dict:
        """Read the status and visible candidate without exposing the retained prompt."""
        directory = self._run_directory(run_id)
        result_path = directory / "result.json"
        _require_direct_path(result_path)
        with result_path.open(encoding="utf-8") as stream:
            result = json.load(stream)
        candidate = directory / "candidate.md"
        if candidate.exists() or candidate.is_symlink():
            _require_direct_path(candidate)
            text = candidate.read_bytes().decode("utf-8")
        else:
            text = ""
        return {"result": result, "candidate": text}

    def accept(self, run_id: str) -> dict:
        """Replace the approved chapter body while preserving its exact front matter."""
        with _exclusive_generation():
            directory = self._run_directory(run_id)
            review = self.read_candidate(run_id)
            result, candidate = review["result"], review["candidate"]
            if result["status"] != "completed" or not candidate.strip():
                raise GenerationError("Only a completed run with draft text can be accepted.")
            request_path = directory / "request.json"
            _require_direct_path(request_path)
            with request_path.open(encoding="utf-8") as stream:
                request = json.load(stream)
            chapter_id = request["chapter_id"]
            if (request["run_id"] != run_id or result["run_id"] != run_id
                    or result["chapter_id"] != chapter_id or request["operation"] != "draft"):
                raise GenerationError("The draft run records do not agree.")
            workspace = Workspace(self._root)
            if workspace.project.sha256 != request["source_hashes"].get(workspace.project.path):
                raise GenerationError("Project metadata changed since the preview. Generate a fresh candidate.")
            chapter = workspace.chapters.get(chapter_id)
            if chapter is None:
                raise GenerationError("The target chapter is no longer in this workspace.")
            if chapter.metadata["status"].strip().casefold() == "locked":
                raise GenerationError("The target chapter is locked.")
            if chapter.sha256 != request["source_hashes"].get(chapter.path):
                raise GenerationError("The manuscript changed since the preview. Generate a fresh candidate.")
            target = workspace.resolve(chapter.path)
            original = target.read_bytes()
            if sha256(original).hexdigest() != chapter.sha256:
                raise GenerationError("The manuscript changed while preparing acceptance.")
            body = chapter.body.encode("utf-8")
            front_matter = original[:-len(body)] if body else original
            if not front_matter.endswith(b"\n"):
                front_matter += b"\r\n" if b"\r\n" in front_matter else b"\n"
            updated = front_matter + candidate.encode("utf-8")
            backup = directory / "previous.md"
            if backup.exists() or backup.is_symlink():
                _require_direct_path(backup)
                if backup.read_bytes() != original:
                    raise GenerationError("The previous manuscript snapshot does not match the draft base.")
            else:
                _replace_file(backup, original)
            if workspace.resolve(chapter.path).read_bytes() != original:
                raise GenerationError("The manuscript changed while preparing acceptance.")
            _replace_file(target, updated)
            return {"run_id": run_id, "chapter_id": chapter_id, "sha256": sha256(updated).hexdigest()}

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
                    _write_result(directory, result)
                    recovered += 1
            return recovered
