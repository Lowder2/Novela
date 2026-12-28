# Novela
## MVP technical design | Markdown-first AI-assisted fiction workspace

| Field | Value |
| --- | --- |
| Version | 0.2 |
| Date | 17 December 2026 |
| Scope | Local-first, single-author application; multiple independent novel folders |
| Backend | Python / FastAPI |
| Frontend | React + TypeScript + Vite (Node.js tooling) |
| Storage | Markdown collections with YAML front matter |
| Inference | Bring your own API key; Venice first, custom OpenAI-compatible endpoints |
| Status | v0.2 architecture baseline. Local MVP implemented for hands-on evaluation. |
| Distribution | Public open-source repository; MIT license selected |

## 1. Objective

Build Novela as a lightweight writing environment for authors collaborating with AI. Retain useful features of WriteWithPaige (chapter editor, Story Bible, directives, generation and revision), while making application-side context, prompts, spending and file operations explicit. Estrusal is the first private production workspace, not a dependency of the application. Other authors should be able to open their own folders and use their own model providers.

**Product promise:** Your story, your files, your models. The author directs the plot and owns the canon; the model drafts prose; the application assembles context and manages documents deterministically. Novela is not an autonomous book generator.

### Design evidence from the benchmarks

| Observation | Novela response |
| --- | --- |
| Models differed in dialogue, narration and adherence to the same outline | Editable per-model writing profiles; no universal hidden style rules |
| Pinned references were truncated in the existing framework | Explicit chapter context, visible source sizes, no silent truncation |
| Later story events leaked into an earlier hypothetical chapter | Author-defined chapter ordering and context eligibility |
| A generation attempted unintended document operations | Backend owns target and operation; model returns text only |
| Six mystery drafts contained causal inconsistencies | Author can specify causal outcomes in the instruction; editorial review remains human-led |
| Direct-model and platform results differed | Log outbound parameters, compare with controlled ordinary-fiction benchmarks |

These observations motivate the design, but do not isolate the effects of model variants, framework prompts, personalization or sampling. No claim is made that Novela will automatically improve prose quality or eliminate continuity errors.

### MVP boundaries

- Open or create multiple novel folders, one active workspace and one generation at a time.
- Create, edit, insert and reorder chapters; edit Markdown lore and writing directives.
- Attach named context files to a chapter; preview the complete outbound request.
- Select a text model, generate a draft, continue or revise selected text; accept manually.
- Track run status, elapsed time, word count, token usage and estimated cost.
- Venice is the first tested provider. Support a manually configured OpenAI-compatible endpoint through the same thin client; additional provider adapters only when needed.
- No SQL, SQLite, vector database, embeddings, autonomous agents, queues, background worker service, unattended lore extraction, cloud accounts, subscriptions or hosted manuscript service. Authors can explicitly request analysis for Story Bible migration and for selected local PNG, JPEG, and WebP character references. Image generation, image editing, and audio and video tooling remain outside the MVP. Provider terms and model capabilities still apply.

### Open-source direction

Build for our own writing first, then release a generic application with a small fictional sample workspace, setup instructions and tests. MIT is the selected license for independently developed code; see LICENSE and review third-party dependencies and notices before release. Existing open-source tools are design references, not code dependencies by default. Repository research was preliminary, not a source-code or license audit. Novela is the selected project name; public name/package/trademark availability has not been checked.

## 2. Venice API research

API research retained from v0.1 (17 December 2026). See section 12 for documentation links. No new authenticated verification in this revision. The public docs describe the API contract, not the authenticated catalog available to this account.

| API | Role in MVP | Priority |
| --- | --- | --- |
| `POST /chat/completions` | Generate prose or perform a requested revision | Required |
| `GET /models` | Discover model IDs, availability, capabilities, context and prices | Required |
| `GET /api_keys/rate_limits` | Show account access/rate-limit information when permitted | Useful |
| `GET /billing/balance` | Display available API funding when permitted | Useful |
| `GET /billing/usage` | Reconcile local run costs with provider billing (beta) | Later |

Base URL: `https://api.venice.ai/api/v1`. Authenticate using a Bearer API key in the Python process. The standard OpenAI Python SDK can target this endpoint. Streaming chat completions suit lengthy drafts; consume text deltas and handle terminal usage records. The application chooses the exact model rather than assuming a particular model name will always be available. [1–3, 7–9]

### Request and model capabilities

| Field | Design decision |
| --- | --- |
| `model` | Exact catalog ID, explicitly chosen; do not silently switch |
| `messages` | App-defined writing instructions plus selected reference material and assignment |
| `venice_parameters.include_venice_system_prompt` | Send `false` in every Venice chat completion request to omit Venice's default system prompt. Include it in the request preview. |
| `stream` | True for long generation |
| `stream_options.include_usage` | Request usage reporting; handle missing usage |
| `max_completion_tokens` | Optional application ceiling, including reasoning where applicable. Omitted by default. |
| Sampling and reasoning | Use provider defaults. Image analysis can send an author-selected reasoning effort when the catalog advertises that level. |
| `response_format` | Omitted for creative operations and Chapter Review. Chapter analysis can request a JSON schema when the model advertises support. |
| `tools` / fallback models | Not supplied in MVP |

`max_tokens` is the older API field; prefer `max_completion_tokens` when supported. Do not assume sampling controls work identically on all providers. Record parameters actually sent and returned model ID, where available. Provider-specific options and defaults may still affect the result; outbound prompt visibility is not visibility into the provider's internal system. [2, 4, 5]

The system prompt setting belongs to the Venice adapter. Novela continues to send its own instructions and author-selected context in `messages`. Venice documents `true` as its default for this setting. Compare reported prompt token usage on matched requests to measure the effect. [Venice system prompt documentation](https://docs.venice.ai/api-reference/api-spec#disabling-venice-system-prompts)

The model catalog exposes `model_spec.availableContextTokens`, `capabilities`, `constraints`, `pricing`, `privacy` and `offline` (where provided). Use the text catalog to validate the selected ID, capacity and advertised structured-output support. Cache catalog data in memory for the session and provide a Refresh action. Do not invent a price or automatically substitute a discontinued model. [3]

### Not necessary for the first release

- Venice Characters are provider personas, not a substitute for local canonical character profiles.
- Function calling and agent tooling are unnecessary because the Python backend already knows the chapter and intended operation.
- File parsing and embeddings add no essential value when the source is already Markdown and dependencies are explicitly chosen.
- Prompt caching may reduce repeated-prefix costs on compatible models; verify actual cache usage rather than assume a discount. Stable ordering is enough for now; specialized cache settings can wait. [6]

## 3. Minimal architecture

```mermaid
flowchart TD
    UI[React / TypeScript / Vite] -->|Local HTTP + streaming| API[FastAPI]
    API --> FS[Markdown workspace]
    API --> CTX[Deterministic context builder]
    FS --> CTX
    CTX --> PRE[Request preview / validation]
    PRE --> VEN[OpenAI-compatible provider / Venice first]
    VEN --> API
    API --> RUN[Run records and candidate drafts]
    RUN --> UI
    UI -->|Author accepts candidate| API
```

Two processes during development: Vite and FastAPI. Production can serve the compiled frontend from FastAPI, leaving one application process. Bind to loopback by default. Use a Vite proxy for `/api` in development. No additional Node.js server is required. Python owns all file writes and provider calls; browser never receives the API key.

Suggested dependencies: `fastapi`, `uvicorn`, `openai`, `pydantic`, `pyyaml`; React, TypeScript, Vite and a plain Markdown textarea/preview. A richer editor can be introduced only if needed. Use standard-library `pathlib`, `hashlib`, `json`, `uuid`, `datetime` and `os` for file operations.

### Provider boundary

Use one small `providers.py` module, not a plugin framework. A provider profile contains a display name, base URL, API-key environment variable name and explicit model settings. Resolve secrets in Python only. Define `list_models()` and `stream_completion()` as the initial boundary. A provider that lacks catalog prices or usage reporting can still work with manually configured capabilities; cost remains unknown when evidence is unavailable. Keep Venice-only billing endpoints and catalog normalization separate from the common completion request. Do not pass unsupported parameters or silently change the model. No fallback providers, tool calls or automated retries.

## 4. Storage layout

```text
novela/                         # public application repository
  backend/
    app/
      main.py
      workspace.py              # file CRUD, order, validation
      context.py                # resolve references, assemble messages
      providers.py              # common client and provider configuration
      venice.py                 # Venice catalog / billing extensions
      generation.py             # run state, draft capture and acceptance
    tests/
    pyproject.toml
  frontend/                     # React + TypeScript + Vite
  docs/
    TechDoc.md
  examples/
    sample-novel/               # invented, non-sensitive demonstration data
  .env.example
  .gitignore
  README.md
  LICENSE                       # MIT license

novel-workspaces/                # outside public repository
  my-novel/
    project.md
    bible/
      characters/
        protagonist.md
        companion.md
      lore/
        magic.md
      locations/
        archive.md
      relationships/
    directives/
      writing-style.md
      canon-rules.md
    memory/
      shared.md
      model-profiles/
    chapters/
      ch-001/
        manuscript.md
      ch-002/
        original.md
        manuscript.md
        notes.md
    runs/
      <run-id>/
        request.json
        candidate.md
        result.json
```

Markdown is the story database. YAML front matter lives in each Markdown file, and small JSON records store operational run data. Each workspace is independently portable. The author configures approved workspace roots and provider settings through backend environment variables. Novela discovers generated novel folders under `NOVELA_WORKSPACE_HOME`. The application uses one active workspace at a time, binds file operations and runs to its approved root, and blocks workspace switching during generation.

Git is optional for version history; keep private workspaces, credentials, local settings and run logs outside the public repository and exclude them in `.gitignore` as a second precaution. Save snapshots before accepting replacement text even if Git is not enabled. The public sample must contain no real novel text or personal information.

`project.md` front matter holds a list of stable chapter IDs in reading order. Chapter titles and display numbers are editable labels; references use IDs. Inserting a bonus chapter means inserting its ID in this list. It does not require renaming other chapters or asking the model where to insert it.

### Example chapter metadata

`chapters/bonus-archive/manuscript.md` (generic example):

```markdown
---
id: bonus-archive
title: The Lost Ledger
status: draft
canon_status: noncanonical
timeline_after: ch-001
context:
  - bible/characters/protagonist.md
  - bible/characters/companion.md
  - bible/lore/magic.md
  - bible/locations/archive.md
  - chapters/ch-001/manuscript.md
  - chapters/bonus-archive/notes.md
---

# The Lost Ledger

<!-- Author-approved manuscript goes here. -->
```

Select additional cast, relationships and lore files in the actual context panel. The example is deliberately abbreviated. Generation model, settings and target length belong to the run configuration, not authoritative story canon.

For lore, use front matter such as `status: canon`, `available_after: ch-001` (when needed) and `tags: [character, magic]`. Keep one Story Bible entry per character. Store permanent fields in its profile, dated state changes and durable character facts in its history, and use separate dated Lore entries for information that does not belong to one character. `available_after` is a coarse author-defined eligibility boundary, not an automatic understanding of every sentence. Untagged lore requires author review.

Old chapter drafts stay in `original.md` and are excluded unless explicitly selected. Future or noncanonical reference material must not enter ordinary canonical generation by default. Each author defines their own canon boundary. In the private pilot, Estrusal is currently reworked through Chapter 27; later old drafts are reference material only.

## 5. Context builder (the central feature)

For a selected chapter and action, the backend reads:

1. Shared writing directives and the selected model's approved preferences.
2. Explicitly selected lore and character files, in stable order.
3. Selected summaries or manuscripts from earlier canonical chapters, and chapter-local notes.
4. The author's instruction and any action-specific manuscript text. Legacy Structured Draft requests also include the approved outline.

Validate every relative path against the workspace root, reject traversal and symlink escapes, reject missing dependencies, deduplicate exact paths, and check timeline/canon eligibility against the chapter order. Fail with a visible error rather than silently remove or truncate a reference. Explicitly mark uncertain, historical and planned material; do not rely on the model to identify canon automatically.

Creative operations use a short system instruction and compact JSON for selected material. The final assignment carries the author instruction, chapter title, target length when applicable, and the operation. Only legacy structured requests add the scene outcome and any fixed facts. Shared directives and the selected model profile retain their order and full text. An explicitly empty reference selection overrides saved references while keeping shared directives active.

### Preview and reproducibility

Show the ordered file manifest, each file's text size, estimated tokens, chosen model and all request parameters. Let the author remove irrelevant documents or choose smaller excerpts. Token estimates are approximate unless an exact tokenizer is available. Compare the input estimate and safety margin with the documented context capacity, adding the effective completion ceiling when limits are enabled. Warn when capacity is unknown or the estimate exceeds it. Never silently truncate. Confirm the preview before generation and recheck source hashes. Save the actual outbound payload and file hashes in the local run directory (opt-in retention of full prompts). This supports reproducible requests, not guaranteed identical output.

### Minimal workspace contract

`project.md` front matter contains `schema_version: 1`, a stable project ID, title, ordered chapter IDs and optional selected shared directives. The chapter front matter contains its stable ID, title, editing status, canon status and context paths. New folders get stable generated IDs; display numbering is derived from project order. Required files and metadata are validated on open. Resolve `available_after` against the current order; block future or noncanonical references by default in canonical generation. Explicit author overrides are logged. Exclude the current chapter's candidate and future original drafts from automatic context. Manual metadata is sufficient; no content classification AI is necessary. Keep front matter parsing safe and preserve unknown fields when editing.

## 6. Generation modes and streaming

| Mode | Input | Candidate output |
| --- | --- | --- |
| New / draft | Writing instruction and any selected context | Complete proposed chapter |
| Continue | Existing manuscript plus the writing instruction and selected context | Proposed append text |
| Revise | Selected passage + surrounding context + revision instruction | Replacement passage only |

In all modes, the author selects the writing destination and operation. The backend binds the target chapter, and the provider returns prose for a candidate. Locked chapters can supply eligible references and require explicit unlocking before generating or accepting changes for that destination. Revision acceptance checks the base manuscript hash and original selected text. The author can copy, reject or accept the candidate. A completed rejected candidate can be restored from saved history for review. Restoration changes the run's rejection status locally. Applying the candidate requires explicit acceptance. A continuation appends to the current saved manuscript, including edits saved after generation. Draft and revision replacements require the original manuscript version. Acceptance uses an atomic temporary-file replacement and preserves a previous version.

### Original local API sketch

See [Implemented local API](#implemented-local-api) for the current routes.

| Method and route | Function |
| --- | --- |
| `GET/POST /api/workspaces` | List/open/create approved local workspace roots |
| `GET /api/project` | Active workspace chapter order and project summary |
| `POST /api/chapters` | Create a chapter at an explicit position |
| `PUT /api/project/order` | Save reordered stable IDs |
| `GET/PUT /api/chapters/{id}` | Load/save chapter manuscript and metadata |
| `GET/PUT /api/bible/{path}` | List via root, read/edit approved Markdown paths |
| `GET /api/models` | Read/refetch active provider catalog |
| `GET/PUT /api/providers` | Manage non-secret local provider settings |
| `POST /api/context/preview` | Validate and preview the request |
| `POST /api/generations` | Start a run and stream server-sent events |
| `POST /api/generations/{id}/cancel` | Close the active provider stream where possible |
| `GET /api/generations/{id}` | Recover persisted candidate and status |
| `POST /api/generations/{id}/accept` | Explicitly commit candidate to selected chapter |

For the streaming POST, use browser `fetch()` with a readable stream, not the native GET-only EventSource API. Suggested SSE events: `start`, `status`, `delta`, `usage`, `done`, `error`. Each data field is JSON. Save accumulated visible text periodically to candidate.md; final response updates result.json. Treat empty choices in terminal usage chunks as normal. Separate reasoning indicators from visible narrative; do not insert reasoning text into the manuscript. [2, 4]

Run states: `running`, `completed`, `incomplete`, `failed`, `cancelled`. A length-limit termination or broken connection is incomplete. Store partial output, even when usage is unavailable. No automatic paid regeneration after a partial response. Cancellation is best-effort and may not prevent upstream billing. Use a single-process generation lock and mark interrupted runs incomplete after restart. This avoids queues and worker infrastructure. Record provider request ID, finish reason and actual model if available.

### Thin provider client

```python
from app.providers import TextDelta
from app.venice import VeniceProvider

provider = VeniceProvider()
request = provider.prepare_completion(model_id, messages, completion_budget)
# Show request.payload() to the author, then verify approval before making this call.
for event in provider.stream_completion(request):
    if isinstance(event, TextDelta):
        append_candidate(event.text)
    else:
        record_completion(event)
```

The client uses Python's HTTP standard library. It resolves the API key when asked to make a request. The Venice subclass selects the text catalog and adds `include_venice_system_prompt: false` to the previewed and serialized request body. It accepts `strip_thinking_response` as an explicit Boolean option for models that return legacy thinking tags. Venice feature suffixes and other options are rejected at this stage so the model ID and body are explicit. Requests to custom remote providers use HTTPS. Loopback HTTP endpoints can opt out of authentication.

The terminal event keeps the requested and returned model IDs, finish reason, request IDs, and reported usage. Venice's prompt-token count includes cache reads and writes. Cache-write aliases describe the same count, and optional TTL fields retain the provider's breakdown. Missing fields stay unknown. Errors omit provider response bodies and preserve a valid `Retry-After` header when available. [Venice prompt caching documentation](https://docs.venice.ai/guides/features/prompt-caching#response-fields)

### Phase A draft run service

`DraftGeneration` binds one workspace to one provider instance. `prepare()` creates an offline preview containing the full streaming payload, manifest, warnings and a single-use approval ID. The caller shows the preview and calls `run(approval_id)` only after the author explicitly approves. A new preview supersedes the pending one. The service checks source hashes before and after reading the catalog. It requires an available exact model ID and a known catalog context capacity. An author-supplied capacity can set a stricter validation threshold. The service estimates input from the full serialized request at one token per four UTF-8 bytes, rounded up, and adds a safety margin plus any configured ceiling. The estimate applies to request preparation and is approximate.

An approved request uses the same serialized bytes shown by the preview. The service creates `runs/<id>/request.json`, `candidate.md`, and `result.json` inside the resolved workspace. The request record includes the source hashes, payload digest, model and capacity. Pass `retain_prompt=True` at preview time to also store the full payload. Each visible text delta is flushed to the candidate. Terminal status and usage are written by atomic replacement of the result record. Interrupted streams can leave partial prose, and the run metadata leaves unknown usage and cost unset. The backend owns all destination paths. Existing manuscript, outline and canon files stay intact.

The instance method `recover_interrupted()` marks persisted running records incomplete when the workspace is opened after a restart and keeps their candidate files. A process-wide lock prevents overlapping runs, recovery and acceptance. The synchronous provider iterator runs off the HTTP event loop.

### Implemented local API

Run one Uvicorn process on IPv4 loopback using `app.main:create_app`. `NOVELA_WORKSPACES` lists explicitly configured roots. The workspace home authorizes creation beneath that directory and defaults to the current user's Documents/Novela folder. The server assigns opaque directory names to new workspaces and discovers these folders again at startup. HTTP clients specify workspace IDs. File edits require `X-Novela-Workspace`. The API serializes writes, validates workspace selection and same-origin JSON requests, and disables response caching. FastAPI serves the compiled Vite build when present.

| Endpoint | Behavior |
| --- | --- |
| `GET/POST /api/workspaces`, `POST /api/workspaces/create` | List, open or create a workspace. The list identifies the last successfully opened workspace when it is still available. |
| `GET /api/workspaces/manage`, `POST /api/workspaces/trash`, `POST /api/workspaces/restore` | List management and Trash entries, move a verified workspace to Trash after exact title confirmation, or restore it to its original location. |
| `GET/PUT /api/settings` | Read or update the workspace folder and global completion settings in the root .env file. Write or remove the Venice API key and read its configured status. |
| `GET /api/project`, `PUT /api/project/order`, `PUT /api/project/directives` | Read project metadata, save a validated chapter order or select shared directives. A move that would make an eligible saved reference future returns 422 before writing. |
| `POST /api/chapters`, `GET/PUT /api/chapters/{id}` | Insert chapters, edit manuscripts, select context and explicitly lock or unlock a chapter. Manual manuscript saves keep content-addressed snapshots under `.novela-revisions/`. |
| `PUT /api/chapters/{id}/outline` | Legacy endpoint for Structured Draft clients. The writing panel uses Workspace files to view or edit existing outline Markdown. |
| `GET/PUT /api/chapters/{id}/record`, `POST /api/chapters/{id}/record/preview` | Read or correct the saved recap and prepare an offline preview of a chapter analysis. The existing generation stream consumes the preview approval. |
| `POST /api/chapters/{id}/record/characters` | Save explicitly selected, evidence-backed character facts from a current recap. |
| `GET /api/character-profile/{path}`, `PUT /api/character-profile` | Read or edit the profile and dated history on the same character Markdown document. An optional chapter ID resolves opening and ending state for the editor. |
| `GET/POST /api/character-images`, `POST /api/character-images/remove` | List, retain, and remove validated workspace-local character references. |
| `POST /api/character-analysis/visual/preview`, `POST /api/character-analysis` | Preview saved and one-time images, then use single-use approval to stream an appearance analysis. |
| `GET /api/character-analysis/visual/history`, `POST /api/character-analysis/visual/apply/{run_id}` | Read past analysis results and save explicitly selected appearance fields and chapter state. |
| `GET/POST /api/documents`, `GET/PUT /api/documents/{path}` | List available Markdown, chapter eligibility, recap availability and Story Bible names. Create, read and save raw author documents. |
| `PUT /api/project/previous-summary`, `PUT /api/project/context-review` | Save the workspace's previous-summary preference and acknowledge one chapter's context review after insertion or reordering. |
| `POST /api/chapters/{id}/context-suggestions` | Match eligible Story Bible titles and aliases against the current instruction and explicitly selected eligible recaps. |
| `PUT /api/project/paragraph-rhythm`, `POST /api/chapters/style-check` | Save an optional workspace paragraph word range and check supplied manuscript or candidate text locally. |
| `POST /api/chapters/import/preview`, `POST /api/chapters/import` | Preview chapter boundaries in supplied text and insert selected sections in source order as noncanonical drafts. |
| `POST /api/bible`, `GET/PUT /api/bible/{path}` | Create a named entry or read and save structured fields on its existing Markdown file. Creation returns 201 with an entry or 200 with possible duplicates for author review. |
| `GET /api/providers`, `POST /api/models/refresh` | Inspect the active provider and explicitly fetch its model catalog. Use backend environment variables to configure one compatible custom model instead of Venice. |
| `POST /api/context/preview`, `POST /api/generations` | Prepare an offline preview and approve a one-use request. Stream persisted candidate text. |
| `POST /api/context/preview/cancel` | Discard a matching draft approval before any generation or insertion begins. |
| `GET /api/generations`, `GET /api/generations/{id}` | List a chapter's run history or read a persisted candidate. |
| `POST /api/generations/{id}/accept`, `/reject`, `/restore`, `/cancel` | Apply a completed candidate, reject while retaining it in history, restore a completed candidate for review, or request cooperative cancellation. |

Continuation appends at a paragraph boundary in the current saved manuscript. Revision offsets are Unicode code-point positions in newline-normalized text. The backend maps them to original Markdown, shows the passage and surrounding text in the payload, and checks the whole manuscript hash and operation before replacing the range. The full target manuscript contributes to the request estimate. Cancellation stops between provider reads and can wait on an in-flight read.

Manuscript status is validated when the workspace opens and when a save or candidate acceptance reloads it. Missing, blank, non-text and unknown values return 422 with the file path and correction instructions. API status changes write canonical lowercase values. Reading never modifies front matter.

Chapter saves check the workspace and manuscript hash, reject edits to locked chapters and writes during active generation, and atomically save changes to the manuscript. An explicit unlock changes only the editing status. Context changes use the same explicit reference, timeline and canon checks as the draft preview. A body-only edit keeps the exact front matter. A context edit rewrites the YAML context list and preserves the other fields and surrounding formatting. Manual saves keep the prior manuscript under `.novela-revisions/`, keyed by its content hash.

Acceptance checks the project hash from the approved preview and rejects locked chapters. Draft and revision operations also check the original manuscript hash. Continuations use the latest saved manuscript, and a completed run can be accepted only once. Acceptance keeps the current manuscript front matter and writes the version immediately before acceptance to `runs/<id>/previous.md`. The run records the intended manuscript hash before replacement. If the final run record fails to save, retrying acceptance completes that record when the current project and manuscript match the recorded hashes. In-process writes are serialized. The final source check and replacement are separate filesystem operations, so an external editor can still race the replacement. The Stop stream button calls the cancel endpoint once the run ID is available. It closes the local stream directly if the run has yet to start or the cancel request fails. Partial text already flushed is preserved.

### Drafting and legacy compatibility

The writing panel offers **Draft new chapter** for a new destination. **Draft empty chapter** fills an unlocked empty chapter and is the default for a workspace's initial empty Chapter 1. For an unlocked chapter with prose, **Continue chapter** appends prose, **Revise passage** replaces an explicitly selected passage, and **Redraft chapter** creates a full replacement candidate. All actions require an instruction. New workspaces and chapter insertion create manuscripts without an outline file. Existing outline files and project metadata are preserved. **Use as instruction** lets the author preview the outline body, scene outcome and fixed facts before replacing the instruction.

**Draft new chapter** defaults to the end of the current chapter order and supports insertion before the first chapter or after any existing chapter. The planned title is its one-based position, such as **Chapter 2**. Novela uses the existing insertion infrastructure and creates an unlocked empty draft only on explicit generation approval. Preview keeps a planned chapter ID, chapter metadata and the resulting project order in memory. Approval checks the original project revision and all sources, rechecks them after confirming model capacity, then inserts the planned ID once. The persisted run and candidate refer to that ID and the resulting project revision. The browser opens the new chapter's Candidate view. If generation fails or is stopped after insertion, the chapter remains an empty draft and can be retried with **Draft empty chapter**. Insertion flags the same neighboring chapters for context review as manual insertion.

The writing panel sends `draft_mode: quick` for every workspace. New workspaces also store that value in `project.md`. Older API and CLI requests can still use `structured` explicitly or inherit it from the project, including older projects that omit the field. Those requests retain the approved outline and constraints, include a compatibility warning in preview, and return a validation error when the approved outline is missing or invalid. Use `draft_mode: quick` or `--draft-mode quick` with a nonempty instruction to opt into the single workflow. The preview and saved run records retain the effective mode.

### Story Bible entries

New entries need a category, title and Markdown body. The backend assigns an opaque filename under `bible/characters/`, `bible/locations/`, `bible/relationships/` or `bible/lore/`. The directory defines the category. Renaming an entry changes its title field and leaves its path stable, so chapter context continues to refer to the same file. New entries start with `status: draft`. The author can promote them to `canon` and optionally set `available_after` to a chapter ID. The interface displays chapter titles for that choice.

The local library searches titles and optional `aliases` lists. Creation checks matching names across the library and requires an explicit confirmation before writing a possible duplicate. Existing entries without titles display a filename-derived label. Loading the library leaves their files untouched. Structured saves preserve unknown metadata and use a file hash with atomic replacement. Clearing availability removes the corresponding key and can reformat the YAML front matter. Raw Markdown remains editable through **Advanced editing**.

Use the trash icon beside a Story Bible entry or **Remove entry** in its detail view. After confirmation, `POST /api/bible/remove` checks the active workspace, project and file hashes, and saved references. Clear saved chapter context, shared selections, and character or dated lore links that reference the entry before removing it. Novela moves the exact Markdown file to `.novela-trash/entry-<id>/<original path>` within the novel and expires pending approvals. The app shows the archived path for manual recovery. Move the file back to its original `bible/` path to restore it.

Authors choose named entries while editing chapter context. The saved references are still workspace-relative paths in chapter order of selection. Chapter saves and request previews apply the existing canon and timeline checks. Date later character revelations in Reference notes. Existing dated lore linked to a character appears there with its original status and source. The library can be used with zero model calls.

### Chapter records

**Finish chapter** opens the recap for the saved manuscript. Authors can return to writing, correct an existing summary in Markdown, or preview one optional analysis request. The request includes the full saved manuscript and a Story Bible identity index with stable IDs, titles, aliases, categories and entry statuses. It includes comparison text only for canon entries eligible before the chapter starts, including when an explicit timeline anchor puts the chapter earlier in the story. Drafts, untagged entries and later material supply identities only. Structured characters use their approved reference and eligible fields. Private and selection-only material stays local.

The preview shows the exact request, ordered sources, which entries supply comparison text, token estimates and available catalog pricing. The author can deselect individual entry contents and preview again. The identity index and manuscript stay complete. The capacity check blocks an oversized request. The existing approval and cancellation apply to the single completion. The app checks the Story Bible and timeline snapshot before dispatch and again before saving the recap.

The Chapter record pane shows a loading screen while preparing the preview, running an approved request, or loading the saved result. It displays elapsed time and keeps **Stop summary generation** available while the run can be stopped. Results, failures and cancellation messages appear in the same pane.

The analysis instruction asks for narratively significant facts from the saved manuscript. It classifies character proposals as initial profile fields, possible permanent discrepancies, outfit or presentation, temporary conditions, relationships, or durable reference notes. Scene-specific events, temporary conflicts, incidental characters and ordinary environmental descriptions belong in the recap. The model can return zero suggestions. Every suggestion uses a single `fact` field and a short verbatim `evidence` excerpt. Related facts share a subject name and category. The model preserves uncertainty and attributes beliefs to their source. Unused nullable fields have explicit types in the structured schema. Python validates each optional fact, including any Story Bible references and the exact quotation. The author reviews whether the quotation supports the claim. New runs report how many omissions came from unmatched quotations and how many failed other validation. A malformed lore suggestion list and invalid continuity proposals are reported separately. Optional proposal errors leave a valid recap usable.

Python renders the validated recap into `chapters/<id>/summary.md` with the source body SHA-256 and run ID. Reopening reads the saved recap locally. Title, lock and context edits leave its body digest valid. Prose edits mark the recap stale and disable drafting from its suggestions. Novela checks the saved body and any prior summary at approval and before replacing the recap. An incomplete or invalid recap, cancellation, or a stale source leaves the prior summary intact.

Fact and evidence pairs remain in `runs/<id>/lore.json`. Analysis compares claims with the eligible Bible contents and omits established facts, including paraphrases the model identifies. It distinguishes genuinely new information, unresolved identities and potential canon conflicts. The app verifies returned entry IDs against the approved index and checks exact repeated fact lines locally. **Story Bible suggestions** groups additions by validated target ID and other facts by category and normalized subject, including for legacy records. Each distinct normalized subject is checked against local titles and aliases once per record read.

Authors see each fact’s destination and can expand the exact evidence, edit a proposed reference note, and deselect individual facts. For a new character, saving the selection creates one structured Story Bible draft. For an existing character, explicit approval adds only selected state or reference records. Ambiguous claims and permanent discrepancies link to the existing editor for author review. Legacy unclassified suggestions and other subjects retain the dated Lore draft flow. The app checks the source summary, manuscript, timeline, relevant saved entries and duplicate matches before saving. Reanalysis omits recognized facts and already-recorded state.

Drafts created from Chapter record suggestions save provenance for the selected facts in the entry itself. The Chapter record hides those facts once the entry is saved. Remaining facts and conflicts stay available for review. Older drafts from the same saved manuscript resolve suggestions when the stored text and subject or linked entry match. A new analysis of the same manuscript can recognize the same saved fact and evidence.

Analysis runs stay outside prose candidate history and acceptance. Drafting uses a summary only when it is selected in the request or saved chapter context.

### Choosing chapter context

The **Chapter context** section appears before **Preview request** and identifies the destination separately from the references. When a new chapter is planned, the reference picker, Bible suggestions, character profiles, outfits and continuity excerpts resolve against the projected position. The chapter currently displayed can be selected as a reference only when it is eligible at that position. The picker recalculates the preceding summary and displays eligibility issues for references affected by a position change. The selection is per request. The model selector retains **Refresh** for the provider catalog.

The workspace stores the **Use previous chapter summary** preference in `project.md`. When enabled, the writing panel preselects the chapter at the target's timeline boundary. That is the immediate predecessor in reading order unless the target has an explicit `timeline_after`. The source parent must be canonical and its recap must match the current saved body digest. If the recap is missing, stale or ineligible, the picker identifies the issue and lets the author proceed without it. A canonical predecessor's record can be opened to create or update the recap.

The draft panel shows each selected reference and the approximate token count for recaps. Authors can remove references for the current request, select eligible older recaps, or choose suggested Story Bible entries. Suggestions use case-insensitive title and alias matches against the instruction and selected eligible recaps. They make no model calls. Insertion can create a target-local `notes.md` with opening conditions and adds affected reading-order neighbors to the project's review list. Acknowledging review clears only that chapter's flag without editing chapter files.

Reordering requires the active workspace ID, a current project hash, an idle workspace, a permutation of the existing chapter IDs and a position after each chapter's explicit timeline anchor. The backend checks every chapter's saved context under the current order and compares the timeline eligibility of those eligible references under the proposed order. Newly future references block the move with the dependent chapter, reference and a remedy. Existing problems such as stale recaps remain visible in context validation. A rejected move leaves workspace files untouched.

Clicking the manuscript opens its Markdown editor in place. Clicking the chapter title makes the heading editable. Saves use the existing manuscript version check. Canon status and saved context are grouped in Chapter details below the prose editor.

The chapter toolbar puts view navigation and manuscript actions under the title. Candidate opens saved runs, and Compare appears once a manuscript and candidate are loaded. Manuscript shows **Finish chapter** beside **More chapter actions**, which contains **Review chapter**, **Copy manuscript**, lock or unlock, and **Delete chapter…**.

The trash icon beside a chapter and the **Delete chapter** action both open a confirmation dialog before removal through POST /api/chapters/{id}/remove. Removal requires an idle workspace, current project and manuscript hashes, an unlocked chapter and at least one remaining chapter. Saved context, timeline, continuity and profile references must be resolved first. One atomic project edit removes the ID from reading order and review flags and flags the affected successor for review. The chapter folder and runs remain on disk for manual recovery. Pending approvals expire. When the open chapter is removed, the editor selects the following chapter or the preceding one at the end.

A legal move writes the order and review flags together in one hash-checked atomic update to `project.md`. The review list retains existing flags and adds chapters whose effective predecessor changed, including transitions to or from no predecessor. A no-op returns without writing. Locked chapters can be reordered. After a successful move the writing view refreshes the previous recap under the saved preference, keeps manual context choices and invalidates outstanding previews.

The writing panel submits the effective reference list and hashes from the visible choices. The backend rechecks context eligibility and source hashes at preview and again on approval. An explicit empty list omits chapter references while keeping the writer's selected shared directives. API and CLI callers using saved chapter context retain that behavior. No recap is a substitute for another chapter's missing summary.

### Author preferences and manuscript import

Optional paragraph-rhythm checks use the workspace's `paragraph_rhythm` preference. The **Author preferences** dialog beside **Target words** in Draft settings lets authors enable checks and choose a minimum and maximum words per paragraph. Python counts prose in the current manuscript editor or candidate and reports outliers with original line numbers and excerpts. Headings, code fences, quotes, lists, tables and scene dividers are outside the prose check. Findings are advisory and do not change manuscripts, generation settings, or acceptance rules.

**Import manuscript** accepts UTF-8 Markdown or plain text from a local file or pasting. Preview can split at level-one headings, level-two headings, or lines starting with Chapter, or treat the source as one chapter. The preview displays source line numbers and excerpts. The author selects a subset and the backend preserves its source order and exact section text. The original file stays untouched. Preview and import run locally and require no model calls.

Import requires matching project and preview digests. Selected sections enter as unlocked, noncanonical drafts with stable chapter IDs and empty context. Novela publishes the new order after all new chapters are written and rolls back staged chapters if the batch fails. Existing neighbor review flags use the normal chapter insertion rules.

## 7. Frontend design

The writing view provides a workspace picker, chapter insertion and ordering, lock controls, full-text Markdown copying for manuscripts and candidates, a searchable Story Bible and a separate file browser for directives, memory and chapter documents. The context picker displays Story Bible titles and eligibility, with ordered path editing for missing or stale references. The generation panel shows the exact provider payload, ordered manifest and token budget. Candidate review shows status, elapsed time, word count, available usage and known cost estimates.

The workspace layout groups the following controls.

The sidebar chapter list scrolls independently. The **Add** button beside **Chapters** inserts after the selected chapter, and **Add at end** appends to the novel. Both open a dialog for the title and optional opening notes. Authors can move any chapter one position with its arrow buttons or drag its title to an insertion line. Both gestures submit the new order through the same validated project-order endpoint and keep the current manuscript open.

The left sidebar groups chapter navigation and manuscript import with the Story Bible. The **Story Bible** heading places **Add** and **Import** above the search field and scrollable entry list. Advanced draft settings on the right provides access to existing workspace Markdown files and shared writing directives when available. The general-purpose New document shortcut has been removed from the writing view.

```text
+------------------+----------------------------+-------------------+
| Chapters         | Chapter title / status     | Context           |
| 027 [locked]     | Original | Outline | Draft  | [x] Characters    |
| 028 [draft]      |                            | [x] Lore          |
| + Insert        | Markdown editor / preview   | [x] Prior chapter |
|                  |                            | Model / settings  |
| Story Bible      | Candidate / compare view   | Token estimate    |
| Directives       |                            | Preview request   |
| Memory           | Accept / Reject             | Generate / Stop   |
+------------------+----------------------------+-------------------+
```

Use plain text editing first. Make metadata selection a file tree with checkboxes. Context Preview should list exact sources and allow reading the payload. Generation status distinguishes waiting for provider, streaming prose and terminal status; elapsed time is observed, not a fabricated completion estimate. Show word count based on a documented local counting rule, and warn when a completed draft misses the requested length. Add a simple workspace picker and provider settings screen. No need for a chat interface, multiple collaborators or elaborate rich text in the MVP.

On startup, the writing view reopens the current or last successfully opened workspace. The last selection is stored in the ignored local-settings.json file as a stable identifier for a configured folder. If there is no usable selection, the workspace picker opens as a modal with options to choose a novel, create one or open Settings.

The workspace selector sits beside the Novela brand. It lists available novels, marks the active one and offers **New workspace** and **Manage workspaces**. Settings remains at the right. The management dialog lists each workspace's actions and opens **Recently deleted** for recovery. The workspace picker also links directly to Recently deleted.

Workspace Trash applies to registered direct children of `NOVELA_WORKSPACE_HOME` with an app-generated folder ID that matches a valid `project.md`. Explicitly configured roots and overlapping protected paths are ineligible. Deletion requires an idle generation service and a fresh project hash. The author sees the exact title, original folder and what will move. The server compares the typed title exactly and rechecks the project immediately before the move. The writer must finish or discard unsaved editor changes before moving the active workspace. Success clears that selection and its in-memory approvals and returns to the picker. Moving an inactive workspace preserves the current editor and approvals.

Novela moves the entire folder to `.novela-trash/<workspace-id>` under the same home. The folder ID identifies both the archived directory and its original location after restart. The move and restore use a same-filesystem rename that fails if the destination exists. Workspace and Trash paths reject redirects and workspace contents with symbolic links, junctions, or special files are ineligible for moving. Trash is outside ordinary discovery and stays until manually restored or handled outside Novela. A restored workspace becomes available to open. If deletion could not save the last-workspace preference, restoration must clear that preference before making the folder discoverable again.

Settings saves `NOVELA_WORKSPACE_HOME` and `VENICE_API_KEY` to the ignored root .env file and applies changes immediately. It keeps unrelated entries and exposes only the credential's configured status. The default workspace folder is created on first novel creation. Switching the home directory refreshes workspace discovery.

The **Appearance** setting in **Novela settings** switches the whole interface between Light and Dark. Light is the default. **Save settings** applies the selected appearance and remembers it in the current browser across workspaces and reloads. An appearance-only save requires no server settings write.

The draft panel attempts to load the model catalog after a manual workspace selection. Startup restoration and settings saves stay local. The author can refresh the catalog on demand and type an exact model ID. **Target words** supplies the advisory prose length independently of request limits.

**Enable completion token limits** defaults to off. Settings saves the toggle as `NOVELA_COMPLETION_LIMITS_ENABLED` and the saved global default as `NOVELA_DEFAULT_COMPLETION_TOKENS` in the ignored root .env file. The initial ceiling when enabled is 2,048 tokens. With limits enabled, explicit workflow overrides take precedence over the global default. Editorial passes inherit the shared review ceiling when set and can override it individually. Changing the global policy or ceiling invalidates pending approvals for drafts, summaries, editorial reviews and Story Bible analysis.

With limits off, completion requests omit both ceiling fields and use the provider's budget. The app still estimates input and checks available capacity before dispatch. Text previews with known capacity and token pricing show a potential maximum token cost computed as the full catalog context window multiplied by the highest listed input, output or cache rate. When pricing or capacity is unavailable, or image charges cannot be inferred, the preview discloses that uncertainty. With limits on, the preview shows the effective ceiling and a separate estimate based on input and reserved output. Run accounting uses reported usage and available rates. [Venice model catalog](https://docs.venice.ai/api-reference/endpoint/models/list)

The manuscript, completed candidate, and comparison reading views render Markdown headings, emphasis, lists and scene breaks. The renderer ignores raw HTML and displays image alt text without fetching embedded images. In normal Manuscript reading, the first content block is omitted when it is a plain level-one heading that matches the chapter title. A colon and a spaced dash after the same chapter number are equivalent. Editing and range selection for revision use the original Markdown so source offsets remain exact. Copy manuscript writes the complete chapter body or current manuscript editor buffer as Markdown to the clipboard.

## 8. Cost, error handling and privacy

At this stage $20/month is a proposed inference budget, not an established monthly cost. The model catalog's published prices and returned usage are the inputs to a local estimate. [3, 7, 8, 9]

For token-priced models, with rates expressed in USD per million tokens:

```
estimated USD = (input_tokens * input_rate + output_tokens * output_rate) / 1_000_000
```

Adjust for cache reads/writes and other billed fields only when the model's actual billing schema and pricing support them. Do not double-count reasoning when it is already included in total completion tokens. Store pricing snapshot at request time; report missing usage/cost as unknown, not zero. Compare with the billing dashboard or permitted billing endpoints. For example, at hypothetical $2/$10 per million input/output tokens, a 15,000-input and 8,000-output request costs $0.11 before other charges; $20 covers roughly 181 such requests in theory. This is illustrative only. A broad 50,000-input request with the same output would cost $0.18. Savings depend on actual rates, length, retries and caching.

The Venice adapter snapshots the documented USD per-million-token rates at generation time. It estimates cost from reported input, output and cache counts. Cost stays unknown when the necessary prices or usage are missing or the returned model differs. After the catalog is refreshed, the offline preview can show a standard-rate input and output budget estimate. A monthly spending threshold remains a follow-up.

Preflight estimate: warn if the configured monthly budget or per-run cap would be exceeded. A local budget is not a provider-enforced spending limit. Do not automatically retry billable requests. Handle 400 (fix request), 401/403 (credentials or access), 402 (check funding), 429 (respect Retry-After if present), and transient 5xx (show failure, allow deliberate retry). [10]

Keep keys in `.env`/environment. The settings form submits a key to the loopback API and clears the form when saved. Browser storage, settings responses, Markdown and request logs contain no credentials. Bind to localhost; validate Origin/Host and restrict development CORS to the frontend origin. Render Markdown with raw HTML disabled or sanitized. Unpublished manuscript fragments sent to the API leave the machine. Venice documents different privacy modes; check the actual selected model rather than assume all upstream providers are zero-retention. [11] Keep local data backed up and delete run logs on demand. Do not send irrelevant personal data or credentials in context.

## 9. Editorial workflow mapping

The author can bring an old draft or scene beats into the writing instruction, generate a prose candidate, review it, correct it, and lock the chapter when ready. The MVP automates context assembly, prose request and storage, not the author or editor's judgment. Manually save approved feedback in `memory/shared.md` or a model-profile Markdown file; this is explicit context reuse, not evidence of model training. The author can specify logical solutions and required outcomes directly in the instruction. Do not automatically revise canon from a generated draft.

## 10. Implementation order and acceptance criteria

### Phase A: first vertical slice

The vertical slice is implemented and one authorized Venice draft was streamed and reconciled with the billing dashboard. The controlled comparison against the earlier writing workflow remains open.

- Initialize `novela` repository, backend and frontend directories, `.gitignore`, `.env.example` and this TechDoc under `docs/`.
- Create a generic workspace fixture with a short original non-graphic fantasy scene, lore files and outline.
- Implement a safe Markdown reader and deterministic context builder first; add unit tests and a CLI or simple HTTP endpoint for preview.
- Implement the common provider client and Venice catalog discovery, then one streaming request. Test first against a mocked provider; live calls require an author-provided key and explicit authorization.
- Persist draft, usage and errors; verify actual model availability, latency, visible output and billable cost with the author's API key.
- Compare direct API output with prior benchmarks using a controlled ordinary-fiction prompt and equivalent context where practical.

### Phase B: usable editor

The core editor is implemented. Local settings can edit the Venice API key and workspace directory. Custom provider configuration uses backend environment variables.

- Workspace picker, file tree, chapter editor, chapter insertion, metadata checkboxes, provider and model settings.
- Candidate accept/reject, continue/revise, lock protection and local revisions.
- Import existing text deliberately; keep original source material separate from approved canon.

### Phase C: release candidate (after private pilot)

The private writing pilot is underway. Completing it and finishing release review remain separate milestones.

- Complete an ordinary-fiction production pilot; track actual cost, manuscript survival, author review time and continuity blockers versus the existing workflow.
- Document installation with Python and Node.js, environment configuration, provider compatibility, backup/restore and the workspace format.
- Review third-party license compatibility and name availability; add a generic demonstration workspace and dependency notices. Check changes for accidental private data and secrets before publishing.
- Keep public release optional: do not block novel production on release polish.

### Definition of done

- [x] Can create and switch between two separate workspace folders without leaking context or run records.
- [x] Can insert a chapter after another chapter without modifying the surrounding manuscript.
- [x] A selected context file appears in the preview; an unselected file does not.
- [x] Missing, future and noncanonical references are blocked or explicitly surfaced according to the author's configured eligibility rules.
- [x] Preview and actual request match; no hidden app-generated instructions or silent truncation.
- [x] Can stream a long ordinary-fiction draft and preserve partial text on failure.
- [x] Locked chapters remain unchanged; stale replacement is rejected.
- [x] Local logs report known usage, model ID, finish status and estimated cost without storing secrets.
- [x] Venice and the configured OpenAI-compatible endpoint use the shared completion client. Local and mocked tests cover custom settings, while absent prices remain unknown.
- [x] Model-specific configuration is editable without code changes, and unavailable models fail visibly.
- [x] All manuscripts and Story Bible entries remain readable in a normal text editor if the application is removed.

Verification covers context ordering and eligibility, file traversal, atomic saves, locked chapter and stale-base rejection, mocked streams with empty choices, usage and failures, and one authorized live inference smoke test. The milestone pull requests record feature verification. The [offline performance benchmark](Performance-Benchmark.md) records backend timings and probe results.

### Open decisions

- Exact model ID, account access, effective rate and supported parameters: verify via authenticated catalog, not from a model's display name.
- Whether direct API quality matches the web UI: controlled testing required; no assumption of identical model deployment or prompt orchestration.
- API budget and frequency of revisions: measure real usage before replacing the existing subscription.
- React/Vite and FastAPI are selected working defaults for this design; they can be changed without altering the Markdown contract.
- MIT is selected and the documentation repository is public. Application release timing and name availability remain open. No existing repository code has been imported.
- Exact provider compatibility beyond Venice requires testing; OpenAI-compatible does not mean every parameter or endpoint is universally implemented.
- An authorized Venice smoke test completed and the author reconciled the recorded token counts against their billing dashboard. Ongoing pilot costs and the effect of disabling Venice's system prompt on billed tokens remain open.

## 11. Initial implementation checklist

| Order | Task | Completion evidence |
| --- | --- | --- |
| 1 | Repository and generic sample workspace | File tree and setup instructions committed |
| 2 | Workspace loading and context validation | Tests pass for order, missing paths, traversal, eligibility and stable request assembly |
| 3 | Provider client and mocked stream | Text, usage, terminal state and partial failure persisted |
| 4 | Authorized Venice smoke test | Actual catalog ID, request, response and usage recorded privately |
| 5 | FastAPI routes and candidate acceptance | Lock, stale hash and workspace isolation tests pass |
| 6 | React UI | Author can select context, preview, generate and accept a chapter |
| 7 | Private production pilot | Quality, time and spending compared before migrating |

Do not expand scope until the vertical slice works. The first usable version can run entirely on localhost with two development processes and no external infrastructure beyond the inference API.

## 12. Sources (official Venice documentation)

1. [Quickstart](https://docs.venice.ai/getting-started/quick-start)
2. [Chat completions reference](https://docs.venice.ai/api-reference/endpoint/chat/completions)
3. [List models](https://docs.venice.ai/api-reference/endpoint/models/list)
4. [Reasoning models](https://docs.venice.ai/guides/features/reasoning-models)
5. [Structured responses](https://docs.venice.ai/guides/features/structured-responses)
6. [Prompt caching](https://docs.venice.ai/guides/features/prompt-caching)
7. [Pricing](https://docs.venice.ai/overview/pricing)
8. [Rate limits and balances](https://docs.venice.ai/api-reference/endpoint/api_keys/rate_limits)
9. [Billing balance](https://docs.venice.ai/api-reference/endpoint/billing/balance) / [Billing usage](https://docs.venice.ai/api-reference/endpoint/billing/usage)
10. [Error codes](https://docs.venice.ai/api-reference/error-codes)
11. [Privacy](https://docs.venice.ai/overview/privacy)
12. [Documentation index](https://docs.venice.ai/llms.txt)

Architecture and file formats in this document are proposed application decisions, not Venice API features. Internal design input: the private pilot’s chapter rework workflow and six-run WriteWithPaige benchmark. Public documentation should use generic examples.

## Revision history

| Version | Changes |
| --- | --- |
| 0.1 | Original Estrusal Studio MVP, Venice research and filesystem architecture |
| 0.2 | Renamed to Novela; generalized workspaces and provider interface; added public/private separation, open-source release gates and implementation checklist; retained the no-database, no-agent constraints |

## Phase A implementation contract (17 December 2026)

This addendum started with the schema choices for the first v0.2 implementation, which covered repository setup, Markdown parsing, deterministic context assembly, tests and the CLI. Later work added provider discovery, generation, persistence, HTTP routes and the frontend. See [Implemented local API](#implemented-local-api) for the current application.

### Implemented file contract

- `project.md`: required integer `schema_version: 1`, nonempty `id` and `title`, and a nonempty `chapter_order` list of unique stable IDs. Optional `shared_directives` is a list of paths under `directives/`. Optional `draft_mode` is `quick` or `structured`. IDs use letters, digits, underscores and hyphens and begin with a letter or digit.
- Every chapter in `chapter_order` has `chapters/<id>/manuscript.md`. Manuscript metadata requires matching `id`, nonempty `title`, editing `status` of `draft` or `locked` (trimmed and case-folded when read), `canon_status: canonical | noncanonical`, and a `context` list (possibly empty). Reading a locked manuscript for context is allowed.
- For a legacy Structured Draft request, the target's `outline.md` must have `status: approved`, a nonempty body, nonempty `scene_outcome`, and a `fixed_facts` list of strings (possibly empty). The single drafting workflow uses the author instruction and optional selected references. Target notes require a textual `status`, which is shown in the preview.
- Selected directives and an optional explicitly supplied `memory/model-profiles/<name>.md` require `status: approved`. No model preferences or shared memory files are discovered automatically. `memory/shared.md` can be selected as reference data in the target's `context` list.
- Every loaded Markdown file begins with YAML front matter bounded by standalone `---` lines. The parser uses a safe loader, requires a mapping with string keys, and rejects duplicate keys, aliases and unsafe YAML tags. UTF-8, BOM and CRLF input are supported. Unknown metadata fields and the Markdown body remain available in the parsed document; no metadata writing is implemented.

### Selection, ordering and eligibility

The output order is shared directives, optional model profile, selected Bible/shared-memory references, selected earlier manuscripts/originals and target notes, the approved outline for legacy Structured Draft requests, then the final assignment. Each group preserves the author's list order, with exact duplicate paths included once. The builder never follows another chapter's `context` list or recursively discovers additional files.

The timeline boundary defaults to the chapter immediately before the target in `chapter_order`. Optional `timeline_after` can restrict it to any earlier listed chapter. For a selected reference, `available_after` must resolve to a chapter at or before that boundary. Thus a discovery during the target chapter is not prior knowledge for that chapter. The first chapter has no earlier boundary. IDs and filename numbering do not imply chronology.

Selected earlier manuscripts require their chapter's `canon_status: canonical`. Bible/shared-memory references with an explicit status require `status: canon`; an explicit noncanonical `canon_status` blocks them too. Untagged references are retained with an author-review warning. Planned, historical, uncertain and other non-canon reference statuses fail visibly. Target-local notes and the approved outline are assignment material and can describe planned events. Original drafts are never automatic: selecting an earlier `original.md` also requires explicit `status: canon` and a canonical parent chapter. Future references, self-manuscript context, other chapters' notes and candidate/run files are rejected. These strict defaults also apply when previewing a noncanonical target; eligibility overrides and their audit records are deferred.

All document paths must be canonical workspace-relative POSIX paths ending in `.md`. Absolute paths, Windows drives/UNC paths, backslashes, traversal, alternate streams, ambiguous segments and missing files fail validation. Resolved paths must stay under the approved root. Redirected paths inside the root are also rejected so symlink/junction aliases cannot hide the true chapter identity. The root itself is resolved once when explicitly opened. Workspace loading validates project metadata and each listed chapter's required files; context-specific eligibility is checked for the selected target.

### Preview and dependency boundary

`novela preview <workspace> <chapter-id> --draft-mode quick --instruction <text>` is a read-only draft-context command. Its JSON contains the full proposed messages and visible parameters, ordered source manifest, per-source body character/byte/token estimates, source SHA-256 hashes, and warnings. Hashes also cover the project and chapter metadata used for selection and eligibility. Messages separate writing instructions, story data, any legacy approved outline and the final assignment; all source bodies are included without summarization or truncation.

Token estimates use `ceil(UTF-8 bytes / 4)`. The total estimate includes the serialized messages, reserved completion budget and configurable safety margin. Unknown capacity produces a warning. Exceeding an author-supplied capacity warns and returns exit code 1 while preserving the complete output. Invalid workspaces return code 2 without a partial preview. Exit code 0 indicates a successful offline preview. The CLI accepts author-supplied model and capacity values and can show the Venice streaming payload with `--provider venice`. The application additionally provides explicit approval, matches the serialized request to the preview, verifies source hashes and checks the model against the catalog before generation.

Python 3.11+ is required. PyYAML is the only runtime dependency for this slice; pytest is the development extra. FastAPI/Uvicorn are declared in an optional `server` extra, without implementing HTTP routes. The frontend contains only a directory placeholder. No OpenAI SDK, database, embeddings, agents, worker service or network client is installed as part of this slice.

### Milestone 4.2 — Long-term continuity

Each chapter can have an optional `continuity.md` with versioned YAML front matter. Records bind a stable ID to an exact quote and occurrence in a SHA-256-bound saved body. A development links to its original record and is dated by its own chapter. Eligibility follows the current chapter order, the target's optional timeline anchor, canonical source status and explicit availability and reader-reveal boundaries. The local archive surfaces stale evidence, broken links and damaged optional files.

Continuity discovery uses local matching against instructions, selected current recaps and eligible Bible aliases. Authors explicitly attach a quote or its paragraph. The generic context picker excludes continuity files. Draft approval and acceptance revalidate the source binding. A draft with no continuity selections omits the excerpt section.

The chapter record is the entry point for reviewing continuity proposals. Enable Suggest continuity details under Finish chapter and choose Review and save detail on a proposal. Reviewing and dismissing details and confirming summaries operate locally. The optional analysis setting extends the existing single approved chapter-analysis completion. Evidence-backed proposals remain in the analysis run until reviewed; accepted details require an exact saved selection. Manual summary confirmation checks both saved prose and summary hashes, retains prior analysis provenance, and hides that analysis's proposals.

### Milestone 4.3 — Independent editorial reviews

The optional review view reads either the current saved manuscript or the full proposed body from a completed candidate. The server reconstructs draft, continuation and revision candidates with the same merge rules used for acceptance. The source binding records the project and manuscript hashes, reviewed body digest, and candidate ID and digest when applicable.

**Review chapter** opens Review Mode from a saved manuscript or a completed candidate. The main pane shows the reviewed Markdown, source, chapter title and word count. The workspace header, chapter browser and Story Bible stay in place. The main pane shares the manuscript view’s title styling and prose alignment, and the review sidebar takes the place of Draft settings. **Exit review** restores the writing view and its reading position, with draft instructions, model and unsaved edits available. On narrow screens the review sidebar becomes a collapsible panel beneath the reader, with chapter navigation still available.

Setup starts with dialogue, continuity and sequencing selected for authors without saved review preferences. Review preferences are separate from drafting. The **Model** row contains the shared review model and catalog refresh. **Advanced settings** holds per-check reference and model overrides, and completion ceilings when limits are enabled.

**Shared references** starts at **This chapter only**. Select eligible Story Bible entries, character profile fields and outfits, earlier chapter manuscripts and summaries, target chapter notes, shared memory, and selected continuity excerpts. Every check uses the shared selection by default, including checks enabled later. **Reuse eligible draft references** adds eligible draft paths, their selected character details and outfits, and the selected continuity excerpts to the shared picker. Chapter notes still require individual selection. The API has no dedicated review attachment for original plot beats or the drafting instruction.

In **Advanced settings**, **Customize references** starts with a copy of the shared selection and keeps independent choices for that check, including an intentionally empty selection. **Use shared references** resets one check. **Use shared references for all** clears every reference override. The collapsed summary counts customized checks selected for the next review. Shared selections and overrides are saved locally per workspace and chapter. When opening a chapter with no saved reference preferences, Novela initializes overrides from the most recent original review that retained per-check settings, when one exists. Each saved selection stays with its own check. The shared selection starts empty, and the author can explicitly reset the imported overrides.

**Preview** resolves shared selections and overrides into the existing per-pass evidence input. The backend applies the same source eligibility, timeline and capacity checks and prepares an immutable batch of independent requests. The preview shows the source, known or unknown cost, and each check's effective references, model and estimates. Open the exact payload to inspect the rendered evidence, including character details and excerpts. **Back** discards the approval in the UI. An explicit **Approve and run paid checks** sends the batch. Passes run sequentially under the existing single-generation lock. Ordinary failures allow the remaining passes to continue. Stale sources and cancellation stop dispatch. An explicit retry creates a fresh preview for unsuccessful passes. The backend reuses the saved evidence for each pass, including reference paths, continuity excerpts, and saved character profile field and outfit choices. Older records are readable and supply the evidence settings they retained.

All five checks request Markdown from any supported text model. Each finding carries the check's priority, an exact manuscript passage, an editorial comment, supporting evidence when available, and a suggested fix. The backend recognizes headings, numbered findings, bold labels, multiline quotations and Markdown fences. It validates each finding independently and retains up to five recognized findings. A standalone **No findings** report completes the check without notes. Unstructured text, invalid findings and empty feedback produce **Completed with unparsed feedback** when the provider reports completion.

During execution the sidebar shows elapsed time, current activity and the checks that have returned. **Run details** distinguishes completed, completed with unparsed feedback, incomplete provider response, failed provider request and cancelled. The approved preview remains accessible during the run and for the current visit. Cancellation becomes available once the server assigns a run ID and takes effect at the next backend cancellation check. Retries require a new preview and explicit approval. Formatting issues never trigger another provider request automatically.

Editorial batches use the existing workspace-local run records and stay out of candidate history. Request records retain exact payloads on opt-in. Results retain per-pass status, available usage and estimated cost, validated findings and author decisions, including findings and decisions in older JSON review records. Each new pass saves its original visible response as it arrives in `runs/<id>/<pass>-feedback.md`, including partial responses. Provider reasoning deltas are excluded and reported reasoning token counts remain in usage. Novela saves the first 100,000 characters per check and discloses any local truncation. Provider output-limit stops are shown as incomplete. **View original feedback** in Review Mode shows the saved text alongside recognized notes. On workspace reopen, interrupted runs become incomplete and their saved feedback remains accessible. Earlier batches are available in **History**. Opening Review Mode, viewing feedback or returning to a note makes no completion request.

**Review notes** shows one active finding. **All notes** scans or filters by check and priority and includes controls for KEEP, dismissed and addressed notes. The editorial comment and suggested fix are displayed verbatim. Supporting quotations have a separate verification status. **New review** returns to setup and keeps earlier batches available.

Selecting a note with a verified unique passage reveals its highlight in the main Markdown reader. **Return to passage** reveals it again after scrolling away. Ambiguous, missing and stale passages retain the reported quote and feedback in the sidebar. **Edit passage** opens the existing manuscript editor with the verified range selected and the note beside it. Manual editing without a preselected range remains available for an eligible manuscript. Candidate findings become revision-ready after explicit acceptance and an identical saved body. Saving or cancelling an edit returns to the note. A successful prose save retains the existing revision backup and stale-write checks and makes **Mark as addressed** available as a separate author decision.

**Select for revision** is independent from manual editing. A separate replacement preview sends the one verified span, up to 320 characters of surrounding prose on either side, selected findings and expressly selected evidence. The author explicitly approves generation and separately accepts the candidate replacement. Acceptance uses the existing workspace, lock, backup and atomic replacement protections and rechecks the editorial sources.

### Milestone 4.4 — Compact prompts and candidate checks

- Draft, Continue, Revise and selected editorial replacements share the same prose renderer. It omits unused groups and uses compact, escaped JSON to retain exact selected Markdown, including Unicode, CRLF, punctuation, scene breaks and whitespace. Sources carry their type and a meaningful or stable disambiguated title. The local manifest retains source paths, eligibility, hashes and measurements. The full request is separately inspectable before approval.
- Continuation includes the existing manuscript once. Revision sends explicit before, selection and after boundaries. Editorial replacement retains its 320-character surrounding limits and passes only author-selected findings and evidence. Selected recaps retain ending state and uncertainty. Continuity excerpts retain explicit knowledge qualifiers and knowers when present. Private continuity notes, unselected suggestions and unrelated editorial findings stay local.
- Chapter analysis uses a JSON schema when the current catalog explicitly advertises response-schema support for the model. Chapter Review uses the Markdown feedback workflow regardless of response-schema support.
- Creative requests use the selected model's inference defaults throughout, including editorial replacement. Streaming, usage and Venice's explicit system-prompt setting remain in the approved request. The request includes an output ceiling only when limits are enabled. Legacy editorial ceilings are readable when retrying saved reviews.
- Completed or interrupted candidates show advisory checks outside the prose for apparent wrappers, approximate word targets, output-limit truncation and missing visible prose. Reasoning exhaustion is identified only when a length stop and usage show that reasoning consumed the reported completion tokens. Acceptance still requires a completed candidate with visible prose. Candidate storage, comparison, reload and **Copy all** preserve the exact response. Older candidates derive checks from the saved response and available result metadata.

The fictional quick-draft comparison measures UTF-8 bytes in message content and estimates input at one token per four bytes, rounded up. These measurements exclude message envelopes and are separate from the conservative request-budget estimate.

| Fixture | Before bytes | After bytes | Estimated tokens before | Estimated tokens after |
| --- | ---: | ---: | ---: | ---: |
| Empty context and no directives | 547 | 399 | 137 | 100 |
| Five selected references and one shared directive | 2,678 | 2,209 | 670 | 553 |

### Milestone 4.5 — Story Bible sources and reconciliation

Story Bible Import accepts local text, Markdown and pasted text. Preview is read-only. UTF-8 and UTF-8 with BOM are detected. Windows-1252 requires an explicit choice and can be previewed without replacing undecodable bytes. Unknown formats can be archived raw. No account integration or undocumented export schema is assumed. Source files are archived verbatim and pasted text is stored as its UTF-8 representation.

Each ordered source batch uses its SHA-256 identity under `.novela-sources/<snapshot>/`. The manifest records source labels, encoding, byte digests and half-open Unicode character ranges over decoded text. It also records unassigned, skipped, linked and reviewed merge decisions. Existing entries remain untouched. Merge creates a new draft and keeps the reviewed copy of the matching saved file.

Confirmation binds the sources, split and duplicate decisions, workspace, project hash and saved entry hashes. The app stages the original bytes and validated Markdown before publishing a manifest. New imported files remain undiscoverable and ineligible until the final manifest exists. The import view can resume a staged write against the same project and saved entries. It can also roll back generated drafts that still match their staged hashes while retaining the source bytes. Repeated byte-identical batches return the existing snapshot.

An author-selected Paige snapshot governs comparisons until explicit transfer. The author reviews each imported reference and chooses its availability chapter. A different baseline invalidates earlier imported approvals until reviewed again. A conflicting reference needs explicit reconciliation while Paige governs. Transfer records the selected baseline ID and time in project metadata. Transfer leaves drafts in draft and preserves source snapshots. Source archives and comparison artifacts are outside all writing context paths.

### Milestone 4.6 — Versioned character profiles

A character retains its stable Markdown path and ordinary front matter. Structured conversion adds profile version 1, optional field records, outfit variants and chapter-keyed changes in YAML. Each attribute has a stable ID, editable group and label, multiline value and visibility. The editor keeps unknown profile properties and optional custom fields. Conversion saves the exact preceding body under the timestamp-independent body digest in the private source area. The Markdown body becomes the optional compact writing reference after review. Legacy characters continue to send their full chosen body and display a warning.

Appearance and Personality show populated key-value rows in saved order. In the Story Bible editor, authors can add attributes from optional suggestions or enter their own Unicode label and group with a multiline Markdown value. They can rename, reorder and change visibility without changing a field ID or its chapter references. Saving requires a name, group and value for every attribute. Matching labels in the same group are flagged for review and retained as separate fields. The existing save and writing-reference approval govern when custom attributes become eligible context.

The same renderer serves creative previews, editorial evidence and offline CLI preview. The CLI accepts repeatable `--context PATH`, an explicit `--no-context` selection and repeatable `--profile JSON` choices. It includes approved eligible appearance and personality cues, explicitly selected extra fields and at most one selected outfit. Private fields never enter the renderer. At a flashback, the value comes from the latest canonical change at or before the existing timeline boundary. An outfit can have the same availability boundary. Profile or reference edits require review again. An existing approved preview freezes the full saved character hash, so subsequent changes invalidate delivery. Imported profiles also remain subject to Story Bible source reconciliation.

Local mapping proposes fields from labeled passages. Selected text analysis requires a separate single-use approval, shows the provider request and available cost estimate, and validates exact source excerpts and proposal fields. Proposals remain reviewable. A visible reaction can be marked as a single reaction, and the author decides which fields to use. Appearance and visual continuity is an optional editorial pass using the same selected evidence controls.

### Milestone 4.7 — Local visual references and selected-image analysis

**Analyze image** sits beside **Edit appearance** in the character profile. The panel accepts file selection, drop, and clipboard images. The backend verifies, decodes, and normalizes single-frame PNG, JPEG, and WebP using Pillow. It checks an 8 MiB per-image limit, a 12 MiB batch limit, a 4096 pixel longest side, and a 12 megapixel limit. The transmitted copy follows the displayed orientation and omits source metadata. **Keep locally** saves the full-size normalized copy under `.novela-assets/characters/<entry-id>/` with a stable asset ID and workspace-relative path. One-time copies live in the pending request in memory. Resizing only changes the copy prepared for the request. The source file and any retained full-size copy keep their original dimensions.

The panel uses the current writing model when the loaded catalog confirms vision. Catalog models must advertise `supportsVision`. An explicit single-image capability takes precedence, and `maxImages` limits multi-image requests when supplied. Novela allows up to two images if the catalog confirms multiple images without giving a limit, and caps local selections at 40 images. Venice receives a chat completion with one user message containing text and Base64 `image_url` parts. The preview shows the exact ordered delivery copies, their dimensions and hashes, the comparison text, any additional author instructions, model, and budget. The image parts in the textual payload preview use placeholders. Only **Approve paid request and analyze images** sends a completion. [Venice vision request format](https://docs.venice.ai/guides/features/vision) · [Venice model catalog](https://docs.venice.ai/api-reference/endpoint/models/list)

Advanced settings default to a 4,096-token completion budget and accept whole-number budgets of at least 128 tokens. The reasoning effort menu lists only catalog-advertised levels for the selected vision model. Model default omits the request parameter. Approval verifies that the chosen level is still advertised. [Venice completion parameters](https://docs.venice.ai/api-reference/endpoint/chat/completions) The preview checks the model context capacity and shows the effective budget, with a warning when an enabled global ceiling lowers the requested value. Capacity and catalog-rate cost estimates include text and a planning allowance of 256 tokens per 512 × 512 tile of the outgoing image dimensions, rounding both axes up. The allowance is a local heuristic. Post-run usage shows provider-reported totals and any reported image-token breakdown. Pricing based on reported usage remains an estimate at catalog rates.

The request carries nonprivate structured appearance, including custom labels and the author-set image analysis lock, plus labeled appearance canon and relevant prose from the original legacy entry. The comparison uses the latest saved structured values and preserves author-defined measurements. The preview flags differing structured and legacy values and includes both sources for review. The prompt inspects overall build and proportions, hair, facial features, complexion, species-specific features, and identifying details. It treats suggested keys as an inspection checklist and omits hidden details, inferred measurements and intimate anatomy.

Repeatable Markdown observations carry a label, value, numbered views, visible evidence and an assessment. The backend validates keys and view references, normalizes common aliases and combines repeated values across views. Observations distinguish new information, matches, conflicts and uncertainty. A matching legacy field can be copied into the structured profile with the exact saved value. Conflicting legacy observations, disagreements between stored sources and claims tied to unstructured legacy prose are surfaced for manual review. Locked and private fields cannot be changed through image analysis. The parser retains valid observations at the completion limit. The run shows the reason and original Markdown for each rejected observation, with embedded media data omitted. The app sends one completion per approval and leaves retries to the author.

The workspace, character revision, legacy and structured canon digest, retained asset digests, and ordered prepared payload bind the single-use approval. Vision runs share generation locking and cancellation. After approval, the image analysis panel shows the approved model, image count, elapsed time, and current status. The Stop image analysis action becomes available once the run starts, and the panel shows when a stop request is pending. In **Appearance suggestions**, **Select all suggestions** selects or clears every available suggestion in the current run. Individual selections remain editable. Saving selected new appearance fields creates selection-only attributes through the existing profile save. A change to a matched value needs an explicit approval and a canonical chapter, and creates a dated profile change while retaining the baseline and preceding records. Clothing, accessories, equipment, and temporary presentation suggestions require a canonical chapter selected in the analysis menu. The preview names the selected chapter, and the choice carries into saved run history and preselects the chapter when an author reviews a chapter-state suggestion. Authors can adjust the chapter and phase before saving. Accepted changes preserve their source views, digests, available asset paths, and visible evidence. Prior visual run results remain readable in history. Image bytes stay out of Markdown and run records, and images are excluded from later writing and review requests.


### Character identity, chapter state and reference notes

**Profile** uses character profile version 1 on the existing Markdown path. Finish Chapter proposes appearance and personality attributes with a group, label, value and an exact quotation from the saved manuscript. The request includes the stable identifiers and effective values of eligible attributes on included, approved entries at the chapter's timeline boundary. Private and selection-only attributes stay out of the comparison request. The analysis classifies established information as Known, genuinely new attributes as New, compatible details as Refinement, contradictions as Conflict, and temporary or chapter-dependent details as Chapter state. It may name custom groups and labels for supported lasting details.

The backend checks supplied identifiers against the workspace and the fields offered in the analysis. Exact timeline-effective values, normalized labels, and common aliases such as Eye Colour and Eyes help suppress repeat proposals. Competing values, multiple matching fields, and model-reported uncertain matches require author review. Profile changes use only the author's explicit editor changes.

Selected attributes prepopulate the structured profile of a new character draft. For existing characters, Finish Chapter shows refinements and conflicts with their proposed value, available established value, and exact evidence. Authors can dismiss a proposal for that analysis run, inspect its passage in the saved manuscript, or open the Story Bible. Changing an established value requires editing and saving the attribute in the Story Bible. A new attribute staged there starts as selection-only. The saved profile hash protects editor saves, and changes to the manuscript, relevant Story Bible references, or timeline invalidate the analysis proposal. The editor retains manual creation, renaming, editing, ordering, deletion, visibility controls and writing-reference approval.

**Chapter state** uses optional `character_history.changes` front matter on the same file. Each record names a chapter, phase, and state slot. The slots cover outfit, presentation, a named temporary condition or a directional relationship toward another character’s stable path. Authors can select an existing named outfit variant, record a chapter-specific outfit, clear inherited state or add a selected chapter override. Named variants reuse their existing visibility and availability. An assignment to the variant’s availability chapter can supply that chapter’s opening when explicitly set there.

The resolver applies the latest eligible value for each slot. An explicit opening change overrides inherited state at the start. An ending change takes effect for that chapter’s ending and subsequent eligible chapters. Prior records require a canonical chapter at or before the target’s existing `timeline_after` boundary. Within that boundary anchored scenes are ordered after their anchors. Scenes sharing an anchor follow reading order among themselves. A flashback tied to an earlier chronological point does not replace state from a later point. The selected chapter’s saved ending is visible in the editor. Requests use opening state so the model can recognize changes as they unfold in the manuscript. The two directions of a relationship are attached to their respective subjects and shown together from either character, with independent values and history by relationship type.

**Reference notes** uses dated `character_history.notes` on the same file. Notes have a category and source chapter, and can be held until a later availability chapter. Draft character entries stay outside canonical context. Canonical notes require both their source and availability to be eligible. Existing `updates_entry` lore remains in its own Markdown file with its own status, provenance and availability, and appears under the linked character. Readers of legacy profiles continue to use the existing Markdown body plus eligible attached history.

Accepted analysis facts retain their exact manuscript quotation and body digest. Chapter-dependent records retain those citations when the author refines their wording. Saving a recap alone leaves the Story Bible untouched. Approval after preview uses the existing single completion, source checks and usage accounting. Structured suggestions remain optional and validation separates bad records from the recap. Regeneration checks exact normalized stored values and the evidence for a previously accepted change in the same chapter. Semantic equivalence beyond those checks relies on the analysis comparison and author review.

Drafting, editorial passes and Finish Chapter comparison share the chapter-state resolver. Selecting a character for writing or review includes eligible profile fields, opening state, relationships and notes. Linked notes are sent once when explicitly selected alongside their character. Hidden profile fields and private outfit variants stay local. The request preview shows the rendered character context and estimated token contribution, and approval hashes include the linked lore, affected character entries and chronology sources used to render it.

### Story Bible import and AI-assisted migration

**Add sources**, **Analyze sources**, and **Review and import drafts** run inside the Story Bible workspace. Authors can drop or choose multiple Markdown and TXT files or add pasted text. Advanced settings hold source labels, encoding, separators, keep-whole behavior, raw-only archiving, and access to the source authority controls. Both modes recognize supported WriteWithPaige `Type:` markers, including Markdown emphasis around the marker. Manual mode uses local section boundaries and author decisions without contacting a provider. The archive retains every exact original byte, including unselected passages and raw-only files.

AI-assisted import uses the configured provider and text model catalog. The app keeps explicit export entries together when possible. It splits large excerpts at paragraph or line boundaries for transport, then groups related findings by normalized titles, supported aliases, and saved identities. Each batch has an exact request preview, token and cost estimate when available, and single-use approval. The normal provider completion settings apply, including Venice’s explicit system prompt option. Previewed comparison material includes relevant saved identities and approved text or eligible structured fields where available. The preview identifies omitted comparison material. The review also checks the full local identity index for duplicates.

Each response uses simple Markdown. The parser handles headings, list items, emphasis around labels, and optional quotation wrappers. A batch can return multiple entry blocks, or `No entries found` when appropriate. Every detail must have an exact, single-line quotation from the specified excerpt and a value taken from that quotation. Grouping and custom labels are separate from the quoted value. The importer validates the category and excerpt, and stores zero-based, half-open character offsets into the decoded source. This example extracts a custom appearance field.

```markdown
## Entry: Solenne
- Category: character
- Source: S1
- Evidence: Solenne has two silver scales along her tail.
### Appearance: Tail scales
- Group: Distinguishing features
- Value: two silver scales
- Evidence: Solenne has two silver scales along her tail.
- Assessment: new
```

The other detail headings are `Alias`, `Personality`, `Clothing`, `Equipment`, `Relationship`, `Note`, and `Content`. Findings can include optional `Match`, `Chapter`, and `Related` labels. A chapter mention is a review hint. Author-selected chapter IDs, state phase and relationship destination determine when and where accepted details are stored. Assessments are `new`, `established`, `conflict`, or `uncertain`. App validation can mark additional conflicts or duplicates. Raw responses, usage and partial findings are retained in local run records. Reopening a prepared source batch restores its attempts. Retrying an incomplete batch requires a fresh preview and approval, and completed batches are skipped.

The review shows evidence for each proposal and reuses the structured appearance and personality editor. Accepted character details populate the existing profile, chapter state and reference notes. Dates for chapter state and reference notes must be resolved before those details can be included. New entries, including writing directives, are saved as drafts. Context approval requires an explicit availability decision and any required reconciliation with the selected source authority. The app checks the saved contents at approval. Imported structured fields start as selection-only and authors can change that visibility in the character editor.

Matched identities produce archived updates to a single existing entry. Archiving leaves the destination unchanged. Applying a reviewed update is a separate action that checks the destination hash and source authority. Conflicts require explicit approval and conflicts in reference prose require a reviewed replacement. Dated appearance and personality additions use optional per-field availability. Dated corrections to an existing attribute use its chapter changes, preserving earlier values and visibility. An updated structured profile follows the existing writing-reference review before use. The archive preserves the source evidence and the saved comparison copy.
