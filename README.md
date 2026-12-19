# Novela

**Your story, your files, your models.**

Novela is an open-source writing workspace being built for authors who want to collaborate with AI while keeping creative control over their stories. Its design puts manuscripts, outlines, and the Story Bible in ordinary Markdown files, with explicit control over what context reaches the model and which proposed changes become part of the manuscript.

The author directs the plot and owns the canon. The model drafts prose. Novela assembles context and manages documents.

> **Status: Local writing MVP.** Create or open a novel, edit chapters and story references, and review streamed drafts, continuations and passage revisions. The private writing pilot is the next step.

## Why Novela?

Writing a novel with AI needs more than a prompt box. Authors need to know which references the model received, keep later events out of earlier scenes, compare proposed revisions, and preserve the manuscript when a generation fails.

Novela is designed around a few clear principles:

- **Portable files.** Chapters, lore, and writing directives remain readable in a normal text editor.
- **Visible context.** Choose reference files and inspect the complete application-generated request before sending it. Missing references and oversized requests should surface explicitly, without silent truncation.
- **Author-controlled canon.** Chapter order and explicit metadata determine context eligibility. Generated prose does not automatically become canon.
- **Deliberate edits.** Drafts are saved as candidates. The author decides whether to accept, reject, or copy them.
- **Explicit model and spending choices.** Bring your own API key, choose a model, and inspect available usage and estimated costs. No silent model substitution or automatic paid retries.

## MVP features

| Area | Behavior |
| --- | --- |
| Workspaces | Open or create independent novel folders, with one active workspace and one generation at a time. |
| Chapter editor | Write Markdown, manage optional notes, insert and reorder chapters, and lock approved manuscripts. |
| Story Bible | Maintain characters, lore, locations, relationships, and writing directives as Markdown files. |
| Context preview | Select references, check chapter and canon eligibility, and review the ordered sources, request parameters, and estimated token usage. |
| Drafting | Generate a new draft from a writing instruction, continue a manuscript, or revise a selected passage. |
| Candidate review | Accept or reject generated text; preserve previous versions and reject stale replacements. |
| Run tracking | Stream output, preserve partial drafts on failure, and record status, elapsed time, model, usage, and estimated cost when available. |
| Providers | Start with Venice and a manually configured OpenAI-compatible endpoint through a small shared client. Custom endpoints use manually configured model capabilities. |

The MVP targets a single author working locally. It does not include autonomous agents, automated lore extraction, a vector database, cloud accounts, collaborative editing, or image, audio, and video generation.

## Intended writing workflow

1. Open a novel folder and choose a chapter.
2. Write the instruction using prose, scene beats, or a description of what should happen.
3. Select the relevant characters, lore, earlier chapters, and writing directives.
4. Preview the request, model settings, context size, and estimated cost.
5. Generate a candidate draft, continuation, or revision.
6. Review the result and accept only the changes you want.
7. Update approved lore and continuity notes deliberately, then lock the chapter when ready.

Context validation supports the author's decisions; it does not guarantee prose quality or eliminate continuity errors. Editorial review remains part of the workflow.

## Architecture

| Layer | Design |
| --- | --- |
| Frontend | React, TypeScript, and Vite, starting with a Markdown editor and preview. |
| Backend | Python and FastAPI, responsible for file operations, context assembly, provider requests, and draft acceptance. |
| Story storage | Markdown files with YAML front matter; no SQL or vector database. |
| Run storage | Small local JSON records and candidate Markdown files. |
| Inference | Author-configured API providers, with secrets resolved only in the Python process. |

Run FastAPI on loopback to serve the compiled frontend and API in one process. For frontend development, Vite can run separately with an API proxy.

The proposed novel folder format is independent of the application repository:

```text
my-novel/
  project.md                  # Project metadata and chapter order
  bible/
    characters/
    lore/
    locations/
    relationships/
  directives/                 # Writing style and canon rules
  memory/                     # Author-approved feedback and model profiles
  chapters/
    ch-001/
      manuscript.md
      notes.md
  runs/                       # Local request records and candidate drafts
```

Keep private novel folders outside this public repository. Git will be optional for manuscript version history.

## Getting started

The offline CLI preview requires Python 3.11 or newer. From the repository root on Windows PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e './backend[dev]'
.\.venv\Scripts\novela.exe preview examples/sample-novel lantern --draft-mode quick --instruction 'Raise the lantern when the ship approaches.'
```

On Linux or macOS:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e './backend[dev]'
.venv/bin/novela preview examples/sample-novel lantern --draft-mode quick --instruction 'Raise the lantern when the ship approaches.'
```

The `dev` extra installs pytest. The CLI uses PyYAML, and `python -m app preview ...` is an alternative entry point. Use `--draft-mode quick` with your instruction on older workspaces. Existing CLI commands that inherit Structured Draft or explicitly request it still include approved outline constraints and show a compatibility warning.

The JSON output contains all assembled messages, an ordered file manifest, source hashes, approximate sizes, and warnings. Files are never modified. To display an author-chosen model ID and check an author-supplied capacity, add `--model YOUR_MODEL_ID --context-capacity 32768 --max-completion-tokens 2048`. The ID and capacity are not queried or verified. There is no default model or price. Select optional preferences explicitly with `--model-profile memory/model-profiles/plain-prose.md`.

Add `--provider venice --model YOUR_MODEL_ID` to the preview command for the Venice endpoint and complete streaming request body, including `venice_parameters.include_venice_system_prompt: false`. The preview stays offline and requires no key.

Exit codes: `0` means a valid preview was produced (review warnings), `1` means the estimated budget exceeds capacity (the complete preview is still printed), and `2` means validation or argument failure. Unknown capacity is prominently warned about. Token estimates use UTF-8 bytes divided by four and are not a model-specific guarantee. No text is silently truncated.

### Local writing view and API

Install Python 3.11+ and Node.js 20.19+ on the 20.x line or Node.js 22.12 and newer. From the repository root on Windows, after creating the virtual environment:

~~~powershell
.\.venv\Scripts\python.exe -m pip install -e './backend[dev,server]'
npm --prefix frontend ci
npm --prefix frontend run build
.\.venv\Scripts\python.exe -m uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8001
~~~

Open **Settings** to choose where Novela creates and discovers its novel folders. The default is `C:\Users\<Username>\Documents\Novela` on Windows and `~/Documents/Novela` on macOS and Linux. Novela creates the folder when you create your first novel there. To add an existing Markdown workspace from elsewhere, set `NOVELA_WORKSPACES` in the backend environment or the repository root's `.env`. Separate multiple paths with semicolons on Windows or colons on macOS and Linux. On macOS and Linux use `.venv/bin/python` for the Python commands above. Use a copy of the fictional sample for testing.

Open [Novela on loopback](http://127.0.0.1:8001). For frontend development, run `npm --prefix frontend run dev` with the API running on port 8001, then open [the Vite development view](http://127.0.0.1:5173).

1. Novela reopens your last workspace on startup. When it is unavailable or you have yet to open one, the workspace picker lets you open an existing novel or choose **New workspace**. In the chapter list, **+ Add chapter** inserts after the selected chapter. **+ Add chapter at end** appends to the novel. Use the arrows or drag a chapter title to change its position.
2. Edit the manuscript and use **Choose chapter context** to select eligible files. **Selected paths and order** lets you adjust the order and remove missing references. In the draft panel, **Advanced draft settings → Workspace files** opens existing Markdown files. **Shared writing directives** in the same menu selects approved instructions for drafting, continuing and revising across the novel.
3. Choose **Draft chapter**, **Continue manuscript** or **Revise a passage** and enter your instruction. For revision, highlight the passage in the manuscript field. If there is an older outline, **Use as instruction** previews its contents and constraints before you replace your current instruction.
4. Choose the model and select **Preview request** to inspect the sources, size and full provider payload. Lock a manuscript to protect it from edits and candidate acceptance.
5. **Approve and generate** sends the displayed request and may incur charges. In **Compare**, review the candidate and explicitly accept or reject it. **Stop stream** requests cancellation and can wait until the provider sends data or times out. Previous runs appear under **Saved candidates**. **Copy all** copies the complete Markdown from the manuscript or candidate.

To remove a chapter, open its manuscript, choose **Delete chapter** and confirm. Unlock it first and keep at least one chapter in the novel. Resolve any references listed by Novela before retrying. For manual recovery, the chapter folder stays in place. Close Novela and add its folder ID back to the chapter_order list in project.md at the original position.

To check paragraph length locally, open **Author preferences** beside **Target words**, enable paragraph rhythm checks, and save the preferred range for this novel.

### Provider configuration

Enter your Venice API key in **Settings**. Novela saves it and the workspace folder to the root `.env` file and applies both immediately. The settings dialog shows only whether a key is configured. A blank field keeps the configured key unless you select **Remove configured key**. For settings managed in the dialog, saved `.env` values take precedence over the startup environment. Workspace editing and request preview work offline. After restoring a workspace or changing the key, use **Refresh** beside the model field to load the catalog.

**Enable completion token limits** is off by default. Previews show **Provider-managed completion budget** and include a potential maximum token cost when the model's context capacity and rates are known. This scenario prices the full context window at the highest listed token rate. When you enable limits, the global ceiling applies unless a workflow specifies an override. Novela saves the global preference and default in the local `.env`, keeps saved ceilings when disabled, and requires a fresh preview after a setting change. **Target words** remains an advisory writing instruction in either mode.

For a custom endpoint, set `NOVELA_PROVIDER_URL` to its base URL including its API version path, `NOVELA_PROVIDER_MODEL` to the exact model ID, and `NOVELA_PROVIDER_CONTEXT_TOKENS` to its documented context capacity. `NOVELA_PROVIDER_KEY_ENV` names the environment variable holding the key. Remote endpoints require HTTPS and a configured key variable. A loopback HTTP endpoint can run without authentication. Set `NOVELA_PROVIDER_TOKEN_FIELD=max_tokens` if the endpoint uses the older token field, and `NOVELA_PROVIDER_STREAM_USAGE=true` if it accepts the streaming usage option. Restart FastAPI after changing settings.

### Backups

Back up the entire novel directory separately from the code repository. Manuscript saves keep previous versions under `chapters/<id>/.novela-revisions/`, and accepted generations keep the previous version at `runs/<id>/previous.md`. To restore a version, close Novela, keep a copy of the current manuscript, and copy the desired snapshot to the chapter's `manuscript.md`. Run directories can contain manuscript text and optionally retained request payloads.

With the `dev` and `server` extras installed, run tests from `backend/`.

```powershell
cd backend
..\.venv\Scripts\python.exe -m pytest
```

On Linux/macOS use `../.venv/bin/python -m pytest` from the same directory. The tests use temporary copies of the fictional sample. Symlink tests skip explicitly if the host does not allow symlink creation; Windows junction tests also cover redirected directory boundaries.

See [TechDoc.md](docs/TechDoc.md) for the architecture and file contracts, and [Performance-Benchmark.md](docs/Performance-Benchmark.md) for the offline performance baseline.

The repository currently contains:

```text
backend/
  app/          # Workspace loading, context preview, CLI, and provider client
  tests/        # Fictional, offline unit and CLI tests
  pyproject.toml
docs/
  TechDoc.md    # v0.2 baseline and Phase A schema decisions
  Performance-Benchmark.md # Offline performance baseline
examples/
  sample-novel/ # Fictional Markdown/YAML workspace
frontend/       # React writing view and Vite development configuration
.env.example    # No keys or configuration needed for offline preview
AGENTS.md       # Repository contributor instructions
README.md
LICENSE         # MIT license
.gitignore      # Development artifacts and local data exclusions
```

## Roadmap

1. **First working path:** add a generic sample workspace, safe Markdown loading, deterministic context validation, a provider client, and mocked streaming tests; then perform an explicitly authorized live API smoke test.
2. **Usable editor:** build workspace selection, chapter editing, context preview, streaming generation, candidate review, locking, and local revisions.
3. **Release preparation:** evaluate a private writing pilot, document installation and backup/restore, verify provider compatibility, and review dependencies and public sample data.

The detailed implementation checklist and definition of done are in [TechDoc.md](docs/TechDoc.md).

## Privacy and API costs

The design keeps manuscripts and run records on your machine, but selected text sent to an external model provider leaves your machine. Provider privacy and retention policies still apply. Local storage does not mean offline inference.

API keys belong in environment variables or a local `.env` file, never in manuscripts, browser code, or committed logs. Full prompt retention is planned as an opt-in local setting. Keep credentials, unpublished manuscripts, and private run records out of issues and pull requests.

Inference costs depend on the provider, model, and usage. Novela's planned cost display is an estimate, and a local budget is not a provider-enforced spending limit. Unknown usage or prices should be shown as unknown.

## Contributing

Contributions are welcome. For substantial design changes, open an issue first to discuss how they fit the MVP.

1. Fork the repository.
2. Create a branch in your fork for a focused change.
3. Make your changes and update the relevant documentation. For application changes, include appropriate tests as the codebase develops.
4. Open a pull request against `Lowder2/Novela:main`, explaining the change and how you checked it.
5. Address review feedback; the maintainer handles the final merge.

Only [@Lowder2](https://github.com/Lowder2) has permission under the current rules to push directly or merge into `main`. Other contributors submit pull requests. Force pushes and deletion of `main` are blocked.

Use invented, non-sensitive story material in examples and tests.

## License

Novela is licensed under the [MIT License](LICENSE).
