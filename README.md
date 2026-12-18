# Novela

**Your story, your files, your models.**

Novela is an open-source writing workspace being built for authors who want to collaborate with AI while keeping creative control over their stories. Its design puts manuscripts, outlines, and the Story Bible in ordinary Markdown files, with explicit control over what context reaches the model and which proposed changes become part of the manuscript.

The author directs the plot and owns the canon. The model drafts prose. Novela assembles context and manages documents.

> **Status: First writing view implemented.** Open a configured workspace, read chapters and outlines, preview draft requests, review streamed candidates, and explicitly accept a completed draft. The workflow uses the local FastAPI backend.

## Why Novela?

Writing a novel with AI needs more than a prompt box. Authors need to know which references the model received, keep later events out of earlier scenes, compare proposed revisions, and preserve the manuscript when a generation fails.

Novela is designed around a few clear principles:

- **Portable files.** Chapters, lore, and writing directives remain readable in a normal text editor.
- **Visible context.** Choose reference files and inspect the complete application-generated request before sending it. Missing references and oversized requests should surface explicitly, without silent truncation.
- **Author-controlled canon.** Chapter order and explicit metadata determine context eligibility. Generated prose does not automatically become canon.
- **Deliberate edits.** Drafts are saved as candidates. The author decides whether to accept, reject, or copy them.
- **Explicit model and spending choices.** Bring your own API key, choose a model, and inspect available usage and estimated costs. No silent model substitution or automatic paid retries.

## Planned MVP

| Area | Planned behavior |
| --- | --- |
| Workspaces | Open or create independent novel folders, with one active workspace and one generation at a time. |
| Chapter editor | Write Markdown, edit outlines, insert and reorder chapters, and lock approved manuscripts. |
| Story Bible | Maintain characters, lore, locations, relationships, and writing directives as Markdown files. |
| Context preview | Select references, check chapter and canon eligibility, and review the ordered sources, request parameters, and estimated token usage. |
| Drafting | Generate a new draft from an approved outline, continue a manuscript, or revise a selected passage. |
| Candidate review | Accept or reject generated text; preserve previous versions and reject stale replacements. |
| Run tracking | Stream output, preserve partial drafts on failure, and record status, elapsed time, model, usage, and estimated cost when available. |
| Providers | Start with Venice and a manually configured OpenAI-compatible endpoint through a small shared client. Compatibility will be verified during implementation. |

The MVP targets a single author working locally. It does not include autonomous agents, automated lore extraction, a vector database, cloud accounts, collaborative editing, or image, audio, and video generation.

## Intended writing workflow

1. Open a novel folder and choose a chapter.
2. Write or revise the outline, including required scene outcomes and canon facts.
3. Select the relevant characters, lore, earlier chapters, and writing directives.
4. Preview the request, model settings, context size, and estimated cost.
5. Generate a candidate draft, continuation, or revision.
6. Review the result and accept only the changes you want.
7. Update approved lore and continuity notes deliberately, then lock the chapter when ready.

Context validation supports the author's decisions; it does not guarantee prose quality or eliminate continuity errors. Editorial review remains part of the workflow.

## Planned architecture

| Layer | Design |
| --- | --- |
| Frontend | React, TypeScript, and Vite, starting with a Markdown editor and preview. |
| Backend | Python and FastAPI, responsible for file operations, context assembly, provider requests, and draft acceptance. |
| Story storage | Markdown files with YAML front matter; no SQL or vector database. |
| Run storage | Small local JSON records and candidate Markdown files. |
| Inference | Author-configured API providers, with secrets resolved only in the Python process. |

During development, Vite and FastAPI will run as separate local processes. The planned production setup can serve the compiled frontend through FastAPI. The application is intended to bind to localhost by default.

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
      outline.md
      notes.md
  runs/                       # Local request records and candidate drafts
```

Keep private novel folders outside this public repository. Git will be optional for manuscript version history.

## Getting started

The offline CLI preview requires Python 3.11 or newer. From the repository root on Windows PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e './backend[dev]'
.\.venv\Scripts\novela.exe preview examples/sample-novel lantern
```

On Linux or macOS:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e './backend[dev]'
.venv/bin/novela preview examples/sample-novel lantern
```

The `dev` extra installs pytest. The CLI uses PyYAML, and `python -m app preview ...` is an alternative entry point.

The JSON output contains all assembled messages, an ordered file manifest, source hashes, approximate sizes, and warnings. Files are never modified. To display an author-chosen model ID and check an author-supplied capacity, add `--model YOUR_MODEL_ID --context-capacity 32768 --max-completion-tokens 2048`. The ID and capacity are not queried or verified. There is no default model or price. Select optional preferences explicitly with `--model-profile memory/model-profiles/plain-prose.md`.

Add `--provider venice --model YOUR_MODEL_ID` to the preview command for the Venice endpoint and complete streaming request body, including `venice_parameters.include_venice_system_prompt: false`. The preview stays offline and requires no key.

Exit codes: `0` means a valid preview was produced (review warnings), `1` means the estimated budget exceeds capacity (the complete preview is still printed), and `2` means validation or argument failure. Unknown capacity is prominently warned about. Token estimates use UTF-8 bytes divided by four and are not a model-specific guarantee. No text is silently truncated.

### Local writing view and API

Set `NOVELA_WORKSPACES` to existing novel folders outside the repository. Separate multiple paths with a semicolon on Windows or a colon on Linux and macOS. Use a private workspace or a copy of the fictional sample when testing acceptance.

```powershell
.\.venv\Scripts\python.exe -m pip install -e './backend[dev,server]'
$env:NOVELA_WORKSPACES = 'D:\Novels\MyNovel'
.\.venv\Scripts\python.exe -m uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8001
```

`GET /api/workspaces` lists configured folders. Open one with its returned ID using `POST /api/workspaces` and a JSON body containing `workspace_id`. Workspace reads and preview work offline. Catalog refresh and approved generation use the configured provider and require `VENICE_API_KEY` for Venice. The [API contract](docs/TechDoc.md#implemented-local-api) describes review and acceptance.

In a second terminal, use Node.js 20.19+ on the 20.x line or Node.js 22.12 and newer. Run the frontend from the repository root.

```sh
npm --prefix frontend ci
npm --prefix frontend run dev
```

Open [Novela on loopback](http://127.0.0.1:5173). Vite forwards the app's API requests to FastAPI on port 8001. Choose a workspace and chapter. In **Manuscript**, use **Edit chapter** to change the Markdown and enter one workspace-relative context path per line. **Save chapter** updates the manuscript and its context selection. Locked chapters are read-only.

Enter an exact model ID or use **Refresh models**. **Preview request** works offline and shows the ordered context sources and full outbound JSON. **Approve and generate** sends the request to the configured provider. Use **Compare** to review the candidate next to the manuscript, then **Accept into manuscript** to replace the text and preserve its previous version. **Stop stream** closes the local stream on a best-effort basis. Use **Reload candidate** to check the saved status of a run already shown in the view.

Chapter and outline views display Markdown source. Edit the selected references in the chapter's front matter, then prepare a new preview. Keep `VENICE_API_KEY` in the backend environment. The frontend does not need a key for workspace reads or preview. Run `npm --prefix frontend run build` to type-check and bundle the frontend.

With the `dev` and `server` extras installed, run tests from `backend/`.

```powershell
cd backend
..\.venv\Scripts\python.exe -m pytest
```

On Linux/macOS use `../.venv/bin/python -m pytest` from the same directory. The tests use temporary copies of the fictional sample. Symlink tests skip explicitly if the host does not allow symlink creation; Windows junction tests also cover redirected directory boundaries.

See [TechDoc.md](docs/TechDoc.md) for the v0.2 architecture and the Phase A schema decisions, and [Progress.md](docs/Progress.md) for actual test results and remaining work.

The repository currently contains:

```text
backend/
  app/          # Workspace loading, context preview, CLI, and provider client
  tests/        # Fictional, offline unit and CLI tests
  pyproject.toml
docs/
  TechDoc.md    # v0.2 baseline and Phase A schema decisions
  Progress.md   # Implementation status and verification evidence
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
