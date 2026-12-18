"""Loopback API for configured workspaces and author-approved drafts."""

import json
import os
from collections.abc import Sequence
from hashlib import sha256
from pathlib import Path
from threading import Lock

from anyio import CancelScope, to_thread
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.datastructures import MutableHeaders
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .context import select_chapter_context
from .generation import DraftGeneration, GenerationError
from .metadata import WorkspaceError, manuscript_bytes, parse_markdown, path_list
from .providers import OpenAIProvider, ProviderError
from .venice import VeniceProvider
from .workspace import Workspace, replace_file


class OpenWorkspace(BaseModel):
    model_config = ConfigDict(extra="forbid")
    workspace_id: str


class PreviewDraft(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    chapter_id: str
    model: str
    instruction: str = "Draft the chapter from its approved outline."
    target_words: int = Field(default=1000, gt=0)
    model_profile: str | None = None
    max_completion_tokens: int = Field(default=2048, gt=0)
    context_capacity: int | None = Field(default=None, gt=0)
    safety_margin: int = Field(default=256, ge=0)
    retain_prompt: bool = False


class ApproveDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    approval_id: str


class EditChapter(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    body: str | None = None
    context: list[str] | None = None


def _event(kind: str, data: dict) -> str:
    return f"event: {kind}\ndata: {json.dumps(data)}\n\n"


class _DraftResponse(StreamingResponse):
    def __init__(self, service: DraftGeneration, approval_id: str, release):
        self._events = service.stream(approval_id)
        self._release = release
        super().__init__(self._stream_events(), media_type="text/event-stream")

    async def _stream_events(self):
        try:
            while (event := await to_thread.run_sync(next, self._events, None)) is not None:
                yield _event(*event)
        except (GenerationError, WorkspaceError, ProviderError) as error:
            yield _event("error", {"message": str(error)})
        finally:
            await self._close()

    async def _close(self):
        release, self._release = self._release, None
        if release is not None:
            try:
                with CancelScope(shield=True):
                    await to_thread.run_sync(self._events.close)
            finally:
                release()

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            await self._close()


class _PrivateResponses:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        async def send_private(message):
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["Cache-Control"] = "no-store"
            await send(message)

        await self.app(scope, receive, send_private)


def _validate_local_request(request: Request) -> None:
    origin = request.headers.get("origin")
    if origin is not None and origin != f"{request.url.scheme}://{request.url.netloc}":
        raise HTTPException(403, "Cross-origin requests are forbidden.")
    if request.method in {"POST", "PUT"}:
        media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
        if media_type != "application/json":
            raise HTTPException(415, f"{request.method} requests require application/json.")


def create_app(
    roots: Sequence[Path | str] | None = None,
    *, provider: OpenAIProvider | None = None,
) -> FastAPI:
    """Create the local API. Only startup-configured roots can become active."""
    if roots is None:
        roots = [path for path in os.environ.get("NOVELA_WORKSPACES", "").split(os.pathsep) if path]
    configured = dict.fromkeys(Path(path).resolve(strict=True) for path in roots)
    workspaces = {str(index): path for index, path in enumerate(configured, start=1)}
    provider = provider if provider is not None else VeniceProvider()
    guard = Lock()
    active_id: str | None = None
    active_service: DraftGeneration | None = None
    busy = False

    app = FastAPI(
        title="Novela", dependencies=[Depends(_validate_local_request)],
        docs_url=None, redoc_url=None, openapi_url=None,
    )
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"], www_redirect=False)
    app.add_middleware(_PrivateResponses)

    @app.exception_handler(WorkspaceError)
    async def invalid_workspace(_request, error):
        return JSONResponse({"detail": str(error)}, status_code=422)

    @app.exception_handler(GenerationError)
    async def invalid_generation(_request, error):
        return JSONResponse({"detail": str(error)}, status_code=409)

    @app.exception_handler(ProviderError)
    async def provider_failed(_request, error):
        return JSONResponse({"detail": str(error)}, status_code=502)

    @app.exception_handler(OSError)
    async def storage_failed(_request, _error):
        return JSONResponse({"detail": "Novela could not access local workspace storage."}, status_code=500)

    def require_active(request: Request) -> tuple[Path, DraftGeneration]:
        if active_id is None or active_service is None:
            raise HTTPException(409, "Open a configured workspace first.")
        expected = request.headers.get("x-novela-workspace")
        if expected is not None and expected != active_id:
            raise HTTPException(409, "The active workspace changed. Reopen your workspace.")
        return workspaces[active_id], active_service

    def require_idle() -> None:
        if busy:
            raise HTTPException(409, "A generation is active.")

    def release() -> None:
        nonlocal busy
        with guard:
            busy = False

    def load_workspace(root: Path) -> Workspace:
        if root.resolve() != root:
            raise WorkspaceError("The configured workspace root was redirected.")
        return Workspace(root)

    @app.get("/api/workspaces")
    def list_workspaces():
        with guard:
            return {
                "active_workspace_id": active_id,
                "workspaces": [{"id": key, "name": path.name} for key, path in workspaces.items()],
            }

    @app.post("/api/workspaces")
    def open_workspace(selection: OpenWorkspace):
        nonlocal active_id, active_service
        with guard:
            require_idle()
            root = workspaces.get(selection.workspace_id)
            if root is None:
                raise HTTPException(404, "Workspace is not configured.")
            project = load_workspace(root)
            if selection.workspace_id != active_id:
                service = DraftGeneration(root, provider)
                service.recover_interrupted()
                active_id, active_service = selection.workspace_id, service
            return {"workspace_id": active_id, "title": project.project.metadata["title"]}

    @app.get("/api/project")
    def get_project(request: Request):
        with guard:
            root, _ = require_active(request)
            workspace = load_workspace(root)
            return {
                "workspace_id": active_id,
                "id": workspace.project.metadata["id"],
                "title": workspace.project.metadata["title"],
                "chapters": [
                    {key: chapter.metadata[key] for key in ("id", "title", "status", "canon_status")}
                    for chapter in workspace.chapters.values()
                ],
            }

    @app.get("/api/chapters/{chapter_id}")
    def get_chapter(chapter_id: str, request: Request):
        with guard:
            root, _ = require_active(request)
            workspace = load_workspace(root)
            chapter = workspace.chapters.get(chapter_id)
            if chapter is None:
                raise HTTPException(404, "Chapter not found.")
            outline = workspace.read(f"chapters/{chapter_id}/outline.md")
            return {"manuscript": chapter, "outline": outline}

    @app.put("/api/chapters/{chapter_id}")
    def save_chapter(chapter_id: str, edit: EditChapter, request: Request):
        with guard:
            root, _ = require_active(request)
            require_idle()
            if request.headers.get("x-novela-workspace") is None:
                raise HTTPException(409, "A workspace ID is required to save a chapter.")
            workspace = load_workspace(root)
            chapter = workspace.chapters.get(chapter_id)
            if chapter is None:
                raise HTTPException(404, "Chapter not found.")
            if chapter.metadata["status"].strip().casefold() == "locked":
                raise HTTPException(409, "The chapter is locked.")
            stale = "The manuscript changed. Reload the chapter before saving."
            if edit.sha256 != chapter.sha256:
                raise HTTPException(409, stale)
            if edit.context is not None and edit.context != path_list(chapter, "context", required=True):
                select_chapter_context(workspace, chapter_id, edit.context)
            target = workspace.resolve(chapter.path)
            original = target.read_bytes()
            if sha256(original).hexdigest() != edit.sha256:
                raise HTTPException(409, stale)
            body = chapter.body if edit.body is None else edit.body
            updated = manuscript_bytes(original, chapter, body, edit.context)
            saved = parse_markdown(updated.decode("utf-8"), chapter.path)
            if updated != original:
                if workspace.resolve(chapter.path).read_bytes() != original:
                    raise HTTPException(409, stale)
                replace_file(target, updated)
            return {"manuscript": saved, "outline": workspace.read(f"chapters/{chapter_id}/outline.md")}

    @app.post("/api/models/refresh")
    def refresh_models(request: Request):
        with guard:
            require_active(request)
            require_idle()
            return {"models": [
                {"id": model.id, "context_capacity": model.context_capacity, "offline": model.offline}
                for model in provider.list_models()
            ]}

    @app.post("/api/context/preview")
    def preview_draft(options: PreviewDraft, request: Request):
        with guard:
            _, service = require_active(request)
            require_idle()
            return service.prepare(**options.model_dump())

    @app.post("/api/generations")
    def generate(approval: ApproveDraft, request: Request):
        nonlocal busy
        with guard:
            _, service = require_active(request)
            require_idle()
            response = _DraftResponse(service, approval.approval_id, release)
            busy = True
            return response

    @app.get("/api/generations/{run_id}")
    def get_generation(run_id: str, request: Request):
        with guard:
            _, service = require_active(request)
            try:
                return service.read_candidate(run_id)
            except FileNotFoundError:
                raise HTTPException(404, "Run not found.") from None

    @app.post("/api/generations/{run_id}/accept")
    def accept_generation(run_id: str, request: Request):
        with guard:
            _, service = require_active(request)
            require_idle()
            try:
                return service.accept(run_id)
            except FileNotFoundError:
                raise HTTPException(404, "Run not found.") from None

    return app
