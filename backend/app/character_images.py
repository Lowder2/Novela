"""Local, validated character illustration copies and their analysis representations."""

import base64
import binascii
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from uuid import uuid4
import warnings

from .bible import check_title
from .bible_import import canonical_json
from .character_profiles import is_character
from .metadata import WorkspaceError
from .providers import ImageInput
from .workspace import Workspace, replace_file, validate_id

MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_BATCH_BYTES = 12 * 1024 * 1024
MAX_DIMENSION = 4096
MAX_PIXELS = 12_000_000
MAX_ATTACHMENTS = 40
FORMATS = {"PNG": "image/png", "JPEG": "image/jpeg"}


def _workspace_folder(workspace: Workspace, character: str) -> Path:
    if not is_character(character):
        raise WorkspaceError("Select a Story Bible character.")
    workspace.read(character)
    entry_id = sha256(character.encode("utf-8")).hexdigest()
    return workspace.root / ".novela-assets" / "characters" / entry_id


def _safe(path: Path) -> Path:
    if path.resolve() != path:
        raise WorkspaceError("Redirected visual reference paths are unsupported.")
    return path


def _read(path: Path, limit: int) -> bytes:
    with _safe(path).open("rb") as stream:
        data = stream.read(limit + 1)
    if not data or len(data) > limit:
        raise WorkspaceError("The local visual reference exceeds its storage limits.")
    return data


def _manifest(folder: Path) -> list[dict]:
    path = _safe(folder / "attachments.json")
    if not path.exists():
        return []
    try:
        result = json.loads(_read(path, 100000))
        if result["version"] != 1 or not isinstance(result["images"], list):
            raise ValueError
        return result["images"]
    except (ValueError, UnicodeError, KeyError, TypeError):
        raise WorkspaceError("The visual reference list is damaged.") from None


def _write_manifest(folder: Path, rows: list[dict]) -> None:
    replace_file(_safe(folder / "attachments.json"), canonical_json({"version": 1, "images": rows}))


def _verified_image(encoded: str) -> tuple[bytes, str, int, int]:
    try:
        from PIL import Image, ImageOps, UnidentifiedImageError
    except ImportError:
        raise WorkspaceError("Install the Novela server dependencies to validate visual references.") from None
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (binascii.Error, UnicodeError):
        raise WorkspaceError("Invalid encoded visual reference.") from None
    if not raw or len(raw) > MAX_IMAGE_BYTES:
        raise WorkspaceError("Choose a visual reference no larger than 8 MiB.")
    result = BytesIO()
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(raw), formats=list(FORMATS)) as original:
                fmt = original.format
                width, height = original.size
                if (getattr(original, "n_frames", 1) != 1 or not 1 <= width <= MAX_DIMENSION
                        or not 1 <= height <= MAX_DIMENSION or width * height > MAX_PIXELS):
                    raise WorkspaceError("Choose a single image within 4096 pixels per side and 12 megapixels.")
                original.verify()
            with Image.open(BytesIO(raw), formats=list(FORMATS)) as original:
                decoded = ImageOps.exif_transpose(original)
                mode = "RGBA" if fmt == "PNG" and ("A" in decoded.getbands() or "transparency" in decoded.info) else "RGB"
                pixels = decoded.convert(mode)
                # Start with a new image so EXIF, comments, ICC profiles and other metadata
                # from the supplied file are absent from the transmitted representation.
                stripped = Image.new(mode, pixels.size)
                stripped.paste(pixels)
                stripped.save(result, format=fmt)
                width, height = stripped.size
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError, Image.DecompressionBombError,
            Image.DecompressionBombWarning) as error:
        if isinstance(error, WorkspaceError):
            raise
        raise WorkspaceError("Choose a valid, complete PNG or JPEG. The image could not be decoded.") from None
    data = result.getvalue()
    if len(data) > MAX_IMAGE_BYTES:
        raise WorkspaceError("The metadata-free copy exceeds 8 MiB. Choose a smaller image.")
    return data, FORMATS[fmt], width, height


def list_images(workspace: Workspace, character: str) -> list[dict]:
    return _manifest(_workspace_folder(workspace, character))


def attach_image(workspace: Workspace, character: str, name: str, label: str, encoded: str) -> dict:
    folder = _workspace_folder(workspace, character)
    rows = _manifest(folder)
    if len(rows) >= MAX_ATTACHMENTS:
        raise WorkspaceError("Remove a visual reference before adding another.")
    name = check_title(name)
    label = check_title(label) if label.strip() else ""
    data, mime, width, height = _verified_image(encoded)
    identifier = uuid4().hex
    path = _safe(folder / (identifier + ".bin"))
    folder.mkdir(parents=True, exist_ok=True)
    row = {"id": identifier, "name": name, "label": label, "mime": mime, "width": width, "height": height,
           "bytes": len(data), "sha256": sha256(data).hexdigest(), "embedded_metadata": False}
    replace_file(_safe(path), data)
    try:
        _write_manifest(folder, [*rows, row])
    except OSError:
        path.unlink(missing_ok=True)
        raise
    return row


def _lookup(workspace: Workspace, character: str, identifier: str) -> tuple[Path, list[dict], dict]:
    if len(identifier) != 32:
        raise WorkspaceError("Invalid visual reference identifier.")
    validate_id(identifier)
    folder = _workspace_folder(workspace, character)
    rows = _manifest(folder)
    row = next((item for item in rows if item["id"] == identifier), None)
    if row is None:
        raise WorkspaceError("That visual reference is no longer attached.")
    return _safe(folder / (identifier + ".bin")), rows, row


def image_bytes(workspace: Workspace, character: str, identifier: str) -> tuple[dict, bytes]:
    path, _, row = _lookup(workspace, character, identifier)
    data = _read(path, MAX_IMAGE_BYTES)
    if sha256(data).hexdigest() != row["sha256"] or row["mime"] not in FORMATS.values():
        raise WorkspaceError("The attached visual reference changed. Attach the current file again.")
    return row, data


def remove_image(workspace: Workspace, character: str, identifier: str) -> None:
    path, rows, _ = _lookup(workspace, character, identifier)
    _write_manifest(path.parent, [item for item in rows if item["id"] != identifier])
    path.unlink(missing_ok=True)


def select_images(workspace: Workspace, character: str, identifiers: list[str]) -> tuple[list[dict], list[ImageInput]]:
    if len(identifiers) != len(set(identifiers)):
        raise WorkspaceError("Choose each visual reference only once.")
    images = [image_bytes(workspace, character, identifier) for identifier in identifiers]
    if sum(len(data) for _, data in images) > MAX_BATCH_BYTES:
        raise WorkspaceError("The approved image batch can contain up to 12 MiB.")
    return [row for row, _ in images], [ImageInput(row["mime"], data) for row, data in images]
