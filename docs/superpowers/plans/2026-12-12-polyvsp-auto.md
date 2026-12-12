# POLYVSP URL Automation Implementation Plan

> **Execution:** Inline in this session, as requested by the user. Reuse the existing checkout and branch `feature/polyvsp-integration`.

**Goal:** Read the linked OpenEdu test and optionally submit complete, resolved answer payloads using POLYVSP.

**Architecture:** A dedicated `PolyVSPTestRunner` orchestrates the existing OpenEdu API/parser and reference session. It submits only with an explicit run argument, keeping existing reference solvers and their submitting-processor guard unchanged. CLI preview is the default; optional LLM fallback requires a separate flag.

**Tech Stack:** Existing requests, BeautifulSoup, Pydantic and pytest/responses.

**Spec:** User follow-up: implement automatic reading, answering and submission for the linked test. Original constraints remain applicable: no changes to proctoring/access control; reference mode remains the default.

## Global Constraints

- Exactly one linked vertical; do not traverse or submit other tests.
- Reuse existing login and sequence parser, including its proctored-sequence exclusion.
- Validate HTTPS OpenEdu URL and cross-check course/sequence/vertical identity before login or requests.
- Fresh HTML before reading; no completion publishing for videos or reading materials.
- Resolve all fields of a problem before one submission. Skip unresolved/unsupported, completed and closed problems.
- No resubmission/reset/retry of answer POSTs; stop after a wrong score or uncertain HTTP outcome.
- Default preview; `--submit` explicitly enables writes for this run. `--llm-fallback` explicitly enables the existing fallback pipeline.
- Passwords use hidden terminal input; no credentials in chat/logs.

## Review Focus

- A pasted URL must not select another course or redirect credentials to a foreign host.
- One unknown question must prevent a partial problem submission without preventing other independent resolved problems.
- Stale cached HTML or persisted solved flags must not override fresh server state.
- Duplicate wrappers or an interrupted POST must not consume another attempt automatically.
- A blocked/proctored or closed test must remain untouched, and preview must make zero problem/completion POSTs.

### Task 1: URL runner and report

Files: create `src/automation/polyvsp_test_runner.py`, `tests/test_polyvsp/test_auto.py`.

Interfaces: `parse_test_url(url) -> tuple[CourseID, SequentialBlockID, VerticalBlockID]`; `PolyVSPTestRunner(app, session, submit=False).run(url) -> TestRunReport`.

- [x] Add failing tests for URL validation, preview/no writes, actual single/multiple/select/fill/table payloads, complete-only submission, unsupported continuation, completed/closed skip, selected vertical, duplicate wrappers, wrong scores, HTTP failure and proctored exclusion.
- [x] Implement per-wrapper parsing via existing parser, strict block/payload validation, fresh read and one-shot submission/report.
- [x] Run new and existing tests; inspect actual request counts and POST paths.

### Task 2: CLI and login integration

Files: create `src/ui/polyvsp_auto.py`; modify `main.py`, `src/ui/menu.py`; test CLI entrypoints in `test_auto.py`.

Interfaces: `run_polyvsp_url(url, submit=False, llm_fallback=False) -> TestRunReport | None` with existing terminal login.

- [x] Tests: preview default, submit flag requires URL, standalone reference remains offline, explicit LLM opt-in, menu preview/submit mode, hidden password input.
- [x] Add `--polyvsp-url`, `--submit`, `--llm-fallback` and normal menu item 8, preserving existing options; add reference menu item 11.
- [x] Reuse existing auth with getpass; print summary and prevent legacy solver selection from this entrypoint.

### Task 3: Verification and publishing

Files: README, `docs/user/polyvsp.md`, report and validation logs.

- [x] Document exact commands for the user's link, preview vs submission, account requirements, unresolved handling and one-attempt behavior.
- [x] Run full pytest, scoped and full Ruff/mypy; report inherited findings separately.
- [x] Review changes and access/proctoring diff; commit logical units and publish through the existing feature branch.

## Starting evidence

Prior commit `a26868b`: 116 tests passed / 1 upstream xfailed. Full Ruff: 94 inherited findings; full mypy: 46 inherited errors. Reference workflow and cache are ready. No local OpenEdu cookie file was present when implementing the initial feature, so a real-account submission cannot be claimed without a subsequent authenticated run.

## Completion record

181 passed / 1 upstream xfailed after header-only and answer-list formatting regression fixes. Scoped Ruff and mypy pass for 20 source files; full Ruff reports 88 inherited findings, full mypy the same 46 inherited errors. Reviewed and covered gated access, server errors with apparently valid scores, invalid numeric scores, header-only questions, strict multi-answer format expansion, preview summaries and CLI preview/submit through real entrypoints with mock HTTP. Original `src/openedu/oed_parser.py`, auth providers, OpenEduAuth and LICENSE remain unchanged. An authenticated read-only URL run also completed with answer POSTs blocked; no agent-initiated real answer submission is claimed.
