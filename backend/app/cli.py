"""Offline context preview entry point."""

import argparse
import json
import sys

from pydantic import ValidationError

from .character_profiles import ProfileChoice
from .context import build_context
from .metadata import WorkspaceError
from .providers import ProviderError
from .venice import VeniceProvider


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="novela", description="Local Novela workspace tools; no API calls")
    commands = parser.add_subparsers(dest="command", required=True)
    preview = commands.add_parser("preview", help="Print a complete draft context preview as JSON")
    preview.add_argument("workspace")
    preview.add_argument("chapter_id")
    preview.add_argument("--instruction", help="Writing instruction; required with --draft-mode quick")
    preview.add_argument("--draft-mode", choices=("quick", "structured"), help="Use quick for instruction-led drafting. Explicit or inherited structured mode retains legacy approved constraints.")
    preview.add_argument("--target-words", type=int, default=1000)
    preview.add_argument("--model-profile")
    preview.add_argument("--model", help="Explicit model ID; required with --provider, never queried by preview")
    preview.add_argument("--provider", choices=("venice",), help="Show the provider's exact streaming request body offline")
    preview.add_argument("--max-completion-tokens", type=int, help="Explicit output ceiling for this offline preview")
    preview.add_argument("--context-capacity", type=int, help="Author-supplied model capacity; not queried")
    preview.add_argument("--safety-margin", type=int, default=256)
    context = preview.add_mutually_exclusive_group()
    context.add_argument("--context", action="append", dest="context_paths", metavar="PATH",
                         help="Select a reference explicitly; may be repeated")
    context.add_argument("--no-context", action="store_const", const=[], dest="context_paths",
                         help="Use an explicitly empty chapter reference selection")
    preview.add_argument("--profile", action="append", default=[], metavar="JSON",
                         help="Request-only detail selection, with path, fields and optional outfit")
    args = vars(parser.parse_args(argv))
    args.pop("command")
    root = args.pop("workspace")
    provider = args.pop("provider")
    try:
        args["profiles"] = [ProfileChoice.model_validate_json(item) for item in args.pop("profile")]
        result = build_context(root, **args)
        if provider == "venice":
            prepared = VeniceProvider().prepare_completion(**result["request_preview"])
            result["request_preview"] = prepared.payload()
            result["provider_url"] = prepared.url
    except (WorkspaceError, ProviderError, ValidationError) as exc:
        print(f"novela: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 1 if result["budget"]["status"] == "exceeded" else 0


if __name__ == "__main__":
    raise SystemExit(main())
