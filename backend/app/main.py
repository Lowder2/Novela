"""Loopback API for configured workspaces and author-approved drafts."""

import json
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import asdict, replace
from hashlib import sha256
from pathlib import Path
from threading import Event, Lock
from typing import Literal

from anyio import CancelScope, to_thread
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.exception_handlers import request_validation_exception_handler
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from starlette.datastructures import MutableHeaders
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.staticfiles import StaticFiles

from .author_tools import MAX_SOURCE_LENGTH, ImportSplit, ParagraphRhythm, import_digest, paragraph_report, split_manuscript
from .bible import (
    Category, check_availability, check_title, create_entry, describe_entry, duplicate_entries, read_entry, remove_entry,
    update_entry,
)
from . import bible_import, bible_migration, migration_review, workspace_trash
from .character_analysis import ApplyObservations, TextAnalysis, VisualAnalysis
from .character_images import MAX_ATTACHMENTS, MAX_ENCODED_IMAGE, attach_image, image_bytes, list_images, remove_image
from .providers import reasoning_effort_options, vision_image_limit
from .character_profiles import EditProfile, ProfileChoice, mapping_suggestions, profile_details, read_profile, save_profile
from .chapter_records import (
    CharacterFactApproval, RecordLoreDraft, approve_character_facts, body_digest, chapter_profile_review, chapter_record,
    dismiss_profile_proposal, dismiss_proposal, edit_summary,
    lore_draft_source, prose_word_count, summary_path,
)
from .continuity import ExcerptChoice, SaveDetail, dismiss_detail, save_detail, suggestions
from .context import _timeline_boundary, character_context, estimate_tokens, previous_chapter_id, select_chapter_context, suggest_bible_context
from .generation import DraftGeneration, GenerationError, _exclusive_generation
from .editorial import ReviewDecision, ReviewOptions, RevisionOptions
from .metadata import Document, WorkspaceError, edit_markdown, new_markdown, parse_markdown, path_list
from .providers import ModelInfo, OpenAIProvider, ProviderError
from .settings import MAX_COMPLETION_SETTING, REPO_ROOT, WORKSPACE_HOME, CompletionLimits, LocalSettings, validate_workspace_home
from .venice import VeniceProvider
from .workspace import DraftMode, Workspace, create_workspace, replace_file


class OpenWorkspace(BaseModel):
    model_config = ConfigDict(extra="forbid")
    workspace_id: str


class TrashWorkspace(OpenWorkspace):
    confirmation: str
    project_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class SaveSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    workspace_home: str = Field(max_length=4096)
    venice_api_key: SecretStr | None = Field(default=None, max_length=2048)
    completion_limits_enabled: bool | None = None
    default_completion_tokens: int | None = Field(default=None, ge=1, le=MAX_COMPLETION_SETTING)


class PreviewDraft(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    chapter_id: str | None = None
    new_chapter_position: int | None = Field(default=None, ge=0)
    writing_action: Literal["draft_empty", "redraft"] | None = None
    model: str
    instruction: str | None = None
    target_words: int = Field(default=1000, gt=0)
    model_profile: str | None = None
    max_completion_tokens: int | None = Field(default=None, gt=0)
    context_capacity: int | None = Field(default=None, gt=0)
    safety_margin: int = Field(default=256, ge=0)
    retain_prompt: bool = False
    operation: Literal["draft", "continue", "revise"] = "draft"
    draft_mode: DraftMode | None = None
    selection: list[int] | None = Field(default=None, min_length=2, max_length=2)
    manuscript_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    context_paths: list[str] | None = None
    profiles: list[ProfileChoice] = Field(default_factory=list, max_length=20)
    context_hashes: dict[str, str] | None = None
    project_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    continuity: list[ExcerptChoice] = Field(default_factory=list, max_length=20)


class ApproveDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    approval_id: str


class EditChapter(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    body: str | None = None
    context: list[str] | None = None
    title: str | None = Field(default=None, min_length=1, max_length=240)
    canon_status: Literal["canonical", "noncanonical"] | None = None
    status: Literal["draft", "locked"] | None = None


class RemoveChapter(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    project_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    manuscript_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class RemoveBibleEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    path: str
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    project_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class WorkspaceTitle(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    title: str = Field(min_length=1, max_length=240)


class InsertChapter(WorkspaceTitle):
    project_sha256: str
    position: int = Field(ge=0)
    opening_notes: str = ""


class ImportSource(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    source: str = Field(min_length=1, max_length=MAX_SOURCE_LENGTH)
    split: ImportSplit


class CommitImport(ImportSource):
    project_sha256: str
    preview_sha256: str
    position: int = Field(ge=0)
    selected: list[int] = Field(min_length=1)


class SaveParagraphRhythm(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    project_sha256: str
    preference: ParagraphRhythm


class CheckParagraphRhythm(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    body: str = Field(max_length=MAX_SOURCE_LENGTH)


class ProjectOrder(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    project_sha256: str
    order: list[str]


class SharedDirectives(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    project_sha256: str
    paths: list[str]


class PreviousSummaryPreference(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    project_sha256: str
    enabled: bool


class ContextReview(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    project_sha256: str
    chapter_id: str


class ContextSuggestions(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    instruction: str
    summaries: list[str]


class CreateDocument(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    path: str = Field(min_length=1, max_length=240)


class CreateBibleEntry(WorkspaceTitle):
    category: Category
    body: str
    aliases: list[str] = Field(default_factory=list)
    available_after: str | None = None
    confirmed_duplicates: list[str] = Field(default_factory=list)
    record_suggestion: RecordLoreDraft | None = None


class EditBibleEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    title: str | None = Field(default=None, max_length=240)
    body: str | None = None
    aliases: list[str] | None = None
    status: Literal["draft", "canon"] | None = None
    available_after: str | None = None


class AttachCharacterImage(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    path: str
    name: str = Field(min_length=1, max_length=240)
    label: str = Field(default="", max_length=120)
    encoded: str = Field(min_length=1, max_length=MAX_ENCODED_IMAGE, repr=False)


class RemoveCharacterImage(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    path: str
    image_id: str


class PreviewChapterRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    source_body_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    model: str
    regenerate: bool = False
    propose_continuity: bool = False
    excluded_bible_paths: list[str] = Field(default_factory=list)


class EditChapterRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    body: str
    confirm_body_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


class DismissContinuity(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class EditOutline(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    sha256: str | None = Field(pattern=r"^[a-f0-9]{64}$")
    body: str
    status: Literal["planned", "approved"]
    scene_outcome: str
    fixed_facts: list[str]


class EditDocument(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    markdown: str


def _event(kind: str, data: dict) -> str:
    return f"event: {kind}\ndata: {json.dumps(data)}\n\n"


class _DraftResponse(StreamingResponse):
    def __init__(self, stream, approval_id: str, release):
        self.cancelled = Event()
        self.run_id: str | None = None
        self._events = stream(approval_id, self.cancelled)
        self._release = release
        super().__init__(self._stream_events(), media_type="text/event-stream")

    async def _stream_events(self):
        try:
            while (event := await to_thread.run_sync(next, self._events, None)) is not None:
                if event[0] == "start":
                    self.run_id = event[1]["run_id"]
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


def provider_from_environment(environment: Mapping[str, str] = os.environ) -> OpenAIProvider:
    url = environment.get("NOVELA_PROVIDER_URL")
    if not url:
        return VeniceProvider(environment=environment)
    model = environment.get("NOVELA_PROVIDER_MODEL", "")
    capacity = environment.get("NOVELA_PROVIDER_CONTEXT_TOKENS", "")
    if not model or any(char.isspace() for char in model) or not re.fullmatch(r"[1-9][0-9]{0,9}", capacity):
        raise ProviderError("Configure an exact custom model ID and a positive context capacity.")
    key_env = environment.get("NOVELA_PROVIDER_KEY_ENV") or None
    if key_env and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key_env):
        raise ProviderError("Configure the custom API key by environment variable name.")
    if key_env is None and not url.startswith(("http://127.0.0.1", "http://localhost", "http://[::1]")):
        raise ProviderError("Configure an API key environment variable for remote providers.")
    if key_env is None and not re.match(r"^http://(?:127\.0\.0\.1|localhost|\[::1\])(?=[:/]|$)", url):
        raise ProviderError("Keyless custom providers must use a loopback HTTP endpoint.")
    token_field = environment.get("NOVELA_PROVIDER_TOKEN_FIELD") or "max_completion_tokens"
    if token_field not in {"max_tokens", "max_completion_tokens"}:
        raise ProviderError("Configure max_tokens or max_completion_tokens for the custom provider.")
    return OpenAIProvider(
        url, api_key_env=key_env, manual_model=ModelInfo(model, int(capacity)),
        request_usage=environment.get("NOVELA_PROVIDER_STREAM_USAGE") == "true", completion_token_field=token_field,
        environment=environment,
    )


def create_app(
    roots: Sequence[Path | str] | None = None,
    *, provider: OpenAIProvider | None = None, workspace_home: Path | str | None = None,
    settings_dir: Path | None = None,
) -> FastAPI:
    """Create the local API for explicitly configured and app-created workspaces."""
    if settings_dir is None and roots is None:
        settings_dir = REPO_ROOT
    settings = LocalSettings(settings_dir.resolve()) if settings_dir is not None else None
    environment = settings.environment if settings else os.environ
    if roots is None:
        roots = [path for path in environment.get("NOVELA_WORKSPACES", "").split(os.pathsep) if path]
    configured = dict.fromkeys(Path(path).resolve() for path in roots)
    explicit_workspaces = {str(index): path for index, path in enumerate(configured, start=1)
                           if not workspace_trash.is_trash_path(path)}
    workspace_home = workspace_home or environment.get(WORKSPACE_HOME) or (settings.default_home if settings else None)
    home = Path(workspace_home).expanduser().absolute() if workspace_home else None
    provider = provider if provider is not None else provider_from_environment(environment)
    guard = Lock()
    active_id: str | None = None
    active_service: DraftGeneration | None = None
    active_response: _DraftResponse | None = None

    def completion_limits() -> CompletionLimits:
        return settings.completion_limits if settings else CompletionLimits()

    def generation_for(root: Path) -> DraftGeneration:
        return DraftGeneration(root, provider, completion_limits())

    def discover(folder: Path | None) -> tuple[dict[str, Path], dict[str, str]]:
        available = dict(explicit_workspaces)
        names = {}
        if folder is not None and validate_workspace_home(str(folder)).is_dir():
            for root in sorted(folder.iterdir()):
                if (workspace_trash.MANAGED_ID.fullmatch(root.name) and root.is_dir()
                        and root.resolve() == root and root not in configured and (root / "project.md").is_file()):
                    available[root.name] = root
                    try:
                        names[root.name] = Workspace(root).project.metadata["title"]
                    except (OSError, WorkspaceError):
                        pass
        return available, names

    try:
        workspaces, workspace_names = discover(home)
    except (OSError, RuntimeError, WorkspaceError):
        workspaces, workspace_names = dict(explicit_workspaces), {}

    app = FastAPI(
        title="Novela", dependencies=[Depends(_validate_local_request)],
        docs_url=None, redoc_url=None, openapi_url=None,
    )
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"], www_redirect=False)
    app.add_middleware(_PrivateResponses)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, error: RequestValidationError):
        if request.url.path == "/api/settings":
            return JSONResponse({"detail": "Check the workspace folder, Venice API key, and default completion ceiling."},
                                status_code=422)
        if request.url.path.startswith(("/api/character-images", "/api/character-analysis", "/api/bible-import")):
            return JSONResponse({"detail": [{"loc": item["loc"], "msg": item["msg"]} for item in error.errors()]},
                                status_code=422)
        return await request_validation_exception_handler(request, error)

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

    def writable_workspace(request: Request, project_sha256: str | None = None) -> Workspace:
        root, _ = require_active(request)
        require_idle()
        if request.headers.get("x-novela-workspace") is None:
            raise HTTPException(409, "A workspace ID is required to save changes.")
        workspace = load_workspace(root)
        if project_sha256 is not None and workspace.project.sha256 != project_sha256:
            raise HTTPException(409, "Project metadata changed. Reload the workspace.")
        return workspace

    def require_idle() -> None:
        if active_response is not None:
            raise HTTPException(409, "A generation is active.")

    def release() -> None:
        nonlocal active_response
        with guard:
            active_response = None

    def load_workspace(root: Path) -> Workspace:
        if root.resolve() != root:
            raise WorkspaceError("The configured workspace root was redirected.")
        return Workspace(root)

    def workspace_listing() -> dict:
        available = {}
        for key, path in workspaces.items():
            try:
                if path.is_dir():
                    available[key] = path
            except OSError:
                continue
        recent = None
        if settings and settings.last_workspace:
            recent = next((key for key, path in available.items()
                           if settings.workspace_key(path) == settings.last_workspace), None)
        return {
            "active_workspace_id": active_id if active_id in available else None,
            "last_workspace_id": recent,
            "can_create": home is not None and not workspace_trash.is_trash_path(home),
            "workspaces": [{"id": key, "name": workspace_names.get(key, path.name)} for key, path in available.items()],
            **asdict(completion_limits()),
        }

    @app.get("/api/workspaces")
    def list_workspaces():
        with guard:
            return workspace_listing()

    def managed_home() -> Path:
        if home is None:
            raise WorkspaceError("Configure a workspace folder to use Workspace Trash.")
        return validate_workspace_home(str(home))

    def protect_paths(*paths: Path) -> None:
        for path in paths:
            if any(path.is_relative_to(root) or root.is_relative_to(path) for root in (REPO_ROOT, *configured)):
                raise WorkspaceError("This operation would affect an explicitly configured workspace or Novela application files.")

    def managed_root(identifier: str) -> Path:
        root = workspaces.get(identifier)
        if root is None:
            raise HTTPException(404, "Workspace is not configured.")
        if identifier in explicit_workspaces:
            raise WorkspaceError("Explicitly configured workspaces cannot be moved to Trash.")
        folder = managed_home()
        if not workspace_trash.MANAGED_ID.fullmatch(identifier) or root != folder / identifier:
            raise WorkspaceError("This workspace is outside the managed workspace folder.")
        protect_paths(root, folder / workspace_trash.TRASH_NAME)
        return root

    @app.get("/api/workspaces/manage")
    def manage_workspaces():
        with guard:
            rows = []
            for item in workspace_listing()["workspaces"]:
                identifier = item["id"]
                try:
                    if identifier in explicit_workspaces:
                        title = load_workspace(workspaces[identifier]).project.metadata["title"]
                        item = {**item, "name": title}
                    root = managed_root(identifier)
                    project = workspace_trash.managed_project(root, identifier).project
                except (OSError, WorkspaceError, RuntimeError) as exc:
                    reason = str(exc) if isinstance(exc, WorkspaceError) else "The workspace could not be verified."
                    rows.append({**item, "delete_unavailable": reason})
                else:
                    rows.append({"id": identifier, "name": project.metadata["title"], "path": str(root),
                                 "project_sha256": project.sha256})
            deleted = []
            trash_error = None
            if home is not None:
                try:
                    folder = managed_home()
                    protect_paths(folder / workspace_trash.TRASH_NAME)
                    trash = workspace_trash.trash_directory(folder)
                    for root in sorted(trash.iterdir()):
                        if workspace_trash.MANAGED_ID.fullmatch(root.name):
                            try:
                                name = workspace_trash.managed_project(root, root.name).project.metadata["title"]
                            except (OSError, WorkspaceError, RuntimeError):
                                name = root.name
                            deleted.append({"id": root.name, "name": name, "path": str(folder / root.name)})
                except FileNotFoundError:
                    pass
                except (OSError, WorkspaceError, RuntimeError) as exc:
                    trash_error = str(exc) if isinstance(exc, WorkspaceError) else "Workspace Trash could not be read."
            return {"workspaces": rows, "recently_deleted": deleted, "trash_error": trash_error}

    def check_trash_confirmation(root: Path, options: TrashWorkspace) -> None:
        project = workspace_trash.managed_project(root, options.workspace_id).project
        if options.project_sha256 != project.sha256:
            raise HTTPException(409, "Project metadata changed. Reopen the workspace management dialog.")
        if options.confirmation != project.metadata["title"]:
            raise WorkspaceError("Type the exact workspace title to move it to Trash.")

    @app.post("/api/workspaces/trash")
    def trash_workspace(options: TrashWorkspace):
        nonlocal active_id, active_service
        with guard, _exclusive_generation():
            require_idle()
            root = managed_root(options.workspace_id)
            try:
                original = workspace_trash.direct_directory(root)
                check_trash_confirmation(root, options)
                workspace_trash.check_tree(root, original.st_dev)
                trash = workspace_trash.trash_directory(root.parent, create=True)
                check_trash_confirmation(root, options)
                workspace_trash.move_directory(root, trash / root.name, original)
            except FileExistsError:
                raise HTTPException(409, "A folder already occupies this workspace's location in Trash.") from None
            except (OSError, RuntimeError):
                raise HTTPException(409, "Could not move the workspace to Trash. Its original folder was left in place.") from None
            del workspaces[options.workspace_id]
            workspace_names.pop(options.workspace_id, None)
            if options.workspace_id == active_id:
                active_id, active_service = None, None
            if settings:
                try:
                    settings.forget(root)
                except (OSError, WorkspaceError):
                    # A trashed folder cannot reopen. Restoration retries this before making it discoverable.
                    pass
            return workspace_listing()

    @app.post("/api/workspaces/restore")
    def restore_workspace(selection: OpenWorkspace):
        with guard, _exclusive_generation():
            require_idle()
            identifier = selection.workspace_id
            if not workspace_trash.MANAGED_ID.fullmatch(identifier):
                raise HTTPException(404, "Workspace is not in Trash.")
            folder = managed_home()
            destination = folder / identifier
            protect_paths(destination, folder / workspace_trash.TRASH_NAME)
            if identifier in workspaces:
                raise HTTPException(409, "A workspace already occupies the original location.")
            try:
                root = workspace_trash.trash_directory(folder) / identifier
                original = workspace_trash.direct_directory(root)
                workspace_trash.check_tree(root, original.st_dev)
                project = workspace_trash.managed_project(root, identifier).project
                if settings:
                    try:
                        settings.forget(destination)
                    except (OSError, WorkspaceError):
                        raise HTTPException(409, "Could not clear the last-workspace preference. The workspace remains in Trash.") from None
                workspace_trash.move_directory(root, destination, original)
            except FileNotFoundError:
                raise HTTPException(404, "The workspace or its Trash folder could not be found.") from None
            except FileExistsError:
                raise HTTPException(409, "A folder or file already occupies the original location.") from None
            except (OSError, RuntimeError):
                raise HTTPException(409, "Could not restore the workspace. It remains in Trash.") from None
            workspaces[identifier] = destination
            workspace_names[identifier] = project.metadata["title"]
            return workspace_listing()

    def require_settings() -> LocalSettings:
        if settings is None:
            raise HTTPException(409, "This Novela server does not use a local .env file.")
        return settings

    @app.get("/api/settings")
    def get_settings():
        with guard:
            return require_settings().describe(home)

    @app.put("/api/settings")
    def save_settings(options: SaveSettings):
        nonlocal home, workspaces, workspace_names, active_id, active_service
        with guard:
            require_idle()
            local_settings = require_settings()
            folder = validate_workspace_home(options.workspace_home.strip())
            key = options.venice_api_key.get_secret_value() if options.venice_api_key is not None else None
            changes = options.model_dump(exclude={"workspace_home", "venice_api_key"}, exclude_none=True)
            limits = replace(local_settings.completion_limits, **changes) if changes else None
            try:
                available, names = discover(folder) if folder != home else (workspaces, workspace_names)
                local_settings.save(folder, key, limits)
            except (OSError, UnicodeError):
                raise HTTPException(422, "Could not read the workspace folder or save the local .env file.") from None
            if active_id is not None:
                if available.get(active_id) != workspaces[active_id] or not workspaces[active_id].is_dir():
                    active_id, active_service = None, None
                elif key is not None:
                    active_service = generation_for(workspaces[active_id])
                elif active_service is not None:
                    active_service.configure_completion_limits(local_settings.completion_limits)
            home, workspaces, workspace_names = folder, available, names
            return workspace_listing()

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
                service = generation_for(root)
                service.recover_interrupted()
                active_id, active_service = selection.workspace_id, service
            if settings:
                settings.remember(root)
            return {"workspace_id": active_id, "title": project.project.metadata["title"]}

    @app.post("/api/workspaces/create", status_code=201)
    def create_new_workspace(options: WorkspaceTitle):
        nonlocal active_id, active_service
        with guard:
            require_idle()
            if home is None:
                raise HTTPException(409, "Configure NOVELA_WORKSPACE_HOME to create workspaces.")
            folder = managed_home()
            folder.mkdir(parents=True, exist_ok=True)
            root = create_workspace(folder, options.title)
            active_service = generation_for(root)
            workspaces[root.name] = root
            workspace_names[root.name] = options.title.strip()
            active_id = root.name
            if settings:
                settings.remember(root)
            return {"workspace_id": active_id}

    @app.get("/api/project")
    def get_project(request: Request):
        with guard:
            root, _ = require_active(request)
            workspace = load_workspace(root)
            return {
                "workspace_id": active_id,
                "id": workspace.project.metadata["id"],
                "title": workspace.project.metadata["title"],
                "sha256": workspace.project.sha256,
                "shared_directives": path_list(workspace.project, "shared_directives"),
                "draft_mode": workspace.draft_mode,
                "use_previous_chapter_summary": workspace.use_previous_summary,
                "context_review_chapters": workspace.context_review,
                "paragraph_rhythm": workspace.paragraph_rhythm,
                "chapters": [
                    {key: chapter.metadata[key] for key in ("id", "title", "status", "canon_status")}
                    for chapter in workspace.chapters.values()
                ],
            }

    @app.post("/api/chapters", status_code=201)
    def insert_chapter(options: InsertChapter, request: Request):
        with guard:
            workspace = writable_workspace(request, options.project_sha256)
            return {"chapter_id": workspace.insert_chapter(options.title, options.position, options.opening_notes)}

    @app.post("/api/chapters/import/preview")
    def preview_import(options: ImportSource, request: Request):
        with guard:
            require_active(request)
        parts = split_manuscript(options.source, options.split)
        return {
            "preview_sha256": import_digest(options.source, options.split),
            "chapters": [
                {"index": index, "title": part.title, "line": part.line,
                 "word_count": prose_word_count(part.body), "excerpt": part.body.strip()[:300]}
                for index, part in enumerate(parts)
            ],
        }

    @app.post("/api/chapters/import", status_code=201)
    def commit_import(options: CommitImport, request: Request):
        with guard:
            workspace = writable_workspace(request, options.project_sha256)
            if options.preview_sha256 != import_digest(options.source, options.split):
                raise HTTPException(409, "The source or split rules changed. Preview the import again.")
            parts = split_manuscript(options.source, options.split)
            selected = sorted(set(options.selected))
            if len(selected) != len(options.selected) or selected[0] < 0 or selected[-1] >= len(parts):
                raise WorkspaceError("Choose distinct chapters from the import preview.")
            return {"chapter_ids": workspace.import_chapters([parts[index] for index in selected], options.position)}

    @app.put("/api/project/paragraph-rhythm")
    def save_paragraph_rhythm(options: SaveParagraphRhythm, request: Request):
        with guard:
            workspace = writable_workspace(request, options.project_sha256)
            if workspace.paragraph_rhythm != options.preference:
                workspace.update_project({"paragraph_rhythm": options.preference.model_dump()})
            return options.preference

    @app.post("/api/chapters/style-check")
    def check_paragraph_rhythm(options: CheckParagraphRhythm, request: Request):
        with guard:
            root, _ = require_active(request)
            preference = load_workspace(root).paragraph_rhythm
        if not preference.enabled:
            raise HTTPException(409, "Enable paragraph rhythm checks in Author preferences first.")
        return paragraph_report(options.body, preference)

    @app.put("/api/project/order")
    def save_order(options: ProjectOrder, request: Request):
        with guard:
            workspace = writable_workspace(request, options.project_sha256)
            workspace.save_order(options.order)
            return {"order": options.order}

    @app.put("/api/project/previous-summary")
    def save_previous_summary_preference(options: PreviousSummaryPreference, request: Request):
        with guard:
            workspace = writable_workspace(request, options.project_sha256)
            if workspace.use_previous_summary != options.enabled:
                workspace.update_project({"use_previous_chapter_summary": options.enabled})
            return {"enabled": options.enabled}

    @app.put("/api/project/context-review")
    def dismiss_context_review(options: ContextReview, request: Request):
        with guard:
            workspace = writable_workspace(request, options.project_sha256)
            if options.chapter_id not in workspace.chapters:
                raise HTTPException(404, "Chapter not found.")
            remaining = [chapter for chapter in workspace.context_review if chapter != options.chapter_id]
            if remaining != workspace.context_review:
                workspace.update_project({"context_review_chapters": remaining})
            return {"chapters": remaining}

    @app.put("/api/project/directives")
    def save_directives(options: SharedDirectives, request: Request):
        with guard:
            workspace = writable_workspace(request, options.project_sha256)
            paths = list(dict.fromkeys(options.paths))
            for path in paths:
                if not path.startswith("directives/") or workspace.read(path).metadata.get("status") != "approved":
                    raise WorkspaceError("Select approved Markdown files from directives/.")
            workspace.update_project({"shared_directives": paths})
            return {"paths": paths}

    def chapter_payload(workspace: Workspace, chapter_id: str, manuscript: Document) -> dict:
        payload = {"manuscript": manuscript, "source_body_sha256": body_digest(manuscript.body),
                   "word_count": prose_word_count(manuscript.body)}
        try:
            return payload | {"outline": workspace.read_outline(chapter_id)}
        except WorkspaceError as error:
            return payload | {"outline": None, "outline_issue": str(error)}

    @app.get("/api/chapters/{chapter_id}")
    def get_chapter(chapter_id: str, request: Request):
        with guard:
            root, _ = require_active(request)
            workspace = load_workspace(root)
            chapter = workspace.chapters.get(chapter_id)
            if chapter is None:
                raise HTTPException(404, "Chapter not found.")
            return chapter_payload(workspace, chapter_id, chapter)

    @app.post("/api/chapters/{chapter_id}/remove")
    def remove_chapter(chapter_id: str, options: RemoveChapter, request: Request):
        nonlocal active_service
        with guard:
            workspace = writable_workspace(request, options.project_sha256)
            chapter = workspace.chapters.get(chapter_id)
            if chapter is None:
                raise HTTPException(404, "Chapter not found.")
            if chapter.sha256 != options.manuscript_sha256:
                raise HTTPException(409, "The manuscript changed. Reload the chapter before deleting.")
            next_id = workspace.remove_chapter(chapter_id)
            # Discard pending approvals that could still target the removed chapter.
            active_service = generation_for(workspace.root)
            return {"chapter_id": next_id}

    @app.put("/api/chapters/{chapter_id}")
    def save_chapter(chapter_id: str, edit: EditChapter, request: Request):
        with guard:
            workspace = writable_workspace(request)
            chapter = workspace.chapters.get(chapter_id)
            if chapter is None:
                raise HTTPException(404, "Chapter not found.")
            changes = {key: value for key in ("status", "title", "canon_status")
                       if (value := getattr(edit, key)) is not None and value != chapter.metadata[key]}
            if chapter.metadata["status"].strip().casefold() == "locked":
                if changes != {"status": "draft"} or edit.body is not None or edit.context is not None:
                    raise HTTPException(409, "The chapter is locked. Unlock it before editing.")
            if edit.title is not None and not edit.title.strip():
                raise WorkspaceError("Provide a chapter title.")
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
            if edit.context is not None and edit.context != path_list(chapter, "context", required=True):
                changes["context"] = edit.context
            updated = edit_markdown(original, chapter, body, changes)
            saved = parse_markdown(updated.decode("utf-8"), chapter.path)
            if updated != original:
                if workspace.resolve(chapter.path).read_bytes() != original:
                    raise HTTPException(409, stale)
                revisions = target.parent / ".novela-revisions"
                revisions.mkdir(exist_ok=True)
                if revisions.resolve(strict=True) != revisions:
                    raise WorkspaceError("The manuscript revision directory was redirected.")
                snapshot = revisions / (chapter.sha256 + ".md")
                if snapshot.exists() or snapshot.is_symlink():
                    if snapshot.resolve(strict=True) != snapshot or snapshot.read_bytes() != original:
                        raise WorkspaceError("The existing manuscript snapshot does not match.")
                else:
                    replace_file(snapshot, original)
                replace_file(target, updated)
            return chapter_payload(workspace, chapter_id, saved)

    @app.get("/api/chapters/{chapter_id}/record")
    def get_chapter_record(chapter_id: str, request: Request):
        with guard:
            root, _ = require_active(request)
            workspace = load_workspace(root)
            if chapter_id not in workspace.chapters:
                raise HTTPException(404, "Chapter not found.")
            return chapter_record(workspace, chapter_id)

    @app.put("/api/chapters/{chapter_id}/record")
    def save_chapter_record(chapter_id: str, edit: EditChapterRecord, request: Request):
        with guard:
            workspace = writable_workspace(request)
            if chapter_id not in workspace.chapters:
                raise HTTPException(404, "Chapter not found.")
            if not edit_summary(workspace, chapter_id, edit.sha256, edit.body, edit.confirm_body_sha256):
                raise HTTPException(409, "The chapter summary changed. Reopen it before saving.")
            return chapter_record(load_workspace(workspace.root), chapter_id)

    @app.post("/api/chapters/{chapter_id}/record/characters")
    def save_record_character(chapter_id: str, approval: CharacterFactApproval, request: Request):
        with guard:
            workspace = writable_workspace(request)
            if chapter_id != approval.chapter_id:
                raise HTTPException(422, "The character facts belong to another chapter.")
            entry = approve_character_facts(workspace, approval)
            return {"entry": entry, "record": chapter_record(load_workspace(workspace.root), chapter_id)}

    @app.post("/api/chapters/{chapter_id}/record/preview")
    def preview_chapter_record(chapter_id: str, options: PreviewChapterRecord, request: Request):
        with guard:
            _, service = require_active(request)
            require_idle()
            return service.prepare_chapter_record(chapter_id, **options.model_dump())

    def context_destination(
        root: Path, chapter_id: str, new_chapter_position: int | None, project_sha256: str | None,
    ) -> tuple[Workspace, str]:
        workspace = load_workspace(root)
        if new_chapter_position is not None:
            if project_sha256 != workspace.project.sha256:
                raise HTTPException(409, "Project metadata changed. Reload the workspace context.")
            plan = workspace.plan_chapter(new_chapter_position)
            return workspace.with_planned_chapter(plan), plan.chapter_id
        if chapter_id not in workspace.chapters:
            raise HTTPException(404, "Chapter not found.")
        return workspace, chapter_id

    @app.post("/api/chapters/{chapter_id}/continuity")
    def get_continuity(chapter_id: str, options: ContextSuggestions, request: Request,
                       new_chapter_position: int | None = None, project_sha256: str | None = None):
        with guard:
            root, _ = require_active(request)
            workspace, chapter_id = context_destination(root, chapter_id, new_chapter_position, project_sha256)
            return suggestions(workspace, chapter_id, options.instruction, options.summaries)

    @app.put("/api/chapters/{chapter_id}/continuity")
    def put_continuity(chapter_id: str, edit: SaveDetail, request: Request):
        with guard:
            workspace = writable_workspace(request)
            if chapter_id not in workspace.chapters:
                raise HTTPException(404, "Chapter not found.")
            return {"id": save_detail(workspace, chapter_id, edit)}

    @app.post("/api/chapters/{chapter_id}/continuity/{record_id}/dismiss")
    def post_continuity_dismiss(chapter_id: str, record_id: str, edit: DismissContinuity, request: Request):
        with guard:
            workspace = writable_workspace(request)
            if chapter_id not in workspace.chapters:
                raise HTTPException(404, "Chapter not found.")
            dismiss_detail(workspace, chapter_id, record_id, edit.sha256)
            return {"dismissed": True}

    @app.post("/api/chapters/{chapter_id}/record/proposals/{index}/dismiss")
    def post_proposal_dismiss(chapter_id: str, index: int, edit: DismissContinuity, request: Request):
        with guard:
            workspace = writable_workspace(request)
            if chapter_id not in workspace.chapters:
                raise HTTPException(404, "Chapter not found.")
            dismiss_proposal(workspace, chapter_id, edit.sha256, index)
            return chapter_record(workspace, chapter_id)

    @app.post("/api/chapters/{chapter_id}/record/profile-proposals/{index}/dismiss")
    def post_profile_proposal_dismiss(chapter_id: str, index: int, edit: DismissContinuity, request: Request):
        with guard:
            workspace = writable_workspace(request)
            if chapter_id not in workspace.chapters:
                raise HTTPException(404, "Chapter not found.")
            dismiss_profile_proposal(workspace, chapter_id, edit.sha256, index)
            return chapter_record(workspace, chapter_id)

    @app.put("/api/chapters/{chapter_id}/outline", deprecated=True)
    def save_outline(chapter_id: str, edit: EditOutline, request: Request):
        with guard:
            workspace = writable_workspace(request)
            chapter = workspace.chapters.get(chapter_id)
            if chapter is None:
                raise HTTPException(404, "Chapter not found.")
            if chapter.metadata["status"].strip().casefold() == "locked":
                raise HTTPException(409, "The chapter is locked.")
            if edit.status == "approved" and (not edit.body.strip() or not edit.scene_outcome.strip()):
                raise WorkspaceError("Write an outline and scene outcome before approving the outline.")
            outline = workspace.read_outline(chapter_id)
            outline_path = f"chapters/{chapter_id}/outline.md"
            target = workspace.resolve(outline_path, missing_ok=True)
            fields = edit.model_dump(exclude={"body", "sha256"})
            if outline is None:
                if edit.sha256 is not None or target.exists():
                    raise HTTPException(409, "The outline changed. Reopen the chapter before saving.")
                created = new_markdown(fields, edit.body)
                replace_file(target, created)
                return parse_markdown(created.decode("utf-8"), outline_path)
            original = target.read_bytes()
            if outline.sha256 != edit.sha256 or sha256(original).hexdigest() != edit.sha256:
                raise HTTPException(409, "The outline changed. Reopen the chapter before saving.")
            updated = edit_markdown(original, outline, edit.body, {
                key: value for key, value in fields.items()
                if value != outline.metadata.get(key)
            })
            saved = parse_markdown(updated.decode("utf-8"), outline.path)
            if updated != original:
                replace_file(target, updated)
            return saved

    @app.post("/api/chapters/{chapter_id}/context-suggestions")
    def get_context_suggestions(chapter_id: str, options: ContextSuggestions, request: Request,
                                new_chapter_position: int | None = None, project_sha256: str | None = None):
        with guard:
            root, _ = require_active(request)
            workspace, chapter_id = context_destination(root, chapter_id, new_chapter_position, project_sha256)
            return {"suggestions": suggest_bible_context(workspace, chapter_id, options.instruction, options.summaries)}

    @app.get("/api/documents")
    def list_documents(request: Request, chapter_id: str, new_chapter_position: int | None = None,
                       project_sha256: str | None = None):
        with guard:
            root, _ = require_active(request)
            workspace, chapter_id = context_destination(root, chapter_id, new_chapter_position, project_sha256)
            documents = []
            for path in workspace.document_paths():
                issue = None
                warnings = []
                try:
                    _, _, warnings = select_chapter_context(workspace, chapter_id, [path])
                except WorkspaceError as error:
                    issue = str(error)
                doc = workspace.documents.get(path)
                entry = {"path": path, "issue": issue, "warnings": warnings,
                         "editable": not path.startswith("chapters/") or not path.endswith(("/manuscript.md", "/summary.md"))}
                if doc is not None and issue is None:
                    entry["sha256"] = doc.sha256
                    if path.startswith("bible/") and (profile := read_profile(doc)):
                        boundary = _timeline_boundary(workspace.chapters[chapter_id], chapter_id, workspace.order)
                        text, choices, _ = character_context(workspace, doc, chapter_id, boundary, None)
                        entry["profile_context"] = choices | {"text": text, "estimated_tokens": estimate_tokens(text)}
                if path.startswith("bible/"):
                    entry["bible"] = describe_entry(path, doc)
                if path.startswith("chapters/") and path.endswith("/summary.md"):
                    source = workspace.chapters[path.split("/")[1]]
                    entry["summary"] = {
                        "title": source.metadata["title"],
                        "estimated_tokens": estimate_tokens(doc.body) if doc is not None and issue is None else None,
                    }
                documents.append(entry)
            previous = None
            if (previous_id := previous_chapter_id(workspace, chapter_id)) is not None:
                path = summary_path(previous_id)
                parent = workspace.chapters[previous_id]
                entry = next((item for item in documents if item["path"] == path), None)
                issue = entry["issue"] if entry else None
                if entry is None:
                    try:
                        select_chapter_context(workspace, chapter_id, [path])
                    except WorkspaceError as error:
                        issue = str(error)
                previous = {
                    "chapter_id": previous_id, "path": path, "title": parent.metadata["title"], "issue": issue,
                    "can_update": parent.metadata["canon_status"] == "canonical",
                    "estimated_tokens": entry["summary"]["estimated_tokens"] if entry else None,
                }
            return {"documents": documents, "previous_summary": previous}

    @app.get("/api/character-profile/{path:path}")
    def get_character_profile(path: str, request: Request, chapter_id: str | None = None):
        with guard:
            root, _ = require_active(request)
            workspace = load_workspace(root)
            if chapter_id is not None and chapter_id not in workspace.chapters:
                raise HTTPException(404, "Chapter not found.")
            result = profile_details(workspace, path, chapter_id)
            review = chapter_profile_review(workspace, chapter_id, path) if chapter_id else None
            if review:
                result["chapter_profile_review"] = review
            return result | {"suggestions": mapping_suggestions(result["original"])}

    @app.put("/api/character-profile")
    def save_character_profile(options: EditProfile, request: Request):
        with guard:
            workspace = writable_workspace(request)
            if options.chapter_review_sha256:
                review = chapter_profile_review(workspace, options.chapter_id, options.path) if options.chapter_id else None
                if not review or review["stale"] or review["summary_sha256"] != options.chapter_review_sha256:
                    raise HTTPException(409, "The chapter or Story Bible changed. Reopen the profile to review current proposals.")
            return save_profile(workspace, options)

    @app.get("/api/character-images")
    def get_character_images(path: str, request: Request):
        with guard:
            root, _ = require_active(request)
            return {"images": list_images(load_workspace(root), path)}

    @app.post("/api/character-images", status_code=201)
    def save_character_image(options: AttachCharacterImage, request: Request):
        with guard:
            workspace = writable_workspace(request)
            return attach_image(workspace, options.path, options.name, options.label, options.encoded)

    @app.post("/api/character-images/remove")
    def remove_character_image(options: RemoveCharacterImage, request: Request):
        with guard:
            workspace = writable_workspace(request)
            remove_image(workspace, options.path, options.image_id)
            return {"removed": options.image_id}

    @app.get("/api/character-images/content/{image_id}")
    def get_character_image(image_id: str, path: str, request: Request, workspace_id: str, sha256: str):
        with guard:
            root, _ = require_active(request)
            if workspace_id != active_id:
                raise HTTPException(409, "The active workspace changed.")
            row, data = image_bytes(load_workspace(root), path, image_id)
            if row["sha256"] != sha256:
                raise HTTPException(409, "The visual reference changed.")
            return Response(data, media_type=row["mime"], headers={"X-Content-Type-Options": "nosniff"})

    @app.get("/api/character-analysis/visual/history")
    def character_visual_history(path: str, request: Request):
        with guard:
            _, service = require_active(request)
            return {"runs": service.character_analysis.visual_history(path)}

    @app.post("/api/character-analysis/visual/preview")
    def preview_visual_analysis(options: VisualAnalysis, request: Request):
        with guard:
            _, service = require_active(request)
            require_idle()
            return service.character_analysis.prepare_visual(options)

    @app.get("/api/character-analysis/visual/preview/{approval_id}/images/{index}")
    def preview_visual_image(approval_id: str, index: int, request: Request, workspace_id: str):
        with guard:
            _, service = require_active(request)
            if workspace_id != active_id:
                raise HTTPException(409, "The active workspace changed.")
            try:
                mime, data = service.character_analysis.preview_visual_image(approval_id, index)
            except FileNotFoundError:
                raise HTTPException(404, "Image preview expired.") from None
            return Response(data, media_type=mime, headers={"X-Content-Type-Options": "nosniff"})

    @app.post("/api/character-analysis/visual/apply/{run_id}")
    def apply_visual_analysis(run_id: str, options: ApplyObservations, request: Request):
        with guard:
            _, service = require_active(request)
            writable_workspace(request)
            try:
                return service.character_analysis.apply_visual(run_id, options)
            except FileNotFoundError:
                raise HTTPException(404, "Visual analysis not found.") from None

    @app.post("/api/character-analysis/text/preview")
    def preview_character_analysis(options: TextAnalysis, request: Request):
        with guard:
            _, service = require_active(request)
            require_idle()
            return service.character_analysis.prepare_text(options)

    @app.post("/api/character-analysis")
    def run_character_analysis(approval: ApproveDraft, request: Request):
        nonlocal active_response
        with guard:
            _, service = require_active(request)
            require_idle()
            active_response = _DraftResponse(service.character_analysis.stream, approval.approval_id, release)
            return active_response

    @app.post("/api/bible-import/analysis")
    def start_bible_migration(options: bible_import.ImportRequest, request: Request):
        with guard:
            return bible_migration.start(writable_workspace(request), options)

    @app.get("/api/bible-import/analysis/{session}")
    def bible_migration_status(session: str, request: Request):
        with guard:
            root, _ = require_active(request)
            return bible_migration.analysis_status(load_workspace(root), session)

    @app.get("/api/bible-import/analysis/{session}/raw/{run_id}")
    def bible_migration_raw(session: str, run_id: str, request: Request):
        with guard:
            root, _ = require_active(request)
            return bible_migration.raw_response(load_workspace(root), session, run_id)

    @app.post("/api/bible-import/analysis/preview")
    def preview_bible_migration(options: bible_migration.BatchRequest, request: Request):
        with guard:
            _, service = require_active(request)
            require_idle()
            return service.bible_migration.prepare(options)

    @app.post("/api/bible-import/analysis/run")
    def run_bible_migration(approval: ApproveDraft, request: Request):
        nonlocal active_response
        with guard:
            _, service = require_active(request)
            require_idle()
            active_response = _DraftResponse(service.bible_migration.stream, approval.approval_id, release)
            return active_response

    @app.get("/api/bible-import/analysis/{session}/review")
    def review_bible_migration(session: str, request: Request):
        with guard:
            root, _ = require_active(request)
            require_idle()
            return migration_review.review(load_workspace(root), session)

    @app.post("/api/bible-import/analysis/{session}/commit")
    def commit_bible_migration(session: str, options: migration_review.Commit, request: Request):
        with guard:
            return migration_review.commit(writable_workspace(request), session, options)

    @app.post("/api/bible-import/update/{snapshot}/{index}")
    def apply_bible_migration_update(snapshot: str, index: int, options: migration_review.ApplyUpdate, request: Request):
        with guard:
            return migration_review.apply_update(writable_workspace(request), snapshot, index, options)

    @app.get("/api/bible-import")
    def list_bible_imports(request: Request):
        with guard:
            root, _ = require_active(request)
            return bible_import.snapshots(load_workspace(root))

    @app.post("/api/bible-import/preview")
    def preview_bible_import(options: bible_import.ImportRequest, request: Request):
        with guard:
            root, _ = require_active(request)
            preview, _ = bible_import.preview_import(load_workspace(root), options)
            return preview

    @app.post("/api/bible-import/commit")
    def commit_bible_import(options: bible_import.CommitRequest, request: Request):
        with guard:
            return bible_import.commit_import(writable_workspace(request), options)

    @app.post("/api/bible-import/resume/{snapshot}")
    def resume_bible_import(snapshot: str, request: Request):
        with guard:
            return bible_import.resume_import(writable_workspace(request), snapshot)

    @app.post("/api/bible-import/rollback/{snapshot}")
    def rollback_bible_import(snapshot: str, request: Request):
        with guard:
            bible_import.rollback_import(writable_workspace(request), snapshot)
            return {"rolled_back": snapshot}

    @app.get("/api/bible-import/compare/{snapshot}")
    def compare_bible_import(snapshot: str, request: Request):
        with guard:
            root, _ = require_active(request)
            return bible_import.compare(load_workspace(root), snapshot)

    @app.get("/api/bible-import/original/{snapshot}/{index}")
    def original_bible_import(snapshot: str, index: int, request: Request, download: bool = False):
        with guard:
            root, _ = require_active(request)
            workspace = load_workspace(root)
            manifest = bible_import.read_manifest(workspace, snapshot)
            if manifest is None:
                raise HTTPException(404, "Source snapshot not found.")
            if download:
                return Response(bible_import.original_bytes(workspace, manifest, index),
                                media_type="application/octet-stream",
                                headers={"Content-Disposition": f'attachment; filename="source-{index + 1}.bin"'})
            return {"text": bible_import.original_text(workspace, manifest, index),
                    "source": manifest["sources"][index]}

    @app.post("/api/bible-import/baseline")
    @app.post("/api/bible-import/transfer")
    def change_bible_authority(options: bible_import.AuthorityRequest, request: Request):
        with guard:
            workspace = writable_workspace(request, options.project_sha256)
            bible_import.set_authority(workspace, options, transfer=request.url.path.endswith("/transfer"))
            return bible_import.snapshots(load_workspace(workspace.root))

    @app.post("/api/bible-import/approve")
    def approve_bible_import(options: bible_import.ReviewRequest, request: Request):
        with guard:
            workspace = writable_workspace(request, options.project_sha256)
            bible_import.approve(workspace, options)
            return bible_import.snapshots(load_workspace(workspace.root))

    @app.post("/api/bible", status_code=201)
    def create_bible_entry(options: CreateBibleEntry, request: Request):
        with guard:
            workspace = writable_workspace(request)
            title = check_title(options.title)
            if not options.body.strip():
                raise WorkspaceError("Provide some Markdown content for the entry.")
            check_availability(workspace, options.available_after)
            source, existing_matches = lore_draft_source(
                workspace, options.record_suggestion, options.category, options.available_after,
            ) if options.record_suggestion else ({}, [])
            aliases = [name.strip() for name in options.aliases if name.strip()]
            matches = list({item["path"]: item for item in
                            duplicate_entries(workspace, title, aliases) + existing_matches}.values())
            if {match["path"] for match in matches} - set(options.confirmed_duplicates):
                return JSONResponse({"matches": matches}, status_code=200)
            return {"entry": create_entry(workspace, options.category, title, options.body, aliases,
                                          options.available_after, chapter_source=source)}

    @app.get("/api/bible/{path:path}")
    def get_bible_entry(path: str, request: Request):
        with guard:
            root, _ = require_active(request)
            return read_entry(load_workspace(root), path)

    @app.post("/api/bible/remove")
    def remove_bible_entry(options: RemoveBibleEntry, request: Request):
        nonlocal active_service
        with guard:
            workspace = writable_workspace(request, options.project_sha256)
            archive_path = remove_entry(workspace, options.path, options.sha256)
            if archive_path is None:
                raise HTTPException(409, "The entry changed. Reopen it before removing it.")
            active_service = generation_for(workspace.root)
            return {"archive_path": archive_path}

    @app.put("/api/bible/{path:path}")
    def save_bible_entry(path: str, edit: EditBibleEntry, request: Request):
        with guard:
            workspace = writable_workspace(request)
            changes = edit.model_dump(exclude={"sha256"}, exclude_none=True)
            if "available_after" in edit.model_fields_set:
                changes["available_after"] = edit.available_after
            if edit.aliases is not None:
                changes["aliases"] = [name.strip() for name in edit.aliases if name.strip()]
            entry = update_entry(workspace, path, edit.sha256, changes)
            if entry is None:
                raise HTTPException(409, "The entry changed. Reopen it before saving.")
            return read_entry(load_workspace(workspace.root), path)

    @app.post("/api/documents", status_code=201)
    def create_document(options: CreateDocument, request: Request):
        with guard:
            workspace = writable_workspace(request)
            target = workspace.author_document(options.path, missing_ok=True)
            parts = options.path.split("/")
            if parts[0] == "chapters":
                chapter = workspace.chapters[parts[1]]
                if chapter.metadata["status"].strip().casefold() == "locked":
                    raise HTTPException(409, "The chapter is locked.")
                if parts[2] == "outline.md":
                    raise WorkspaceError("Create notes.md for new chapter notes. Existing outlines can be edited from Workspace files.")
                status = "historical" if parts[2] == "original.md" else "planned"
            else:
                status = "draft"
            if target.exists() or target.is_symlink():
                raise HTTPException(409, "A document already exists at that path.")
            target.parent.mkdir(parents=True, exist_ok=True)
            if workspace.author_document(options.path, missing_ok=True) != target:
                raise WorkspaceError("The destination changed.")
            data = new_markdown({"status": status})
            with target.open("xb") as stream:
                stream.write(data)
            return {"path": options.path, "markdown": data.decode("utf-8"), "sha256": sha256(data).hexdigest()}

    @app.get("/api/documents/{path:path}")
    def get_document(path: str, request: Request):
        with guard:
            root, _ = require_active(request)
            workspace = load_workspace(root)
            target = workspace.author_document(path)
            original = target.read_bytes()
            try:
                markdown = original.decode("utf-8")
            except UnicodeError as error:
                raise WorkspaceError("This file is not UTF-8 Markdown.") from error
            return {"path": path, "markdown": markdown, "sha256": sha256(original).hexdigest()}

    @app.put("/api/documents/{path:path}")
    def save_document(path: str, edit: EditDocument, request: Request):
        with guard:
            workspace = writable_workspace(request)
            target = workspace.author_document(path)
            parts = path.split("/")
            if parts[0] == "chapters" and workspace.chapters[parts[1]].metadata["status"].strip().casefold() == "locked":
                raise HTTPException(409, "The chapter is locked.")
            original = target.read_bytes()
            if sha256(original).hexdigest() != edit.sha256:
                raise HTTPException(409, "The document changed. Reopen it before saving.")
            document = parse_markdown(edit.markdown, path)
            updated = edit.markdown.encode("utf-8")
            if updated != original:
                replace_file(target, updated)
            return {"path": path, "markdown": edit.markdown, "sha256": document.sha256}

    @app.get("/api/providers")
    def get_provider():
        return {"name": "Venice" if isinstance(provider, VeniceProvider) else "OpenAI-compatible",
                "base_url": provider.base_url}

    @app.post("/api/models/refresh")
    def refresh_models(request: Request):
        with guard:
            _, service = require_active(request)
            require_idle()
            return {"models": [
                {"id": model.id, "context_capacity": model.context_capacity, "offline": model.offline,
                 **({"vision_image_limit": min(vision_image_limit(model), MAX_ATTACHMENTS)} if vision_image_limit(model) else {}),
                 **({"reasoning_effort_options": efforts} if (efforts := reasoning_effort_options(model)) else {})}
                for model in service.refresh_models()
            ]}

    @app.post("/api/context/preview")
    def preview_draft(options: PreviewDraft, request: Request):
        with guard:
            _, service = require_active(request)
            require_idle()
            fields = options.model_dump(exclude_unset=True, exclude={"continuity", "profiles"})
            return service.prepare(**fields, continuity=options.continuity, profiles=options.profiles)

    @app.post("/api/context/preview/cancel")
    def cancel_draft_preview(approval: ApproveDraft, request: Request):
        with guard:
            _, service = require_active(request)
            require_idle()
            service.discard_preview(approval.approval_id)
            return {"cancelled": True}

    @app.post("/api/generations")
    def generate(approval: ApproveDraft, request: Request):
        nonlocal active_response
        with guard:
            _, service = require_active(request)
            require_idle()
            active_response = _DraftResponse(service.stream, approval.approval_id, release)
            return active_response

    @app.post("/api/reviews/preview")
    def preview_reviews(options: ReviewOptions, request: Request):
        with guard:
            _, service = require_active(request)
            require_idle()
            try:
                return service.editorial.prepare(options)
            except FileNotFoundError:
                raise HTTPException(404, "Review batch not found.") from None

    @app.post("/api/reviews")
    def run_reviews(approval: ApproveDraft, request: Request):
        nonlocal active_response
        with guard:
            _, service = require_active(request)
            require_idle()
            active_response = _DraftResponse(service.editorial.stream, approval.approval_id, release)
            return active_response

    @app.get("/api/reviews/source")
    def review_source(chapter_id: str, request: Request, candidate_id: str | None = None):
        with guard:
            root, service = require_active(request)
            snapshot = service.editorial._snapshot(load_workspace(root), chapter_id, candidate_id)
            return snapshot.binding() | {"body": snapshot.body}

    @app.get("/api/reviews")
    def list_reviews(chapter_id: str, request: Request):
        with guard:
            root, service = require_active(request)
            if chapter_id not in load_workspace(root).chapters:
                raise HTTPException(404, "Chapter not found.")
            return {"batches": [service.editorial.public(batch) for batch in service.editorial.list(chapter_id)]}

    @app.put("/api/reviews/{run_id}/findings/{finding_id}")
    def save_review_decision(run_id: str, finding_id: str, edit: ReviewDecision, request: Request):
        with guard:
            _, service = require_active(request)
            require_idle()
            try:
                return service.editorial.decide(run_id, finding_id, edit.decision)
            except FileNotFoundError:
                raise HTTPException(404, "Finding or review batch not found.") from None

    @app.post("/api/reviews/revision/preview")
    def preview_review_revision(options: RevisionOptions, request: Request):
        with guard:
            _, service = require_active(request)
            require_idle()
            try:
                return service.editorial.prepare_revision(options)
            except FileNotFoundError:
                raise HTTPException(404, "Review batch not found.") from None

    @app.post("/api/generations/{run_id}/cancel", status_code=202)
    def cancel_generation(run_id: str, request: Request):
        with guard:
            require_active(request)
            if active_response is None or active_response.run_id != run_id:
                raise HTTPException(409, "This run is no longer active.")
            active_response.cancelled.set()
            return {"run_id": run_id}

    @app.get("/api/generations")
    def list_generations(chapter_id: str, request: Request):
        with guard:
            root, service = require_active(request)
            if chapter_id not in load_workspace(root).chapters:
                raise HTTPException(404, "Chapter not found.")
            return {"runs": service.list_candidates(chapter_id)}

    @app.post("/api/generations/{run_id}/reject")
    def reject_generation(run_id: str, request: Request):
        with guard:
            _, service = require_active(request)
            require_idle()
            try:
                return service.reject(run_id)
            except FileNotFoundError:
                raise HTTPException(404, "Run not found.") from None

    @app.post("/api/generations/{run_id}/restore")
    def restore_generation(run_id: str, request: Request):
        with guard:
            _, service = require_active(request)
            require_idle()
            try:
                return service.restore(run_id)
            except FileNotFoundError:
                raise HTTPException(404, "Run not found.") from None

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

    frontend = Path(__file__).resolve().parents[2] / "frontend" / "dist"
    if (frontend / "index.html").is_file() and (frontend / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=frontend / "assets"), name="assets")

        @app.get("/", include_in_schema=False)
        def writing_view():
            return FileResponse(frontend / "index.html")

    return app
