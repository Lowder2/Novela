import pytest

from app.author_tools import ImportPart, ParagraphRhythm, paragraph_report, split_manuscript
from app.metadata import WorkspaceError
from app.workspace import Workspace


@pytest.mark.parametrize(("mode", "source", "titles"), [
    ("chapter-line", "Chapter One\nFirst.\n\nChapter Two: Return\nSecond.", ["Chapter One", "Chapter Two: Return"]),
    ("heading-2", "## One\nFirst.\n### Heading within chapter\n\n## Two ##\nSecond.", ["One", "Two"]),
    ("single", "# Merely a heading\r\nFirst.\r\n", ["Imported chapter"]),
    ("heading-1", "Text with no headings.\n", ["Imported chapter"]),
    ("heading-1", "<!--\n# Hidden\n-->\n# One\nFirst.\n# Two\nSecond.", ["Opening material", "One", "Two"]),
])
def test_import_boundaries_keep_all_source_text(mode, source, titles):
    parts = split_manuscript(source, mode)
    assert [part.title for part in parts] == titles
    assert "".join(part.body for part in parts) == source


def test_style_counts_wrapped_prose_and_skips_markdown_scaffolding():
    report = paragraph_report(
        "Section\n=======\n\n> A block quote.\nA quote continuation.\n\n"
        "| Name | Color |\n| --- | --- |\n| Lantern | Amber |\n\n"
        "<!-- A long comment\nwith a second line. -->\n\n[One link](https://example.com/a-long-url).\n"
        "Still speaking.\n\n***\n\nOne.",
        ParagraphRhythm(enabled=True, min_words=4, max_words=5),
    )
    assert report["paragraphs"] == 2
    assert len(report["findings"]) == 1
    assert report["findings"][0]["excerpt"] == "One."


def test_import_rolls_back_all_new_chapters_if_order_cannot_be_saved(workspace, monkeypatch):
    before = {path.relative_to(workspace): path.read_bytes() for path in workspace.rglob("*.md")}
    loaded = Workspace(workspace)

    def fail(_fields):
        raise WorkspaceError("Project metadata changed.")

    monkeypatch.setattr(loaded, "update_project", fail)
    with pytest.raises(WorkspaceError, match="metadata changed"):
        loaded.import_chapters([ImportPart("First", "First body.", 1), ImportPart("Second", "Second body.", 4)], 1)
    assert before == {path.relative_to(workspace): path.read_bytes() for path in workspace.rglob("*.md")}
    assert {path.name for path in (workspace / "chapters").iterdir()} == set(loaded.order)
