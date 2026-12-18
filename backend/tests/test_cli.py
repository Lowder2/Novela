import json
import subprocess
import sys

from app.cli import main


def test_cli_outputs_complete_json(workspace, capsys):
    assert main(["preview", str(workspace), "lantern"]) == 0
    output = capsys.readouterr()
    assert output.err == ""
    assert json.loads(output.out)["manifest"][-1]["path"] == "chapters/lantern/outline.md"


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
