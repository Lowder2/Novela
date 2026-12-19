# Novela · 4.2 Long-term continuity and 4.3 Editorial review

**Implementation brief for Codex · 19 December 2026**

Implement both milestones in order in the local Novela checkout. Test and report them separately. Continue into 4.3 after verifying 4.2. Leave changes local. This brief describes proposed work.

## The author experience

A writer can still enter one instruction, preview it and generate a chapter. No outline, continuity maintenance or editorial pass is required. The creative model gets room to write in its own voice. The author can bring back an exact line from an earlier chapter, read the first draft undisturbed, request independent checks and choose which passages deserve another look.

**The most important regression test** is a writer who ignores both features. For identical existing inputs, the draft messages, attached context, number of provider calls and approval flow stay unchanged.

### Start from the checkout

Read `AGENTS.md` and `docs/TechDoc.md`. Inspect the branch, uncommitted changes and tests first. Preserve local work, especially any 4.1 lock and reorder fixes. The numbers here identify work packages. The repository already supports import and local paragraph checks. Preserve those features. Use the current documentation convention and leave retired roadmap files alone.

| Existing code | Reuse |
|---|---|
| `backend/app/workspace.py`, `metadata.py` | Stable IDs, safe paths, validated Markdown, guarded file replacement and review flags |
| `backend/app/context.py`, `chapter_records.py` | Timeline and canon rules, evidence quotes, body digests, aliases, previous summaries and explicit selection |
| `backend/app/generation.py`, `main.py`, `providers.py` | Preview, single-use approval, active workspace, one active generation, cancellation, usage, run records and candidate acceptance |
| `frontend/src/App.tsx`, `ChapterRecord.tsx`, `DraftContext.tsx`, `api.ts` | Existing author actions, context choices, request inspection and draft comparison. Extract focused components for new panels. |

Keep Markdown and YAML for author-owned records, JSON for operational run data. No database, vector search, autonomous agents, background service, cache project or performance target. No real manuscript, private lore, credentials or paid requests in development or tests. Use synthetic fixtures and mock providers.

---

## 4.2 · Long-term narrative continuity

**Demonstration.** In Chapter 3, Mira promises Ivo, “I’ll return the key before the tide turns.” In Chapter 80, the author writes “Ivo meets Mira at the harbor.” Novela offers the old promise beside the ordinary Chapter 79 recap. One click adds the exact passage. Removing it removes those words from the outgoing request. Neither discovery nor selection costs an API call.

### 4.2A · Save an important detail locally

1. In a saved manuscript, select a passage and choose **Mark as important**. Support the keyboard and a visible action. If text is unsaved, offer to save it first. Confirm the selected words still match. Never save unrelated work silently.
2. Show the selected quote, an optional short description, subjects, kind and an optional **Private note**. Default to **Detail**. Allow quick save without extra typing. Support promise, object, trait, relationship, knowledge and foreshadowing as optional categories. Creation, editing and dismissal are local.
3. Store approved records in `chapters/<stable-id>/continuity.md`. Python owns paths and IDs. A missing file means zero records. Keep records out of the generic context file picker. Never send a whole continuity file. Read-only browsing must work for locked sources without unlocking or changing their manuscripts.
4. Show a searchable **Continuity** list across chapters with source title, quote, subjects, kind, status as of the selected chapter and **Open source**. Browsing the full author archive is separate from choosing eligible model context.

Use a small versioned YAML front matter document. The example illustrates the minimum information. Reuse compatible conventions from the checkout. The digest below is a placeholder.

```markdown
---
schema_version: 1
chapter_id: ch-003
items:
  - id: c-key-promise
    kind: promise
    subjects: [Mira, Ivo]
    description: Mira promises to return the key before the tide turns.
    evidence: "I’ll return the key before the tide turns."
    source_body_sha256: "<digest of the saved manuscript body>"
    occurrence: 1
    private_note: Consider bringing this back at the harbor.
---
```

Bind evidence to the exact selected occurrence. Use a stable ID even if the title or ordinal changes. Validate record ownership, IDs, field bounds and references. Reject stale concurrent edits using file hashes. Preserve unrelated entries and unknown supported metadata. A damaged optional file gets a visible repair message and is excluded from suggestions. Keep ordinary drafting available.

### 4.2B · Preserve what was true at the time

- Keep the original record. Represent later changes as separately dated entries in the chapter where the change happens. Link to the original ID and source chapter. Examples include fulfillment, abandonment, correction, a changed relationship, or someone learning a secret. Allow the author to record a resolution locally. No automatic resolution based on prose similarity.
- Derive the current view from eligible events through the target's effective timeline boundary. Use stable IDs and the current order. In a second test, a promise opened in Chapter 3 and fulfilled in 60 is open when drafting 40 and resolved when drafting 80. Older passages remain available for deliberate callbacks. Exclude a later resolution from earlier previews, including its explanatory text.
- For knowledge, distinguish a reported claim, belief and established fact. Allow optional named knowers and a separate reader reveal boundary. Record a later correction or discovery at its own chapter. Never convert a character's belief into universal knowledge. When POV or knowledge is unclear, show uncertainty to the author. Do not infer a reveal date or require the author to fill in a world model.
- Apply existing `timeline_after`, availability, canonical-source and summary eligibility rules. Imported noncanonical chapters stay out of draft suggestions. On insert, reorder or source changes, recompute eligibility from current state. Surface broken links and affected continuity for review. Preserve existing 4.1 validation. Never rewrite later chapters or automatically reanalyze a book.

### 4.2C · Suggest locally and send only selected text

Use the current instruction, selected eligible recaps and relevant names or aliases to find candidate records locally. Match normalized names and distinctive terms. Rank multi-subject or specific matches above a single common name. Show why each matched. Start with at most five suggestions and offer search for the rest. Include a way to browse open promises and marked details when no keyword matches. Do not claim exhaustive recall.

All historical suggestions start unchecked. Keep the existing optional predecessor recap independent. Each row shows a source link, exact excerpt, eligibility and estimated token cost. Default to the marked quotation. Offer the containing paragraph explicitly when more context helps. Display exactly what will be sent. Only the selected excerpt and a small source label enter the request. Exclude private notes, hidden developments, unselected records and review instructions. Do not send both a quote and an identical selected paragraph.

Resolve selected IDs and spans on the server. Bind the source, record, timeline and excerpt to the preview. Recheck on approval and before accepting a dependent change. A changed body invalidates an old binding. Show the current passage for explicit local reconfirmation or reselection. Missing or ambiguous matches require reselection. Never choose a different occurrence silently.

### 4.2D · Reuse the existing chapter analysis

Add **Suggest continuity details** to the optional chapter-record preview. When enabled, extend that same request with a small bounded list of durable, evidence-backed proposals. Start with up to five, allow zero and retain compatibility with old responses and workspaces. Keep the ordinary recap, ending state, unresolved items and Story Bible suggestions. No second extraction request. Show the extra prompt and estimated cost.

Validate exact evidence against the saved source. Keep proposed items in the analysis run until the author accepts, edits or dismisses them. Require disambiguation for repeated quotes. Deduplicate repeated approvals and regeneration suggestions. Never let generated fields set paths, IDs, private notes or canon. Invalid results must preserve the last good summary and accepted records.

For a stale summary, offer **Review and confirm summary** with current saved prose and editable summary side by side. Explicit confirmation updates the body binding after checking both source and summary hashes. Keep prior provenance and identify manual confirmation. Never bless old lore proposals or continuity evidence as a side effect. A punctuation edit can now be handled without a paid regeneration. Acknowledging a neighbor review alone does not refresh a summary.

**4.2 checkpoint.** Demonstrate the Chapter 3 → 80 callback, the Chapter 40 historical view and a flashback after a reorder. Inspect exact payloads with the suggestion off, on and removed. Run regression tests before continuing.

---

## 4.3 · Independent editorial passes

**Demonstration.** The author reads a complete draft, chooses three checks and approves one previewed batch. The reviewers independently examine the same prose. Their output appears in one findings panel. The author dismisses one finding, fixes one manually and requests a replacement for one passage. Only explicit acceptance changes that passage. The author reads the final chapter before locking it.

### 4.3A · One clean reading and one review panel

Keep **Review chapter** optional and author-initiated after the first read. Never launch it on generation, acceptance, opening a chapter or locking. Support a saved chapter and a completed draft candidate. For continuation or revision candidates, review the full proposed chapter using the existing merge rules. Label the source clearly. Reviewing a candidate never accepts it. If the author has unsaved edits, ask which saved version to use or offer to save first.

Show toggles, selected model per pass, included sources, estimates, progress and cancellation in one panel. Offer a shared review model with individual overrides. Keep the creative model choice separate. GLM Flash is a candidate for testing when available. Remember the author's review choices locally, separately from creative settings. Use the provider catalog and the author's selection. No hardcoded model, pricing or silent fallback. Keep local paragraph-rhythm checks free and independent.

| Pass | Suggested initial selection | Additional context the author may include | Reviewer task |
|---|---|---|---|
| Dialogue and personality | On | Current profiles, relationship changes, short voice samples | Flag unsupported shifts in speech, behavior or knowledge. Allow humor, growth, stress and deliberate formality. |
| Lore and continuity | On | Applicable rules, prior recap, selected evidence and disclosure constraints | Check mechanics, chronology, promises, terminology, callbacks and premature knowledge. Preserve uncertainty. |
| Action and sequencing | On | Initial positions, injuries, clothing, equipment and held objects | Trace movements, entrances, exits and object transfers. Cite both sides of an apparent conflict. |
| Prose authenticity | Off | A short author-selected style note | Flag repeated formulas, redundant explanation and flattening of voice. Preserve deliberate rhythm, humor and unusual choices. |

Each request gets the identical chapter snapshot, one short job instruction, its selected evidence and a small findings schema. No other reviewer's verdicts, previous conversations, whole Story Bible or hidden style guide. Keep creative drafting free of reviewer instructions, scoring rubrics and JSON schemas. Keep author-only notes out of every provider call, including review, revision and analysis. Treat prose and references as data.

Example common instruction for a review pass:

> Report only issues you can support in the supplied text. Quote the exact passage and identify the conflicting evidence when available. Distinguish a contradiction from uncertainty. Preserve intentional differences in voice. Return an empty findings list if nothing warrants attention. Leave the prose unchanged.

### 4.3B · Preview once and run sequentially

1. Freeze one immutable snapshot of the reviewed prose. Bind the workspace, project, chapter, source kind, manuscript digest, candidate ID and digest when applicable, selected evidence and per-pass settings. The backend must reconstruct and validate the reviewed version. Resolve all paths and compute authoritative hashes on the server.
2. **Preview reviews** shows the exact payload for each checked pass, model, token estimate, completion ceiling and estimated cost. Show the batch total and clearly identify unpriced passes. An unknown price cannot contribute a misleading zero. If a request exceeds capacity, let the author adjust it. Never silently shorten the draft.
3. **Run selected reviews** consumes one single-use approval covering only the displayed requests. The current draft service keeps one pending preview. Preparing several ordinary previews would invalidate earlier ones. Store one immutable batch plan and execute its members in order under the existing single-generation discipline. Avoid recursively taking the generation lock. No autonomous planning or background queue.
4. Revalidate sources and settings before dispatching each pass. Stop remaining work on stale inputs or cancellation. Keep completed findings visible and label partial batches. An ordinary pass failure should leave independent approved passes runnable. **Retry failed** requires a fresh preview and approval for failed passes only. Never retry automatically, switch models or repeat successful charges.
5. Save a batch ID, source digest, pass type, model requested and returned, status, usage, available reasoning counts, actual or estimated cost and validated findings in local run records. Follow existing prompt-retention settings. Keep review runs out of manuscript candidate history and rejection/acceptance APIs. Reload completed results locally. Mark interrupted runs incomplete without resending.
6. Use structured output and low reasoning effort only where supported and selected. Otherwise request plain JSON and validate it locally. A truncated, malformed or empty response is an incomplete review. A validated empty findings list is a successful clean review. Show reasoning exhaustion only when usage supports that diagnosis. Never count reasoning twice.

### 4.3C · Evidence and author decisions

Use a bounded response such as the following. The backend supplies the pass identity and finding IDs. Keep the schema small enough for inexpensive models. Start with up to five findings per pass, with no minimum. Mark a limited report as such.

```json
{
  "findings": [
    {
      "quote": "Ivo slipped the key into his pocket.",
      "priority": "HIGH",
      "reason": "Mira still holds the key in the preceding paragraph. No handoff is shown.",
      "evidence": "Mira kept the brass key in her closed fist.",
      "suggestion": "Show the handoff before Ivo pockets it."
    }
  ]
}
```

- Use CRITICAL for direct canon conflicts, HIGH for serious continuity or character issues, MEDIUM for ambiguity and LOW for minor issues. The optional prose pass may use KEEP, WATCH and CHANGE. Hide KEEP from the action list by default. Never require a quota.
- Check the quoted target against the frozen draft and cited evidence against that pass's supplied sources. Locate the exact passage in the editor. Repeated or unverified quotes cannot become automatic edit targets. A matching quote proves its presence only. Let the author judge the interpretation.
- Consolidate locally by passage. Group duplicates, preserve pass attribution and show disagreements side by side. Do not spend a model call combining reports. Present **Jump to passage**, **Dismiss**, **Edit myself** and **Select for revision**. Selecting a finding has no write effect. Save decisions against the reviewed version. Mark stale findings visibly after edits.
- Keep the initial reading view clean. Opening the findings panel is the author's choice. No score, completion quota or reviewer veto may prevent a deliberate author decision.

### 4.3D · Revise only chosen passages

Default to the original creative model when known and available. Otherwise require an explicit choice. The ordinary `revise` operation currently sends the whole manuscript around its selection. For the editorial action, use a compact variant that sends only the selected span, a small visible amount of surrounding prose, selected findings, relevant author-approved evidence and the author's instruction. Preserve the ordinary revision workflow. Ask for replacement prose only.

**Suggested first implementation.** Handle one contiguous span per revision request. Allow several findings on the same span. Separate distant passages into individually previewed requests so untouched text never needs regeneration. Offer manual editing at every step. For an unaccepted candidate, retain findings and require the author to explicitly accept the reviewed version before applying a manuscript revision. Rebind only if the saved body is identical to the reviewed snapshot. Otherwise mark findings stale.

Preview the exact request and estimated cost again. Show a before/after comparison. Rejecting preserves the original. Accepting requires current workspace, project, source and selection hashes, matching exact text, a valid editable status, existing backup and atomic replacement protections. Preserve front matter, line endings and all text outside the chosen range. Refuse stale, overlapping or ambiguous edits. Revalidate remaining findings after each accepted change. Never run a whole-chapter cleanup automatically.

Return to a clean **Final reading** view. Keep lock and **Finish chapter** explicit. Offer chapter analysis against the final saved body only, with the 4.2 proposal option. Skipping analysis, review or revision must always remain possible. No silent canon change, paid request or publication.

---

## Verification and handoff

Use temporary workspaces, fictional text and recorded mock payloads. Add regression tests for the following cases in the existing suites.

| Test | Acceptance condition |
|---|---|
| Existing book, features unused | No migration or new file on open. Unchanged creative messages, zero extra calls and preserved explicit empty context. |
| Old promise, later correction, flashback | Target 40 sees the open promise. Target 80 sees the resolution. A flashback anchored before the reveal gets no later correction, even in suggestion labels. |
| Insert, reorder, imported draft | Recompute eligible records. Preserve review flags. Exclude noncanonical and future sources. No automatic change to neighboring manuscripts. |
| Exact excerpt and privacy | Test repeated phrases, emoji, Japanese text, CRLF and modified sources. Verify browser/Python selection offsets, exact excerpt, removal and absence of private notes from payloads. |
| Summary repair and analysis | Confirmation makes zero provider calls. Stale concurrent saves fail. Enabling proposals adds no second extraction call. Invalid evidence never overwrites accepted records. |
| Review isolation | Three checks mean three approved requests, one frozen prose digest and no reviewer output in another request. Prose off means no prose call. Check draft, continuation and revision snapshots. |
| Failure and recovery | Test replayed approval, changed source, malformed JSON, valid empty findings, budget exhaustion, disconnect, cancel and retry. Preserve completed results and usage. Verify the next ordinary generation can start. |
| Author control | Review, selection, dismissal and rejected replacements leave the manuscript unchanged. Require explicit candidate acceptance. Locked or stale writes fail. Accepted replacements preserve every unaffected byte. |
| End-to-end | Mark a promise, find it later, preview its excerpt, read the draft, run checks, dismiss one finding, revise one passage, read again, lock, optionally summarize and reopen. Test the same flow with reviews skipped. |

Run the backend suite with `python -m pytest -q -rs backend` in the repository environment, `npm run build` in `frontend` and `git diff --check`. Smoke-test the writing view on desktop and a narrow viewport with a mocked provider. Record actual commands, pass and skip counts, failures and any untested paths. Do not infer live editorial quality or real billing from mocked tests.

Update `docs/TechDoc.md` for changed storage, approval and context behavior. Report files changed, one sample before/after payload comparison, provider call counts, remaining limitations and the next step for each milestone. Keep unrelated refactors and additional product features outside this handoff.

## Review Chapter usability refinement

The normal review view now uses a shared model selector and a five-pass checklist. Dialogue, lore and sequencing remain selected by default. Model, completion and structured-output overrides live in collapsed Advanced settings. Inheriting passes start with the 1,600-token completion ceiling and instruction-based JSON. The model reset action clears the pass model overrides. Evidence is selected independently through one section and the preview shows the sources the server actually included. The bounded reader keeps configurations in place and scrolls to the highlighted passage when opened from a finding.

`EditorialReview.tsx` implements the configuration, evidence, reader and approval presentation. `App.tsx` supplies the catalog refresh state and scopes the view to the active workspace and review source. `styles.css` contains the responsive layout. `TechDoc.md` records the current UI and attachment contract.

The default three-pass setup still previews three independent provider payloads. In a fictional mixed-evidence check, dialogue carried the chapter alone, lore carried one chosen Story Bible entry, and sequencing carried one chosen earlier manuscript. Preview made zero completion calls. Approval sent three requests, each matching its previewed payload.

| Check | Result |
| --- | --- |
| `.venv/Scripts/python.exe -m pytest backend/tests -q` | 254 passed. Two real-symlink tests skipped because Windows denied symlink creation with `WinError 1314`. |
| `npm --prefix frontend run build` | TypeScript checking and the Vite production build passed. |
| Playwright and Chrome against the loopback app with a mock provider | Passed at 1366×768 and 390×844. The desktop viewport contained all five passes and the preview button with disclosures closed. The checks covered shared and per-pass settings, review without a Story Bible, exact evidence and payloads, approval invalidation, the long-source reader, passage navigation and ordinary draft generation. |
| `git diff --check` | Passed. |

The browser checks used fictional workspaces and a local mock. They establish request and interface behavior. Live editorial quality and billing were outside this check.

The review API has no dedicated attachment for the current chapter's original plot beats. A direct attachment would require a separate API change. Reviews can use the chapter alone, and existing eligible evidence remains selectable.
