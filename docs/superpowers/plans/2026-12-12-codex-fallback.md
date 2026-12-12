# Codex fallback implementation plan

**Goal:** Use the installed, ChatGPT-authenticated Codex CLI as an optional fallback for unresolved text and image questions, retaining preview by default.

**Architecture:** Add a structured CLI adapter behind the existing solver factory and FallbackSolver. Use a content-keyed per-question cache and existing compose methods with strict answer validation. Fetch OpenEdu image attachments through the existing session into an ignored local cache; the model receives question data and attached images, never cookies or credentials.

**Authorization:** User requested connecting this assistant as an LLM. Local `codex login status` confirms ChatGPT authentication. No model override is requested; CLI uses its default model. New inference is a separate call, not reuse of the chat transcript.

## Constraints and review focus

- No changes to proctoring/access control; no real answer submissions during implementation checks.
- CLI runs in an isolated temporary directory, read-only, ephemeral, with shell, plugins, hooks, subagents and web search disabled; arguments are a list, prompt is stdin, no shell expansion.
- Require JSON schema output, validate status/cardinality/unique option text, and fail unresolved on timeout, CLI errors, malformed output or unknown answers.
- Images are downloaded only for an explicitly enabled vision fallback. Bound HTTPS OpenEdu hosts/redirects, byte size and image magic; never forward account cookies to the model.
- Existing default backend stays OpenAI for compatibility; configure this user's local backend to Codex after verification. Per-run LLM opt-in remains required for URL workflows.
- Automated tests mock CLI and HTTP; real CLI checks consume existing Codex access/limits and perform no OpenEdu answer POSTs.

## Two-pass URL workflow

Apply complete POLYVSP answers first. Batch only unresolved, uncached fields into one CLI invocation with conflicting references and images. Recheck transcribed questions against the database. Validate IDs, option mappings and complete problems before submission. Stop on partial credit or uncertain submission.

## Tasks

- [x] Add failing text/JSON/cache/error tests; implement `src/solvers/codex_solver.py`, backend selection/configuration, and strict composition.
- [x] Add failing image/redirect/size/vision tests; implement `src/images/openedu_images.py`, excluded question attachment paths and guarded vision fallback routing.
- [x] Run full pytest and scoped/full static checks; exercise a real structured Codex response and authenticated preview without answer POSTs.
- [x] Document backend/auth/image support/limits, configure local backend, version the update, commit and publish.

Baseline: commit `bac8143`, 181 passed / 1 upstream xfailed; full Ruff 88 inherited findings, full mypy 46 inherited errors. Installed CLI supports `exec --output-schema`, `--image`, `--sandbox read-only`, `--ephemeral`, `--ignore-user-config`, feature disabling and stdin prompts. Official references: https://learn.chatgpt.com/docs/non-interactive-mode and https://learn.chatgpt.com/docs/auth.
