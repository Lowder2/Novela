"""Extract bounded review findings from visible Markdown feedback."""

import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, StringConstraints, ValidationError

MAX_FINDINGS = 5
PRIORITIES = frozenset({"CRITICAL", "HIGH", "MEDIUM", "LOW"})
PROSE_PRIORITIES = frozenset({"KEEP", "WATCH", "CHANGE"})


class Finding(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    quote: Annotated[str, StringConstraints(min_length=1, max_length=1500)]
    priority: Literal["CRITICAL", "HIGH", "MEDIUM", "LOW", "KEEP", "WATCH", "CHANGE"]
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=900)]
    evidence: Annotated[str, StringConstraints(max_length=1500)]
    suggestion: Annotated[str, StringConstraints(max_length=900)]


_LABELS = {
    "priority": "priority",
    "passage": "quote", "exact passage": "quote", "manuscript passage": "quote",
    "exact manuscript passage": "quote", "quote": "quote",
    "editorial comment": "reason", "comment": "reason",
    "evidence": "evidence", "supporting evidence": "evidence",
    "suggested fix": "suggestion", "suggestion": "suggestion",
}
_HEADING = re.compile(r"^#{1,6}\s+(.+?)(?:\s+#+)?$")
_FINDING = re.compile(r"(?:\d+[.)]\s*)?finding\b(?:\s*#?\d+)?(?:\s*[:.\-–—].*)?", re.I)
_NUMBERED_HEADING = re.compile(r"\d+[.)](?:\s+.*)?")
_FENCE = re.compile(r"(`{3,}|~{3,})(.*)")
_BOLD_LABEL = re.compile(r"(\*\*|__)([^:*_]+?)(:?)\1\s*:?[ \t]*(.*)")
_NO_FINDINGS = re.compile(r"no (?:editorial )?findings(?: (?:were )?(?:found|identified))?[.!]?", re.I)
_REPORT_TITLES = {"review", "chapter review", "editorial review", "editorial findings", "review findings", "findings"}


def _unbold(text: str) -> str:
    if len(text) >= 4 and text[:2] in {"**", "__"} and text.endswith(text[:2]):
        return text[2:-2].strip()
    return text


def _label(text: str) -> tuple[str | None, str]:
    bold = _BOLD_LABEL.fullmatch(text)
    if bold:
        return _LABELS.get(bold[2].strip().casefold()), bold[4]
    name, _, value = _unbold(text).partition(":")
    return _LABELS.get(name.strip().casefold()), value.lstrip()


def _review_lines(raw: str) -> list[str]:
    lines = raw.replace("\r\n", "\n").split("\n")
    start = next((i for i, line in enumerate(lines) if line.strip()), len(lines))
    end = next((i for i, line in enumerate(reversed(lines)) if line.strip()), 0)
    lines = lines[start:len(lines) - end]
    fence = _FENCE.fullmatch(lines[0].strip()) if lines else None
    if fence and fence[2].strip().casefold() in {"", "markdown", "md"}:
        lines = lines[1:]
        if lines and _closes_fence(lines[-1].strip(), fence[1]):
            lines.pop()
    return lines


def _closes_fence(line: str, fence: str) -> bool:
    return len(line) >= len(fence) and not line.strip(fence[0])


def _field_text(lines: list[str]) -> str:
    return "\n".join(lines).strip("\n")


def extract_findings(raw: str, priorities: frozenset[str]) -> tuple[list[Finding], bool]:
    """Return independently validated findings and whether any feedback went unparsed."""
    lines = _review_lines(raw)
    findings = []
    fields: dict[str, list[str]] = {}
    field = fence = None
    in_finding = invalid = unparsed = explicit_empty = False

    def finish() -> None:
        nonlocal in_finding, invalid, field, unparsed
        if in_finding:
            values = {name: _field_text(value) for name, value in fields.items()}
            values["priority"] = _unbold(values.get("priority", "").strip()).upper()
            values.setdefault("evidence", "")
            suggestion = values.get("suggestion", "").strip()
            if _unbold(suggestion).casefold() == "none":
                values["suggestion"] = ""
            try:
                item = Finding.model_validate(values)
            except ValidationError:
                item = None
            if (invalid or fence or not suggestion or item is None or item.priority not in priorities
                    or not item.quote.strip() or len(findings) >= MAX_FINDINGS):
                unparsed = True
            else:
                findings.append(item)
        fields.clear()
        in_finding = invalid = False
        field = None

    for line in lines:
        text = line.strip()
        heading = _HEADING.fullmatch(text)
        title = _unbold(heading[1] if heading else text).rstrip(":")
        starts_finding = _FINDING.fullmatch(title) or (heading and _NUMBERED_HEADING.fullmatch(title))
        if fence is not None:
            if starts_finding:
                fence = None
                invalid = True
            else:
                fields[field].append(line)
                if _closes_fence(text, fence):
                    fence = None
                continue
        if starts_finding:
            finish()
            in_finding = True
            continue
        if not in_finding and _NO_FINDINGS.fullmatch(title):
            unparsed |= explicit_empty
            explicit_empty = True
            continue
        label, value = _label(re.sub(r"^[-*+]\s+", "", heading[1] if heading else text))
        if label:
            if label == "priority" and label in fields:
                finish()
            invalid |= label in fields
            in_finding = True
            field = label
            fields[field] = [value] if value else []
        elif field and (not heading or field in {"quote", "evidence"}):
            fields[field].append(line)
            marker = _FENCE.fullmatch(text)
            if marker:
                fence = marker[1]
        elif text and (in_finding or title.casefold() not in _REPORT_TITLES):
            finish()
            unparsed = True
    finish()
    if findings:
        return findings, unparsed or explicit_empty
    return findings, unparsed or not explicit_empty


def exact_quote(value: str, sources: tuple[str, ...]) -> str:
    """Remove presentation wrappers only when the resulting quote occurs verbatim."""
    candidates = [value]
    lines = value.split("\n")
    fence = _FENCE.fullmatch(lines[0].strip())
    if fence and len(lines) > 2 and _closes_fence(lines[-1].strip(), fence[1]):
        candidates.append("\n".join(lines[1:-1]))
    if all(not line.strip() or line.lstrip().startswith(">") for line in lines):
        candidates.append("\n".join(re.sub(r"^\s*> ?", "", line) for line in lines))
    for candidate in tuple(candidates):
        stripped = candidate.strip()
        if len(stripped) >= 2 and stripped[-1] == {'"': '"', "“": "”", "‘": "’", "`": "`"}.get(stripped[0]):
            candidates.append(stripped[1:-1])
    for candidate in candidates:
        if candidate.strip():
            for variant in dict.fromkeys((candidate, candidate.replace("\n", "\r\n"))):
                if any(variant in source for source in sources):
                    return variant
    return value
