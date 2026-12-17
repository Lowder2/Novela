"""Offline context preview entry point."""

import argparse
import json
import sys

from .context import build_context
from .metadata import WorkspaceError


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="novela", description="Local Novela workspace tools; no API calls")
    commands = parser.add_subparsers(dest="command", required=True)
    preview = commands.add_parser("preview", help="Print a complete draft context preview as JSON")
    preview.add_argument("workspace")
    preview.add_argument("chapter_id")
    preview.add_argument("--instruction", default="Draft the chapter from its approved outline.")
    preview.add_argument("--target-words", type=int, default=1000)
    preview.add_argument("--model-profile")
    preview.add_argument("--model", help="Optional explicit model ID for display; not queried or verified")
    preview.add_argument("--max-completion-tokens", type=int, default=2048)
    preview.add_argument("--context-capacity", type=int, help="Author-supplied model capacity; not queried")
    preview.add_argument("--safety-margin", type=int, default=256)
    args = vars(parser.parse_args(argv))
    args.pop("command")
    root = args.pop("workspace")
    try:
        result = build_context(root, **args)
    except WorkspaceError as exc:
        print(f"novela: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 1 if result["budget"]["status"] == "exceeded" else 0


if __name__ == "__main__":
    raise SystemExit(main())
