# Novela — development progress

Date: 2026-12-17

## Current state
Architecture baseline: TechDoc v0.2, with concrete Phase A schema choices recorded in its implementation addendum. The file/context foundation and offline preview CLI are implemented and tested. Provider integration, HTTP routes, generation, draft persistence and the frontend are not implemented. No live or billable API request has been made.

## Decisions
- Python/FastAPI backend; React/TypeScript/Vite frontend.
- Markdown workspaces with YAML front matter, explicit chapter context, and JSON run records; no database.
- Venice first; provider-agnostic boundary; author-controlled prompts and draft acceptance.
- Private author workspaces outside the public repository. MIT is selected in TechDoc v0.2 and the existing LICENSE; the initial progress note describing licensing as pending was stale.
- Python 3.11+; PyYAML runtime dependency, pytest development extra, FastAPI/Uvicorn optional server extra for the deferred HTTP milestone. No provider SDK dependency yet.
- Draft-only context preview, canonical POSIX relative paths, strict canon/timeline checks with no override mechanism yet. Explicit outline approval, scene outcome and fixed facts are required for the selected target.
- Preserve selection order within defined sections, deduplicate exact paths, retain complete source text, and expose file hashes and approximate UTF-8 byte-based token estimates. Unknown or oversized capacity is surfaced; no silent truncation.

## Next milestone
Review the fictional sample's preview and the documented schema/timeline semantics. Run the symlink cases on a host with symlink permission (or Linux/macOS) before treating all platform boundary tests as verified. After that review, choose a separately authorized milestone; the broader architecture's next slice is a thin provider boundary tested with mocked responses. Do not begin provider or frontend work under the current task. Live inference always requires separate explicit approval.

## Session log
- Initial handoff: architecture documented; awaiting repository initialization and first implementation report.
- 2026-12-17, Phase A foundation: inspected the existing Git repository and read AGENTS.md, TechDoc.md v0.2 and Progress.md in full before implementing. The two design/progress documents were at the repository root, so moved their existing contents into `docs/` as required. Preserved the existing untracked AGENTS.md and progress history. No commit, push or remote publication was performed.
- Added `backend/pyproject.toml`, the `app` package, and unit/CLI tests. The backend parses safe YAML front matter, validates required workspace metadata, confines paths to the workspace, and builds deterministic draft context from explicit selections.
- Added `examples/sample-novel/` with wholly fictional harbor scenes, lore, selected directives, optional preferences, chapter notes and outlines. Added `.env.example`, a frontend directory placeholder, nested run-directory ignores, and runnable README instructions.
- Preview JSON contains complete messages, source ordering, SHA-256 hashes, size estimates, target/action details, scene outcome, fixed facts and budget warnings. The CLI has no file writes or provider calls. Tests verify sample files remain byte-for-byte unchanged.
- The normal execution sandbox failed before launching commands (`helper_unknown_error: setup refresh had errors`). Authorized repository commands and tests succeeded using elevated execution.
- Added a blank `VENICE_API_KEY` entry to `.env.example` for the future provider milestone. The offline preview requires no key.

## Verification (actual commands and results)

Environment: Windows, Python 3.11.3 in repository-local `.venv`; PyYAML 6.0.5 and pytest 9.2.0. The optional server dependencies were not installed or exercised.

- From repository root: `python -m venv .venv` — succeeded.
- From repository root: `.\.venv\Scripts\python.exe -m pip install -e './backend[dev]'` — succeeded; editable package and console script installed.
- First test run from `backend/`: `..\.venv\Scripts\python.exe -m pytest` — **85 passed, 2 skipped** in 2.55 seconds.
- After additional validation and Windows junction regressions, same test command — **91 passed, 2 skipped** in 4.24 seconds (93 collected). The two skipped real symlink tests require a privilege this host lacks (WinError 1314). Both Windows junction tests passed, covering outside-root escapes and redirected paths inside the root.
- `.\.venv\Scripts\python.exe -m pip check` — passed, no broken requirements.
- `.\.venv\Scripts\novela.exe --help` — passed; installed `preview` command is available.
- Installed-console smoke test: `.\.venv\Scripts\novela.exe preview examples/sample-novel lantern` — exit 0, valid complete JSON with seven selected sources. Estimated input: 901 tokens; reserved completion: 2,048; safety margin: 256; estimated total: 3,205. Capacity is unknown and warned about. A Python subprocess wrapper parsed the output and verified SHA-256 snapshots of every sample file were unchanged.
- `git diff --check` — passed (Git emitted only its existing Windows LF/CRLF normalization notices). Working-tree inventory and README documentation links were checked. `git check-ignore .venv examples/sample-novel/runs/test/request.json .env .env.example` confirmed the environment, nested run records and local secrets are ignored while `.env.example` remains trackable.
- Environment template follow-up: `rg -n '^VENICE_API_KEY=$' .env.example` confirmed the blank entry. `git check-ignore -q` confirmed `.env` is ignored and `.env.example` is trackable. Application tests were not rerun for this configuration example change.
- Pull request preparation: `..\.venv\Scripts\python.exe -m pytest -q` from `backend/` passed with **91 passed, 2 skipped** in 4.23 seconds. The same Windows privilege restriction prevented the two real symlink tests from running.

Coverage includes safe/malformed YAML, unknown metadata preservation, required field types, exact body retention, explicit selection and ordering, deduplication, missing references, Windows/POSIX traversal and drive/UNC/alternate-stream paths, junction escapes, canon/timeline eligibility, first-chapter and reordered-ID boundaries, original/candidate handling, outline approval, missing directives, model-profile opt-in, size warnings without truncation, changed hashes, read-only behavior, and CLI JSON/error/exit-code behavior.

## Blockers / open decisions
- Authenticated Venice model availability, pricing and direct generation behavior remain unverified.
- Public project name availability and third-party release review remain open; MIT is already selected.
- Two real symlink tests remain unverified on this Windows host; Windows junction equivalents passed. Linux/macOS setup instructions have not been executed here.
- Token estimates are approximate; model catalog capacity validation, exact outbound transport payload, confirmation and source-hash revalidation remain deferred with provider work.
- Editing, metadata serialization, continue/revise actions, eligibility overrides, run records, generation streaming, candidate acceptance, lock/stale-write protection and HTTP/frontend flows are outside this milestone.
