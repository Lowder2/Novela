# Novela · Milestone 4.1 · Chapter locks and safe reordering

**Codex implementation brief · 19 December 2026 · Proposed after roadmap item 4 and before item 5**

Implement this milestone in the local Novela checkout, including regression tests, UI feedback and the documentation changes below. Keep it to one focused change. Read `AGENTS.md`, `docs/TechDoc.md` and `docs/Novela-Next-Milestones.md` first. Inspect the current branch and preserve unrelated work, including local benchmark notes. Reproduce each defect with a failing test before fixing it. If a fix is already present, verify the behavior and fill only the remaining gaps.

## Outcome for the writer

A typo must never turn a protected chapter into an editable one. A move that would break an existing reference must explain the problem before anything changes on disk. When a legal move changes the preceding chapter, tell the writer which chapters need a continuity check. Ordinary writing should require no new setup or outline.

## 1. Enforce manuscript editing status

**Reproduction.** In a synthetic workspace, manually change a manuscript's `status` from `locked` to `lock`. Reload it and submit a body edit using the current hash. The old implementation accepted the edit with HTTP 200. A correctly locked manuscript returned 409.

- Validate the manuscript's editing status centrally when loading it. Accept only the string values `draft` and `locked` after trimming and case folding, consistent with the current lock check. Continue writing canonical lowercase values through the API. Never rewrite a file merely because it was read.
- Reject missing, blank, non-text and unknown values through the existing workspace validation path. Show the workspace-relative filename, field, allowed values and how to correct the file and retry. Never guess the intended value or default to draft.
- Cover reopening a workspace and changes made by an external editor while Novela is running. Manual saves and candidate acceptance must recheck current state. Invalid or locked targets must remain unchanged. Keep the explicit unlock-only action and existing stale-hash protections. A valid locked chapter remains readable as context.
- Scope the rule to `chapters/<id>/manuscript.md`. Preserve separate rules for `canon_status`, Story Bible entries, notes, originals, chapter records and legacy outlines.

Start with `backend/app/workspace.py` and verify the save and acceptance paths in `backend/app/main.py` and `backend/app/generation.py`.

## 2. Validate a proposed order before saving it

**Reproduction.** Start with A, B. B explicitly references A's manuscript. Preview B successfully. Moving B ahead of A previously returned 200 and left the review list empty. Preview then returned 422. Keep the preview safeguard and detect the conflict earlier.

### Block newly broken references

- In `PUT /api/project/order`, keep the existing workspace identity, idle-state, project hash, ID permutation and `timeline_after` checks. Evaluate the proposed order in memory before calling the project writer. Never write a trial order and roll it back.
- Reuse the timeline rules in `backend/app/context.py`. Check all chapters whose eligibility could change, including unmoved chapters. Consider explicitly saved manuscript, original and summary references, and date-gated references such as Story Bible entries with `available_after`. Respect flashback anchors. Compare timeline eligibility under the old and proposed orders. Do not accidentally block unrelated moves because a recap was already stale. Keep full save and preview validation intact.
- If the move would turn an eligible saved reference into a future reference, reject it through the existing validation response (HTTP 422). Identify the dependent chapter and reference, explain why, and offer a concrete remedy. Preserve the current order, review flags, saved selections and all file bytes. Show the error in the writing view without losing the current selection or unsaved work.
- Example message — “Moving The Letter earlier would put its reference to The Crossing in the future. Remove that reference from The Letter or choose a different position.”

### Allow safe changes and flag continuity review

- For a legal reorder, compare each chapter's old and new effective predecessor using the existing timeline boundary. Include transitions to or from no predecessor. Merge changed chapter IDs into `context_review_chapters`, preserving existing flags without duplicates. Use one hash-checked atomic project update for order and flags. A no-op must not manufacture flags.
- Reuse the sidebar marker and **Mark context reviewed** action in `frontend/src/App.tsx`. Replace the insertion-only notice with wording that covers both paths, such as “Chapter order changed. Review this chapter’s references and continuity.” Preserve the existing insertion behavior. Acknowledgement clears only the selected flag.
- Refresh the previous-summary selection and invalidate obsolete previews after a successful move. Respect the author's preference and manual choices. Never silently replace a missing or stale recap with a full manuscript. Never rewrite, unlock or regenerate neighboring chapters. A lock protects chapter content. Keep legal ordering changes available.

## Acceptance checks

Use temporary fictional workspaces and mocked providers. Add these cases to the existing test suites.

| Scenario | Required result |
|---|---|
| Draft, locked, mixed-case or padded locked, invalid status | Draft saves. Locked variants block edits and acceptance. Explicit unlock remains possible. Invalid values fail clearly with no mutation. |
| External edit after opening or generating a candidate | A fresh save or acceptance cannot bypass the lock, validation or stale-source protection. Verify unchanged target bytes and no false acceptance record. |
| B depends on A, then B moves before A | Reorder returns 422. Order, flags and files are identical. B still previews successfully in its original order. Cover manuscript, valid original and current recap references. |
| A lore entry becomes unavailable, or a move violates a flashback anchor | Move is rejected with an actionable error. A valid anchored chapter with an unchanged effective predecessor gets no spurious flag. |
| A, B, C, D become A, C, B, D with no conflicting references | B, C and D gain review flags. A gains none. Keep any earlier flags. D now follows B. Reopen to confirm persistence and check the previous-summary preference both on and off. |
| No-op, existing stale recap, stale project hash and insertion | No-op adds no flags. Unrelated existing recap staleness does not veto a safe move. Stale project writes remain rejected. Insertion and individual review acknowledgement still work. |

Run the backend suite (`python -m pytest -q -rs backend` in the repository environment), the frontend build (`npm run build` inside `frontend`) and `git diff --check`. Smoke-test a blocked move and a legal move in the writing view, including reload and acknowledgement. Use the existing browser harness if available. Report any skipped checks and reasons.

## Boundaries and completion

- Keep Markdown and YAML authoritative. No SQLite, indexing, caching, latency targets, performance refactor or additional dependencies. Revisit performance only after the author observes a problem in ordinary use.
- Keep import, author preferences, automated batch summaries, broader recovery work and new lore models outside this change. Do not change prompt composition, add an outline requirement, use private manuscripts or call a live provider.
- Update the status and reorder contracts in `docs/TechDoc.md`. Record this milestone and actual results in `docs/Novela-Next-Milestones.md` without renumbering item 5. Leave author preferences and import as the next planned work.
- Return a concise summary of changed files, before/after reproduction results, commands, test totals, skips, risks and remaining issues. Leave the changes local. Do not push or publish.
