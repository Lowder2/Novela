from pathlib import Path
import shutil

import pytest
import yaml


SAMPLE = Path(__file__).resolve().parents[2] / "examples" / "sample-novel"


@pytest.fixture
def workspace(tmp_path):
    target = tmp_path / "novel"
    shutil.copytree(SAMPLE, target)
    return target


def write_document(root, path, metadata, body="Sample body.\n"):
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("---\n" + yaml.safe_dump(metadata, sort_keys=False) + "---\n" + body, encoding="utf-8")


def update_metadata(root, path, **changes):
    from app.metadata import parse_markdown

    document = parse_markdown((root / path).read_text(encoding="utf-8"))
    write_document(root, path, document.metadata | changes, document.body)
