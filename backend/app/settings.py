"""Local app configuration and the most recently opened workspace."""

import json
import os
from collections import ChainMap
from hashlib import sha256
from io import StringIO
from pathlib import Path

from dotenv.parser import parse_stream

from .metadata import WorkspaceError
from .providers import is_bearer_token
from .workspace import replace_file

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKSPACE_HOME = "NOVELA_WORKSPACE_HOME"
VENICE_KEY = "VENICE_API_KEY"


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
        # Launchers can also load .env. Use the actual file for the two UI-managed values.
        self.managed = {key: values[key] for key in (WORKSPACE_HOME, VENICE_KEY) if key in values}
        self.environment = ChainMap(self.managed, os.environ, values)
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
        }

    def save(self, home: Path, key: str | None) -> None:
        updates = {WORKSPACE_HOME: str(home)}
        if key is not None:
            key = key.strip()
            if key and not is_bearer_token(key):
                raise WorkspaceError("Enter a valid Venice API key.")
            updates[VENICE_KEY] = key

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


def validate_workspace_home(value: str) -> Path:
    if not value or any(ord(char) < 32 for char in value) or value.startswith(("\\\\", "//")):
        raise WorkspaceError("Enter an absolute path to a local workspace folder.")
    try:
        folder = Path(value).expanduser()
        if not folder.is_absolute():
            raise WorkspaceError("Enter an absolute path to a local workspace folder.")
        folder = folder.resolve()
    except (OSError, RuntimeError, ValueError):
        raise WorkspaceError("Enter an absolute path to a local workspace folder.") from None
    if folder.is_relative_to(REPO_ROOT):
        raise WorkspaceError("Choose a workspace folder outside the Novela code repository.")
    for parent in (folder, *folder.parents):
        if parent.exists():
            if not parent.is_dir():
                raise WorkspaceError("The workspace folder path goes through a file.")
            break
    return folder
