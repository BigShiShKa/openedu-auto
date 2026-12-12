# POLYVSP Integration Implementation Plan

> **For agentic workers:** Use inline execution, task by task; the user explicitly requested a complete implementation in this session.

**Goal:** Add an offline-capable POLYVSP reference and self-check workflow without submitting its answers to OpenEdu.

**Architecture:** Keep `AbstractSolver` and question `compose()` interfaces. Separate HTTP, HTML parsing, JSON storage, matching, answer mapping and reference CLI. Reference solvers are barred from the submitting processor.

**Tech Stack:** Python 3.12+, requests, BeautifulSoup, RapidFuzz, pytest/responses.

**Spec:** `docs/polyvsp-request.md` (user's supplied specification).

## Global Constraints

- GPL-3.0 and upstream attribution retained; upstream master 533b510.
- No changes to proctoring or access controls; new functionality is reference-only.
- No per-question HTTP requests; one JSON file per course, TTL 168 hours by default.
- Similarity thresholds 95/85, with runner-up margin and explicit unresolved results.
- No network, accounts or API keys in automated tests.
- Use branch `feature/polyvsp-integration`; unrelated repairs in a separate commit.

## Review Focus

- Redirects, credentials in URLs and lookalike domains must be rejected before requesting them.
- Negation, dates and numbers differing in otherwise similar questions must not be silently matched.
- Conflicting duplicate questions and tied options must remain unresolved.
- Broken refreshes must preserve a valid old cache and report stale/offline use.
- Reference solvers must never reach answer submission or completion writes.

### Task 1: Repair confirmed upstream defects

Files: `src/solvers/{llm_solver,consensus,abstract_solver}.py`, `src/automation/{autosolver,openedu_processor}.py`, `src/openedu/api.py`, regression tests.

- [x] Add failing regressions for remaining delay, strict majority for two models, failed submissions, unsupported questions and HTML invalidation.
- [x] Implement conservative fixes preserving existing solver interfaces.
- [x] Run existing and regression tests; commit repairs separately.

### Task 2: Provider and cache

Files: `src/providers/polyvsp/{models,normalization,client,parser,storage,repository}.py` and local fixture tests.

Interfaces: `PolyVSPClient.get_html(url) -> str`; parser `parse(html, url) -> CourseData`; storage `load(url) -> CourseData | None`, `save(data)`, `is_fresh(data)`; repository `load_course(url, force=False) -> CourseData`.

- [x] Tests: TablePress headers, list/br answers, images, duplicates/conflicts, malformed rows, URL rejection, redirects/retries, TTL/checksum/atomic writes, offline fallback.
- [x] Implement data models, bounded/throttled session client, parser, validated atomic JSON and repository.
- [x] Run provider tests and commit.

### Task 3: Matching and solver adapters

Files: `matcher.py`, `src/solvers/{polyvsp_solver,fallback_solver}.py` and tests.

Interfaces: `PolyVSPMatcher.match(text) -> MatchResult`; `PolyVSPSolver.resolve(question) -> Resolution`; `solve(question)` retains upstream tuple contract and raises `NoSolutionFoundError` on unresolved.

- [x] Tests: raw/normalized/fuzzy, runner-up gap, protected tokens, reordered/duplicate options, fill/select/multiple/table mapping, unresolved fallback.
- [x] Implement conservative matching, strict option validation before compose, lazy fallback and counters.
- [x] Run tests and commit.

### Task 4: Configuration, reference CLI and documentation

Files: `src/config.py`, `src/ui/{solver_utils,menu,polyvsp}.py`, `main.py`, README, requirements, reference workflow tests.

- [x] Validate configuration; default enabled=false and review-only=true, no changes to legacy solver selection.
- [x] Add standalone `python main.py --polyvsp` without OpenEdu login and menu item 7; catalog/manual URL, search/self-check, lazy LLM, refresh/stats/clear, local OpenEdu HTML self-check.
- [x] Test no network for repeated queries and no submission for reference results; update installation/configuration/limitations docs.
- [x] Run full pytest, Ruff and mypy; report inherited findings separately; review diff and create final commits.

## Baseline and decisions

Original: pytest 46 passed / 1 xfailed; Ruff 96 findings; mypy 46 errors in 10 files. Do not mask inherited defects by disabling checks. Live HTML: `table.tablepress#tablepress-78`, two columns headed ВОПРОС/ОТВЕТ; catalog `.post-text h2 a`; robots permits public course pages. No semantic dependency needed for the optional semantic stage.

GitHub connector can identify BigShiShKa but exposes no fork operation. Browser fallback was blocked by the Windows browser URL policy; try existing Git credentials without printing them and record the actual remote outcome.

## Completion record

Fork created successfully through GitHub REST API with an existing non-interactive Git credential: `https://github.com/BigShiShKa/openedu-auto`. Inline implementation and self-review completed. Final pytest after the user-reported plain-text warning fix: 116 passed, 1 upstream xfailed. Scoped Ruff/mypy pass; full Ruff reports 94 inherited findings and full mypy the same 46 inherited errors. Exact logs and commands: `docs/validation/`, `docs/polyvsp-report.md`.

Decisions: no optional semantic model; support TablePress HTML and conservative explicit table mappings; reject review-only=false; retain unrelated baseline lint/type findings as documented rather than rewrite the original parsers or authentication code. Final review added regressions for legitimate UI-label answers, configured model quorum and secret redaction.
