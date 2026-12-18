# Novela — repository instructions

## Source of truth
- Read `docs/TechDoc.md` and `docs/Novela-Next-Milestones.md` before making changes. `docs/TechDoc.md` defines the approved architecture. `docs/Novela-Next-Milestones.md` defines the milestone order, scope, and acceptance criteria and tracks implementation progress.
- Follow the user's latest explicit instructions. If they change the design, record the change in the docs; do not silently expand scope.
- Work in small milestones with tests. At the end of a task, record the actual changes, commands and tests run, results, unresolved issues, and the next step in `docs/Novela-Next-Milestones.md`. Never report unrun tests as passing.

## Architecture guardrails
- Local-first, single-author, novel-agnostic application. Python/FastAPI backend; React/TypeScript/Vite frontend using Node.js tooling.
- Markdown and YAML front matter are the workspace storage; JSON for operational run records. No database, embeddings, autonomous agents, background worker services, or cloud accounts in MVP.
- Venice first through a thin OpenAI-compatible provider boundary. Do not hardcode a preferred model ID or pricing. Provider capabilities and terms apply.
- Context is explicitly selected by the author. Validate references and warn about invalid or oversized context; never silently truncate it. Preview the actual outgoing request.
- The backend owns file paths, generation target and operation. A response becomes a proposed draft; never automatically overwrite locked chapters or update canon.
- Keep private novel files outside the public code repository. Use fictional, non-sensitive examples in tests. Never commit credentials, real manuscripts, unpublished lore, or private run logs. Use environment variables for secrets; redact them in diagnostics.
- No live or billable API requests without explicit user approval. Use mocked provider responses for automated tests.
- Keep dependencies minimal. No framework changes or additional infrastructure without a concrete reason and user approval.

## Working style
- First inspect the repository and preserve existing work.
- Implement only the requested milestone; prefer simple, deterministic code.
- Use tests for file boundaries, metadata, context assembly, and non-destructive draft handling as relevant.
- Report changed files, test outcomes, assumptions, and remaining blockers. Do not publish or push to a remote unless explicitly requested.
