"""Local manuscript import and advisory paragraph-rhythm checks."""

from dataclasses import dataclass
from hashlib import sha256
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .metadata import WorkspaceError

ImportSplit = Literal["single", "heading-1", "heading-2", "chapter-line"]
MAX_SOURCE_LENGTH = 2_000_000

FENCE = re.compile(r"^[ ]{0,3}(\x60{3,}|~{3,})(.*)$")
HEADING = re.compile(r"^[ ]{0,3}(#{1,6})(?:[ \t]+|$)(.*)$")
CHAPTER_LINE = re.compile(r"^[ ]{0,3}(chapter[ \t]+\S.*)$", re.IGNORECASE)
WORDS = re.compile(r"[^\W_]+(?:['’\-][^\W_]+)*", re.UNICODE)
SETEXT = re.compile(r"^[ ]{0,3}(?:=+|-+)[ \t]*$")
DIVIDER = re.compile(r"^[ ]{0,3}(?:(?:\*[ \t]*){3,}|(?:_[ \t]*){3,}|(?:-[ \t]*){3,})$")
NON_PROSE = re.compile(r"^(?:[ ]{4}|\t|[ ]{0,3}(?:>|(?:[-+*]|\d+[.)])[ \t]+|\[[^\]]+\]:|</?[A-Za-z]))")
TABLE_RULE = re.compile(r"^[ \t]*\|?[ \t]*:?-{3,}:?(?:[ \t]*\|[ \t]*:?-{3,}:?)+[ \t]*\|?[ \t]*$")
INLINE_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
INLINE_REFERENCE = re.compile(r"!?\[([^\]]*)\]\[[^\]]*\]")


class ParagraphRhythm(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    enabled: bool = False
    min_words: int = Field(default=15, ge=1)
    max_words: int = Field(default=100, ge=1)

    @model_validator(mode="after")
    def check_range(self):
        if self.min_words > self.max_words:
            raise ValueError("Maximum words must be at least the minimum")
        return self


@dataclass(frozen=True)
class ImportPart:
    title: str
    body: str
    line: int


def prose_lines(source: str):
    """Yield line number, visible text and whether the line is fenced code."""
    fence = ""
    comment = False
    for number, line in enumerate(source.splitlines(), 1):
        marker = FENCE.match(line.removeprefix("\ufeff") if number == 1 else line)
        if fence:
            if (marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence)
                    and not marker[2].strip()):
                fence = ""
            yield number, line, True
            continue
        if marker and not comment:
            fence = marker[1]
            yield number, line, True
            continue
        fragments = []
        remaining = line
        while remaining:
            before, delimiter, tail = remaining.partition("-->" if comment else "<!--")
            fragments.append(before if not comment else " " * len(before))
            if delimiter:
                fragments.append(" " * len(delimiter))
                comment = not comment
            remaining = tail
        yield number, "".join(fragments), False


def import_digest(source: str, split: ImportSplit) -> str:
    return sha256((split + "\0" + source).encode("utf-8")).hexdigest()


def split_manuscript(source: str, split: ImportSplit) -> list[ImportPart]:
    if not source.strip().removeprefix("\ufeff").strip():
        raise WorkspaceError("Choose a text file or paste some manuscript text.")
    if split == "single":
        return [ImportPart("Imported chapter", source, 1)]

    raw_lines = source.splitlines(keepends=True)
    starts = []
    for number, line, fenced in prose_lines(source):
        if fenced:
            continue
        line = line.removeprefix("\ufeff") if number == 1 else line
        if split == "chapter-line":
            match = CHAPTER_LINE.match(line)
            title = match[1].strip() if match else ""
        else:
            heading = HEADING.match(line)
            level = 1 if split == "heading-1" else 2
            title = re.sub(r"[ \t]+#+[ \t]*$", "", heading[2]).strip() if heading and len(heading[1]) == level else ""
        if title:
            starts.append((number - 1, title[:240]))

    if not starts:
        return [ImportPart("Imported chapter", source, 1)]
    if starts[0][0] and "".join(raw_lines[:starts[0][0]]).strip().removeprefix("\ufeff").strip():
        starts.insert(0, (0, "Opening material"))
    elif starts[0][0]:
        starts[0] = (0, starts[0][1])

    return [
        ImportPart(title, "".join(raw_lines[start:end]), start + 1)
        for (start, title), end in zip(starts, [index for index, _ in starts[1:]] + [len(raw_lines)])
    ]


def paragraph_report(source: str, preference: ParagraphRhythm) -> dict:
    paragraphs = 0
    findings = []
    block: list[str] = []
    start = 0
    skip = False

    def finish() -> None:
        nonlocal paragraphs
        if not block:
            return
        text = " ".join(block)
        text = INLINE_REFERENCE.sub(r"\1", INLINE_LINK.sub(r"\1", text))
        count = len(WORDS.findall(text))
        if count:
            paragraphs += 1
            if not preference.min_words <= count <= preference.max_words:
                findings.append({
                    "line": start, "words": count,
                    "kind": "short" if count < preference.min_words else "long",
                    "excerpt": text[:144] + ("…" if len(text) > 144 else ""),
                })
        block.clear()

    for number, line, fenced in prose_lines(source):
        if fenced or not line.strip() or HEADING.match(line) or DIVIDER.match(line) or SETEXT.match(line):
            if not fenced and len(block) == 1 and SETEXT.match(line):
                block.clear()
            finish()
            skip = False
        elif TABLE_RULE.match(line):
            block.clear()
            skip = True
        elif NON_PROSE.match(line):
            finish()
            skip = True
        elif not skip:
            if not block:
                start = number
            block.append(line.strip())
    finish()
    return {"paragraphs": paragraphs, "findings": findings}
