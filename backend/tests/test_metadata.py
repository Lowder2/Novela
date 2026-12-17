import pytest

from app.metadata import WorkspaceError, parse_markdown


def test_preserves_unknown_metadata_and_exact_body():
    text = '\ufeff---\r\ntitle: "The lamp"\r\nextra:\r\n  tags: [one, two]\r\n---\r\n\r\n# Scene\r\n---\r\n'
    document = parse_markdown(text)
    assert document.metadata == {"title": "The lamp", "extra": {"tags": ["one", "two"]}}
    assert document.body == "\r\n# Scene\r\n---\r\n"
    assert len(document.sha256) == 64


@pytest.mark.parametrize("text", [
    "No front matter", "---\ntitle: Test", "---\n---\n", "---\n- list\n---\n",
    "---\na: [broken\n---\n", "---\na: 1\na: 2\n---\n",
    "---\nnested: {a: 1, a: 2}\n---\n", "---\n42: invalid\n---\n",
    "---\na: &a [*a]\n---\n", "---\na: !!python/object/apply:os.system [echo unsafe]\n---\n",
])
def test_rejects_unsafe_or_ambiguous_front_matter(text):
    with pytest.raises(WorkspaceError):
        parse_markdown(text)


def test_yaml_error_does_not_echo_story_text():
    with pytest.raises(WorkspaceError) as error:
        parse_markdown("---\nprivate_text: [SECRET_STORY\n---\n", "test.md")
    assert "SECRET_STORY" not in str(error.value)
