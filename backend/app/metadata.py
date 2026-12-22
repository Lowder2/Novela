"""Safe front matter parsing; unknown fields remain available to callers."""

from dataclasses import dataclass
from hashlib import sha256
from typing import Any

import yaml


class WorkspaceError(ValueError):
    """A user-correctable workspace or context validation error."""


class FrontMatterLoader(yaml.SafeLoader):
    """Reject aliases and duplicate keys instead of accepting ambiguous metadata."""

    def compose_node(self, parent, index):
        if self.check_event(yaml.AliasEvent):
            raise WorkspaceError("YAML aliases are not supported")
        return super().compose_node(parent, index)

    def construct_mapping(self, node, deep=False):
        result = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str):
                raise WorkspaceError("Metadata keys must be strings")
            if key in result:
                raise WorkspaceError(f"Duplicate metadata key: {key}")
            result[key] = self.construct_object(value_node, deep=deep)
        return result


@dataclass(frozen=True)
class Document:
    path: str
    metadata: dict[str, Any]
    body: str
    sha256: str


class FrontMatterDumper(yaml.SafeDumper):
    def represent_str(self, value):
        # YAML folds an unescaped next-line character into a space in quoted scalars.
        style = '"' if "\x85" in value else None
        return self.represent_scalar("tag:yaml.org,2002:str", value, style=style)


FrontMatterDumper.add_representer(str, FrontMatterDumper.represent_str)


def parse_markdown(text: str, path: str = "<markdown>") -> Document:
    """Require a YAML mapping delimited by standalone --- lines; retain body text."""
    lines = text.removeprefix("\ufeff").splitlines(keepends=True)
    if not lines or lines[0].rstrip("\r\n") != "---":
        raise WorkspaceError(f"{path}: missing opening front matter delimiter")
    end = next((i for i in range(1, len(lines))
                if lines[i].rstrip("\r\n") == "---"), None)
    if end is None:
        raise WorkspaceError(f"{path}: missing closing front matter delimiter")
    try:
        metadata = yaml.load("".join(lines[1:end]), Loader=FrontMatterLoader)
    except (yaml.YAMLError, WorkspaceError, RecursionError) as exc:
        # Do not echo YAML source lines, which can contain private story material.
        raise WorkspaceError(f"{path}: invalid or ambiguous YAML metadata") from exc
    if not isinstance(metadata, dict):
        raise WorkspaceError(f"{path}: front matter must be a mapping")
    return Document(path, metadata, "".join(lines[end + 1:]),
                    sha256(text.encode("utf-8")).hexdigest())


def required_text(document: Document, field: str) -> str:
    value = document.metadata.get(field)
    if not isinstance(value, str) or not value.strip():
        raise WorkspaceError(f"{document.path}: {field} must be a nonempty string")
    return value


def path_list(document: Document, field: str, *, required: bool = False) -> list[str]:
    value = document.metadata.get(field, None if required else [])
    if not isinstance(value, list) or any(not isinstance(p, str) or not p for p in value):
        raise WorkspaceError(f"{document.path}: {field} must be a list of strings")
    return value


def manuscript_bytes(original: bytes, document: Document, body: str, context: list[str] | None = None) -> bytes:
    """Keep exact front matter on prose-only edits and retain metadata on context edits."""
    changes = {} if context is None or context == path_list(document, "context", required=True) else {"context": context}
    return edit_markdown(original, document, body, changes)


def new_markdown(metadata: dict, body: str = "") -> bytes:
    front = yaml.dump(metadata, Dumper=FrontMatterDumper, allow_unicode=True, sort_keys=False)
    return ("---\n" + front + "---\n" + body).encode("utf-8")


def edit_markdown(original: bytes, document: Document, body: str, changes: dict) -> bytes:
    original_body = document.body.encode("utf-8")
    front = original[:-len(original_body)] if original_body else original
    newline = b"\r\n" if b"\r\n" in front else b"\n"
    if changes:
        opening, *lines, closing = front.decode("utf-8").splitlines(keepends=True)
        metadata = "".join(lines)
        line_break = newline.decode("ascii")
        for field, value in changes.items():
            mapping = yaml.compose(metadata, Loader=FrontMatterLoader)
            if mapping.flow_style:
                metadata = yaml.dump(document.metadata | changes, Dumper=FrontMatterDumper,
                                     allow_unicode=True, sort_keys=False)
                metadata = metadata.replace("\n", line_break)
                break
            pair = next(((key, node) for key, node in mapping.value if key.value == field), None)
            if pair is None:
                addition = yaml.dump({field: value}, Dumper=FrontMatterDumper, allow_unicode=True)
                metadata += addition.replace("\n", line_break)
                continue
            key, node = pair
            start = node.start_mark
            # The end mark for a block sequence can include comments before the next field.
            end = node.value[-1].end_mark if isinstance(node, yaml.SequenceNode) and not node.flow_style else node.end_mark
            replacement = yaml.dump(value, Dumper=FrontMatterDumper, default_flow_style=True, allow_unicode=True,
                                    default_style='"' if isinstance(value, str) else None, width=float("inf"))
            # PyYAML terminates a standalone plain scalar with a document end marker.
            replacement = replacement.removesuffix("\n...\n").rstrip("\n")
            if start.index == end.index:
                # An omitted YAML value starts immediately after the colon.
                replacement = " " + replacement
            elif start.line > key.end_mark.line:
                replacement = " " * max(0, key.start_mark.column + 2 - start.column) + replacement
            if end.column == 0 and end.index > start.index and metadata[end.index - 1] == "\n":
                replacement += line_break
            metadata = metadata[:start.index] + replacement + metadata[end.index:]
        front = (opening + metadata + closing).encode("utf-8")
    if body and not front.endswith(b"\n"):
        front += newline
    return front + body.encode("utf-8")
