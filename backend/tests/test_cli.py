import json
import subprocess
import sys

from app.cli import main


def test_cli_outputs_complete_json(workspace, capsys):
    assert main(["preview", str(workspace), "lantern"]) == 0
    output = capsys.readouterr()
    assert output.err == ""
    result = json.loads(output.out)
    assert result["manifest"][-1]["path"] == "chapters/lantern/outline.md"
    assert "Mira cannot swim." in result["request_preview"]["messages"][-1]["content"]
    assert any("Legacy Structured Draft" in warning for warning in result["warnings"])


def test_cli_quick_preview_on_legacy_workspace(workspace, capsys):
    args = ["preview", str(workspace), "lantern", "--draft-mode", "quick"]
    assert main(args) == 2
    assert "instruction must be nonempty" in capsys.readouterr().err
    instruction = "1. Lift the lantern.\n2. Wait for the ship."
    assert main(args + ["--instruction", instruction]) == 0
    result = json.loads(capsys.readouterr().out)
    message = result["request_preview"]["messages"][-1]["content"]
    assert json.loads(message.split("\n\nFinal assignment:\n")[-1])["instruction"] == instruction
    assert "chapters/lantern/outline.md" not in result["source_hashes"]


def test_cli_validation_error(workspace, capsys):
    assert main(["preview", str(workspace), "unknown"]) == 2
    output = capsys.readouterr()
    assert output.out == ""
    assert "Target chapter" in output.err
    assert "Traceback" not in output.err


def test_cli_budget_exit_code_retains_preview(workspace, capsys):
    assert main(["preview", str(workspace), "lantern", "--context-capacity", "1"]) == 1
    assert json.loads(capsys.readouterr().out)["budget"]["status"] == "exceeded"


def test_module_entry_point(workspace):
    result = subprocess.run([sys.executable, "-m", "app", "preview", str(workspace), "lantern"],
                            capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["chapter_id"] == "lantern"


def test_cli_can_preview_the_venice_request_offline(workspace, capsys, monkeypatch):
    monkeypatch.delenv("VENICE_API_KEY", raising=False)
    args = ["preview", str(workspace), "lantern", "--provider", "venice", "--model", "fictional-model"]
    assert main(args) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["provider_url"].endswith("/chat/completions")
    assert result["request_preview"]["model"] == "fictional-model"
    assert result["request_preview"]["stream"] is True
    assert result["request_preview"]["venice_parameters"] == {"include_venice_system_prompt": False}


def test_cli_venice_preview_requires_a_model(workspace, capsys):
    assert main(["preview", str(workspace), "lantern", "--provider", "venice"]) == 2
    assert "Select a model ID" in capsys.readouterr().err
