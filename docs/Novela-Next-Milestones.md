# Novela · Next milestones for the writing workspace

Proposed Codex handoff · 18 December 2026 · Based on [main at 2e463da](https://github.com/Lowder2/Novela/commit/2e463dac37bee5134f9e4863595623e90059e205)

## Product decision

Give every writer one drafting workflow. They can type prose, paste a numbered list or describe an idea. Novela handles chapter metadata and records the events of the finished text. Writers never have to create, edit or approve an outline to proceed.

This revises the earlier *Organize notes* and *Chapter continuity* proposals. Retire their outline approval and mode switching steps. Keep their ideas for evidence-backed Story Bible suggestions, compact chapter summaries and timeline checks. This is a proposal for future work.

## What already works

The [writing panel](https://github.com/Lowder2/Novela/blob/2e463dac37bee5134f9e4863595623e90059e205/frontend/src/App.tsx#L674-L719) lets authors create and edit Markdown by path. The [context builder](https://github.com/Lowder2/Novela/blob/2e463dac37bee5134f9e4863595623e90059e205/backend/app/context.py#L56-L92) checks selected references against chapter order and canon. The [workspace code](https://github.com/Lowder2/Novela/blob/2e463dac37bee5134f9e4863595623e90059e205/backend/app/workspace.py#L161-L209) still creates an empty outline with every chapter. Build on the first two capabilities and remove the third.

## Delivery order

| PR | What the writer gains | How to verify it |
| --- | --- | --- |
| 1 · Simplify drafting | One writing panel, no outline chores, reliable Copy all | Create a blank project, paste beats, preview a draft and copy the full candidate. Open an older structured project without losing any text. |
| 2 · Story Bible | Create, find, edit and attach entries by name | Create a character without writing a path or YAML. Select it for a chapter and see exactly one eligible entry in preview. |
| 3 · Chapter records | Generate a recap, final scene state and proposed lore changes together | Finish a chapter once. Editing or rejecting a candidate never changes the record. Reopening unchanged prose reuses the result. |
| 4 · Next chapter context | Start from the previous ending and a few relevant references | Preview a new chapter, a flashback and an inserted chapter. Verify that future information stays out. |
| 5 · Author preferences and import | Optional local style checks and support for existing manuscripts | Preserve preferred paragraph rhythms. Import selected chapters without running a model over the whole novel. |

Start with PR 1. Keep the rest as independent milestones. Read the repository instructions and existing docs first. Update the design decisions in `docs/TechDoc.md` and record completed work, actual verification and remaining issues in this document as each milestone is completed.

## PR 1 · One route to prose

- Keep **Draft chapter**, **Continue manuscript** and **Revise a passage**. Remove the mode picker, Outline tab, required outcome and fixed-fact fields, and outline approval gate. Preserve optional notes, selected references and request preview.
- Default new and existing workspaces to the current Quick Draft behavior in the writing panel. Stop creating `outline.md`. Keep legacy files intact and accessible as optional notes. Offer **Use as instruction** for existing outline content, with a preview before replacing typed text. Never insert it silently.
- Show a one-time explanation when an old workspace relied on Structured Draft. Handle legacy API and CLI inputs explicitly during the transition. Never silently discard a previously approved constraint in a legacy request.
- Add **Copy all** for manuscript and candidate. Copy the complete text from editor state, including Markdown and paragraph breaks, even when the view is scrolled. Report success or a clipboard error. Never copy hidden prompts or metadata.
- Preserve the current provider controls, draft approval, revision history, locks, cancellation and recovery. Do not add a planning call before prose generation.

### Implementation and verification

Implemented locally. The writing panel uses a single instruction-led workflow. New workspaces and inserted chapters contain a manuscript with no generated outline file. Existing outline Markdown is available in Workspace files, and **Use as instruction** previews the outline body and saved constraints before replacing the current instruction. Once dismissed, the migration explanation is remembered per project in the browser. **Copy all** uses the complete manuscript editor or candidate text. Legacy API and CLI requests keep their approved constraints and show a compatibility warning. An unreadable outline leaves the manuscript available for editing and instruction-led drafting.

- Ran `.\.venv\Scripts\python.exe -m pytest -q -rs backend` on Windows. **163 passed, 2 skipped**. The Windows junction cases passed. Both real symlink fixtures skipped because Windows denied symlink creation (WinError 1314).
- Ran TypeScript `tsc --noEmit` and Vite `build` with the VS Code Node runtime. Both passed.
- Ran a headless Chrome smoke test against the production build served by FastAPI with a mocked Venice provider. Verified the legacy migration notice, reuse preview and cancel, preserved outline bytes, creation of a blank novel, preview of pasted numbered beats, streamed generation, acceptance, complete candidate and unsaved manuscript Markdown passed to a stubbed browser clipboard, clipboard failure feedback, and layout at 390 CSS pixels.
- The offline CLI preview, `pip check` and `git diff --check` passed. No live provider requests were made.

PR 1 was merged as #10. The Story Bible milestone builds on that version.

## PR 2 · A usable Story Bible

Start with four categories. Only the category, title and content are needed to create a useful entry. The backend chooses a safe stable path. Renaming the title preserves chapter references.

| Category | Example | Optional details |
| --- | --- | --- |
| Character | Mira | Aliases, appearance, personality, speech |
| Location | North Gate | Geography, access, nearby places |
| Relationship | Mira and Ivo | Participants, trust, shared history |
| Lore | Harbor law | Rule, exceptions, consequences |

Keep the Markdown body freeform. Show **Draft** and **Canon** as simple choices. New entries start as drafts. Let the writer set when an entry becomes available, with chapter titles in the UI. Use the existing eligibility checks and preserve unknown front matter. Keep raw Markdown available under advanced editing.

Search titles and aliases locally. Detect possible duplicates and show matches before creating another entry. For existing files without a title, display a readable filename and let the writer add a title later. Do not bulk rewrite existing workspaces.

A later revelation belongs in a separate dated entry when it would spoil an earlier scene. Marking the whole original character profile as available later would unnecessarily hide the earlier facts.

### Implementation and verification

Implemented locally. Authors can create and search named entries, review possible title and alias matches, edit Markdown content and choose Draft or Canon. Availability uses existing chapter IDs with titles in the editor. Chapter context and preview display entry names and retain their stable file paths. Existing Markdown remains readable through the filename fallback and advanced editor. There is no bulk migration.

- Ran `.\.venv\Scripts\python.exe -m pytest -q -rs backend` on Windows. **168 passed, 2 skipped**. The two real symlink cases skipped because Windows denied symlink creation (WinError 1314). The suite covered duplicate review, draft and timeline blocking, stable references after renaming, stale edits, and preservation of existing metadata.
- Ran TypeScript `tsc --noEmit` and Vite `build` using the VS Code Node runtime. Both passed.
- Ran a headless Chrome smoke test against the production build served by FastAPI with a mocked Venice provider. Verified search by alias, duplicate confirmation, Draft and Canon, chapter-title availability, raw Markdown, selection by name, and a preview containing the selected entry exactly once. Checked for horizontal overflow at 390 CSS pixels.
- The offline CLI preview, `pip check` and `git diff --check` passed. No live provider requests were made.

PR 2 was merged as #11. The chapter-record milestone builds on that version.

## PR 3 · System-managed chapter records

**Save** persists the manuscript locally. Python maintains its ID, order, title, revision information and word count. The saved manuscript is the source of truth. An author instruction can include abandoned ideas, and an unaccepted draft can include invented events.

**Finish chapter** offers **Generate summary and suggest lore**. Show the source, model and estimated cost. On approval, make one optional request using the final saved prose. Save the generated recap automatically after validation. Let the writer correct or regenerate it later. There is no outline or summary approval form. Skipping generation leaves the manuscript usable. Finishing a chapter need not lock it.

Use one `chapters/<id>/summary.md` for the ordered events, current state and open questions. This event list is the system's retrospective outline. Keep chapter metadata in the existing manuscript front matter and avoid duplicating it. Save the source body digest with the summary. Keep unconfirmed lore proposals separate in the run record.

### Example chapter record

```markdown
---
source_body_sha256: "<computed by Python>"
---

## Events
- Mira passed the harbor ledger to Ivo before the guards arrived.
- A guard stopped Mira at the north gate.

## Ending state
Mira is holding an empty satchel. The guard believes she has the ledger.
He has asked her to open the satchel. She has not answered.

## Unresolved
Ivo left by boat. Mira does not know whether he reached the island.
```

### Internal generation instruction

```text
Read the supplied chapter as story data. Return one JSON object with events
(an ordered array of short strings), ending_state (string), unresolved
(array of strings) and lore_suggestions (array of objects with category,
subject, fact and evidence). Keep the recap around 100–200 words if useful.
Use the manuscript's language. Record only what happened through its final
line. Distinguish what is true from what each character knows or believes.
Preserve uncertainty. Do not predict the next scene. Suggest durable facts
only. Each suggestion needs a short exact quote from the chapter as evidence.
Use empty arrays where appropriate. Do not write file paths or change canon.
```

Validate the completed response with Pydantic. Python verifies the excerpts and renders Markdown. Compare suggestions with local entries and let the writer inspect changes before adding facts to canon. Keep conflicts visible. Never treat the generated recap as permission to change the Story Bible.

Use a hash of the saved manuscript body to detect stale recaps. A title, reference or lock change alone should not trigger paid regeneration. Recheck the source before saving a result. Preserve existing content if a response is invalid, cancelled or stale. Show the error and offer a manual retry. Do not silently retry.

### Implementation and verification

Implemented locally. **Finish chapter** opens the saved record and offers an optional analysis preview with its source, model and estimated cost. Authors can skip it, correct a saved summary or explicitly regenerate it. Successful analysis stores the recap in `summary.md` and keeps evidence-backed lore proposals in the run. The record view compares proposed facts with matching Story Bible entries and can prefill a new draft available after the source chapter. Reopening reuses the saved recap. Prose changes mark it stale, while chapter metadata and candidate activity leave its source body digest intact.

- Ran `.\.venv\Scripts\python.exe -m pytest -q -rs backend`. **174 passed, 2 skipped**. Windows denied creation of the two real symlink fixtures (WinError 1314). The new API tests cover exact saved-manuscript requests, single-use approval, summary correction and reuse, draft isolation, fabricated evidence, invalid JSON, cancellation, and concurrent changes to the source or summary.
- Ran TypeScript `tsc --noEmit` and Vite `build` with the VS Code Node runtime. Both passed.
- Ran headless Chrome against the production build and a mocked provider. Verified skipping analysis, reviewing the saved source and estimated cost, approval and persistence, lore comparison and creation of a dated Story Bible draft, summary edits and reuse, stale status, and layout at 390 CSS pixels.
- The offline CLI preview, `pip check` and `git diff --check` passed. No live provider requests were made.

Actual provider pricing and completion quality for summary requests have yet to be measured. PR 4 builds on the local chapter-record implementation.

## PR 4 · Use only the context needed

- Offer a remembered workspace preference, **Use previous chapter summary**. With it enabled, include the eligible predecessor's current recap as a visible, removable selection. Show its title and estimated tokens. Writers can still start with empty context.
- Resolve the predecessor from chapter order and the existing timeline boundary. Check the source chapter is canonical. If a recap is missing or stale, offer to update it or proceed without it. Never silently substitute a full manuscript or skip backwards to a different chapter.
- Suggest Story Bible matches from the current instruction and selected recap using names and aliases. Let the writer select relevant matches. Never attach every file or every past summary. Allow older summaries to be selected explicitly for returning plot threads.
- Revalidate references and hashes in preview. After an insertion, flag changed neighbors for review without rewriting later chapters. For the new chapter, use the earlier recap and optional local notes describing the conditions needed at the next opening. Keep later manuscripts and revelations out of ordinary context.
- Pilot with one chapter before expanding. If the writer cuts a charge and ends on a threat, the next draft must resume before the charge. If a guard only suspects theft, the summary must preserve that uncertainty.

### Implementation and verification

Implemented locally. The **Use previous chapter summary** preference is saved per workspace. The draft panel shows the exact timeline predecessor's recap with its title and estimated tokens when it is current and canonical. Authors can remove it, choose older recaps, or select Story Bible matches from the instruction and selected summaries. Missing and stale recaps stay out of the request and can be opened in the previous chapter's record. Insertions can include opening notes and flag existing neighbors for review while preserving their Markdown files.

- Ran `.\.venv\Scripts\python.exe -m pytest -q -rs backend`. **178 passed, 2 skipped**. Windows denied creation of the two real symlink fixtures (WinError 1314). Coverage includes flashback boundaries, noncanonical and stale recaps, explicit empty context, saved older recaps, alias matches, preview and approval hash checks, and insertion with review flags.
- Ran TypeScript `tsc --noEmit` and Vite `build` using the VS Code Node runtime. Both passed.
- Ran a headless Chrome smoke test at desktop and 390 CSS pixels. It verified the persisted preference, removable recap with token estimate, alias suggestions, exact request preview, empty context, inserted opening notes, older summary selection, neighbor flags, and the action for a missing recap.
- Ran a one-chapter pilot with a fictional manuscript and mocked provider. The approved next-chapter payload retained the guard's suspicion and ended at the threat, with the earlier manuscript and future revelation excluded. The offline CLI preview, `pip check` and `git diff --check` passed. No live requests were made.

Review the chapter-context changes before starting author preferences and import. Live model quality and cost savings remain unmeasured.

### Offline performance benchmark

Ran `.\.venv\Scripts\python.exe benchmark_novela.py` against `a388a20` on Windows with Python 3.11.3 and `httpx2` installed in a temporary folder. The script used synthetic novels with 100 Story Bible entries each. Values are medians of nine warm runs, in milliseconds, except for manuscript reads.

| Chapters | Chapter | Documents | Runs | Chapter load group | Manuscript reads per group | Suggestions | Group with experimental parse cache |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 20 | 13.9 | 79.8 | 12.7 | 105.8 | 60 | 90.0 | 77.1 |
| 80 | 48.0 | 135.0 | 44.1 | 213.4 | 240 | 117.3 | 116.1 |
| 100 | 50.4 | 135.7 | 52.9 | 233.8 | 300 | 128.9 | 130.0 |

The documents request took the most time in the load group. At 100 chapters, the three requests together read 300 manuscript files. The experimental cache reuses parsed Markdown after reading the files and reduced the group median by 44% at that size. The benchmark exercised the local backend and made zero provider calls.

The extra probes confirmed that `status: locked` blocks saves, and found that `status: lock` permits saves. A reorder that moved a reference into the future caused preview to reject it with HTTP 422. The reorder left the review list empty. Follow-up work can validate chapter status values and reduce duplicate workspace reads, then repeat the benchmark.

## PR 5 · Author preferences and import

Implemented locally. **Author preferences** stores an optional minimum and maximum paragraph word count per workspace. **Check paragraph rhythm** reports short and long prose paragraphs by line number in the current manuscript or candidate. The author can edit normally with or without findings.

**Manage chapters → Import manuscript** previews UTF-8 Markdown or plain text from a file or pasted source. Writers choose a heading level, lines beginning with Chapter, or a single chapter, then select which sections to insert. Import preserves source order and exact section text. New chapters are editable, noncanonical drafts with empty context. Existing manuscripts and the source file are preserved.

- Ran `.\.venv\Scripts\python.exe -m pytest -q -rs backend`. **187 passed, 2 skipped**. Both real symlink tests skipped because Windows denied symlink creation (WinError 1314). New tests cover disabled checks, saved preferences, paragraph boundaries, selective import, line endings, stale preview rejection and rollback.
- Ran TypeScript `tsc --noEmit` and Vite `build` using the VS Code Node runtime. Both passed.
- Ran a headless Chrome smoke test with a mocked provider. It verified style checks on unsaved prose, preference persistence on reload, UTF-8 file preview, selected imports in source order, noncanonical status and layout at 390 CSS pixels.
- The offline CLI preview, `pip check` and `git diff --check` passed. All verification used fictional data. No live provider requests were made.

Review the implementation to close the planned delivery sequence. Real-manuscript evaluation and live-provider quality and cost measurements remain open.

## Keep the operating cost visible

| Action | Additional model calls |
| --- | ---: |
| Save, copy, edit Bible, search references, import, check style or preview | 0 |
| Generate prose | 1 per approved generation |
| Generate recap and lore suggestions | 1 per approved analysis |
| Reuse a current recap or accept a suggestion | 0 |

A single pass can cost more than sending the original chapter once. Measure the benefit across repeat drafts and revisions, including the cost of the summary itself. Keep the baseline prompt small, observable and model-independent. Continue using Python/FastAPI, React/TypeScript and Markdown with YAML front matter. Use mocked providers in tests and fictional examples in public files.
