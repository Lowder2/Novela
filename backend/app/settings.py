"""Local app configuration and the most recently opened workspace."""

import json
import os
from collections import ChainMap
from dataclasses import asdict, dataclass
from hashlib import sha256
from io import StringIO
from pathlib import Path

from dotenv.parser import parse_stream

from .metadata import WorkspaceError
from .providers import is_bearer_token
from .workspace import replace_file
from .workspace_trash import is_trash_path

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKSPACE_HOME = "NOVELA_WORKSPACE_HOME"
VENICE_KEY = "VENICE_API_KEY"
COMPLETION_LIMITS_ENABLED = "NOVELA_COMPLETION_LIMITS_ENABLED"
DEFAULT_COMPLETION_TOKENS = "NOVELA_DEFAULT_COMPLETION_TOKENS"
MAX_COMPLETION_SETTING = 2_147_483_647


@dataclass(frozen=True)
class CompletionLimits:
    completion_limits_enabled: bool = False
    default_completion_tokens: int = 2048

    def effective(self, override: int | None) -> int | None:
        if not self.completion_limits_enabled:
            return None
        return override if override is not None else self.default_completion_tokens


class LocalSettings:
    def __init__(self, directory: Path):
        self.env_file = directory / ".env"
        self.state_file = directory / "local-settings.json"
        self.default_home = Path.home() / "Documents" / "Novela"
        values = {
            item.key: item.value
            for item in parse_stream(StringIO(self._env_text().lstrip("\ufeff")))
            if item.key is not None and item.value is not None
        }
        # Launchers can also load .env. Use the actual file for UI-managed values.
        managed_keys = (WORKSPACE_HOME, VENICE_KEY, COMPLETION_LIMITS_ENABLED, DEFAULT_COMPLETION_TOKENS)
        self.managed = {key: values[key] for key in managed_keys if key in values}
        self.environment = ChainMap(self.managed, os.environ, values)
        defaults = CompletionLimits()
        try:
            ceiling = int(self.environment.get(DEFAULT_COMPLETION_TOKENS, ""))
        except ValueError:
            ceiling = defaults.default_completion_tokens
        self.completion_limits = CompletionLimits(
            self.environment.get(COMPLETION_LIMITS_ENABLED, "").strip().casefold() == "true",
            ceiling if 1 <= ceiling <= MAX_COMPLETION_SETTING else defaults.default_completion_tokens,
        )
        try:
            state = json.loads(self.state_file.read_text(encoding="utf-8"))
            self.last_workspace = state.get("last_workspace") if isinstance(state, dict) else None
        except (ValueError, OSError):
            self.last_workspace = None

    def _env_text(self) -> str:
        try:
            return self.env_file.read_bytes().decode("utf-8")
        except FileNotFoundError:
            return ""

    def describe(self, home: Path | None) -> dict:
        return {
            "workspace_home": str(home or self.default_home),
            "default_workspace_home": str(self.default_home),
            "venice_api_key_configured": bool(self.environment.get(VENICE_KEY, "").strip()),
            **asdict(self.completion_limits),
        }

    def save(self, home: Path, key: str | None, limits: CompletionLimits | None = None) -> None:
        updates = {WORKSPACE_HOME: str(home)}
        if key is not None:
            key = key.strip()
            if key and not is_bearer_token(key):
                raise WorkspaceError("Enter a valid Venice API key.")
            updates[VENICE_KEY] = key
        if limits is not None:
            updates[COMPLETION_LIMITS_ENABLED] = str(limits.completion_limits_enabled).lower()
            updates[DEFAULT_COMPLETION_TOKENS] = str(limits.default_completion_tokens)

        original = self._env_text()
        newline = "\r\n" if "\r\n" in original else "\n"
        bom = "\ufeff" if original.startswith("\ufeff") else ""
        remaining = "".join(
            item.original.string
            for item in parse_stream(StringIO(original.removeprefix(bom), newline=""))
            if item.key not in updates
        )
        if remaining and not remaining.endswith(("\n", "\r")):
            remaining += newline
        for name, value in updates.items():
            escaped = value.replace("\\", "\\\\").replace("'", "\\'")
            remaining += f"{name}='{escaped}'{newline}"
        replace_file(self.env_file, (bom + remaining).encode("utf-8"), temp_prefix=".env.")
        self.managed.update(updates)
        if limits is not None:
            self.completion_limits = limits

    @staticmethod
    def workspace_key(root: Path) -> str:
        return sha256(os.path.normcase(str(root)).encode("utf-8")).hexdigest()

    def remember(self, root: Path) -> None:
        key = self.workspace_key(root)
        if key == self.last_workspace:
            return
        # Opening a valid workspace should still succeed if its preference cannot be saved.
        try:
            replace_file(self.state_file, json.dumps({"last_workspace": key}).encode("utf-8"))
        except (OSError, WorkspaceError):
            return
        self.last_workspace = key

    def forget(self, root: Path) -> None:
        if self.workspace_key(root) == self.last_workspace:
            replace_file(self.state_file, b'{"last_workspace": null}')
            self.last_workspace = None


def validate_workspace_home(value: str) -> Path:
    if not value or any(ord(char) < 32 for char in value) or value.startswith(("\\\\", "//")):
        raise WorkspaceError("Enter an absolute path to a local workspace folder.")
    try:
        folder = Path(value).expanduser()
        if not folder.is_absolute():
            raise WorkspaceError("Enter an absolute path to a local workspace folder.")
        if ".." in folder.parts or folder.resolve() != folder:
            raise WorkspaceError("Choose a workspace folder without traversal or redirection.")
    except (OSError, RuntimeError, ValueError):
        raise WorkspaceError("Enter an absolute path to a local workspace folder.") from None
    if folder.is_relative_to(REPO_ROOT):
        raise WorkspaceError("Choose a workspace folder outside the Novela code repository.")
    if is_trash_path(folder):
        raise WorkspaceError("Choose a workspace folder outside Workspace Trash.")
    for parent in (folder, *folder.parents):
        if parent.exists():
            if not parent.is_dir():
                raise WorkspaceError("The workspace folder path goes through a file.")
            break
    return folder
