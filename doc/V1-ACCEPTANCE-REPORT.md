# Orchestrator Studio V1 acceptance report

[Handbook](README.md) · [Operator guide](adaptive.md) · [API](api.md#plan-revisions)

**Assessment date** 2026-12-19 · **Branch** `main` · **Starting commit** `624f2f2`

The working tree already included role management, acceptance, correction, dashboard, launcher, test and local configuration changes. The baseline was a copy of that working tree, including the uncommitted implementation. The comparison below describes the milestone delta. Studio's live SQLite database, subscription settings and user repositories were excluded from integration testing. No release, tag, push or merge into this checkout was performed.

## Scope and design review

The original scheduler already coordinated provider-specific quota waits, isolated Git worktrees, approval of host checks, retries, independent review and manual merges. Its handoff path clipped text from successful read-only dependencies. It had no durable worker report, mid-run dispatch barrier or separate decision for revised work.

- **Knowledge transfer** uses the existing completion and prompt paths. One final response can supply a report. Provenance is assigned by Studio and saved in the same transaction as success. Prompt construction checks direct dependency membership, run, status, attempt, revision and checkpoint. Evidence cannot authorize a command.
- **Replanning** leaves the deterministic DAG scheduler in charge. A validated discovery suspends dispatch, drains active readers and checkpoints partial work. The operator first authorizes the pinned read-only planner and then reviews the proposed assignments and exact commands. Proposed tasks have no executable step rows. Activation, command approval, retirement and the revision decision commit together.
- **Recovery** uses the existing WAL database with FULL synchronization and immediate write transactions. No transaction spans provider or Git I/O. Startup adds the revision table, adaptive run state and step columns. Legacy approvals, session IDs and plain read-only excerpts remain available. The [operator guide](adaptive.md#recovery-and-troubleshooting) explains each pause and the distinction between plan and acceptance revisions.
- **Review findings addressed** include dispatch after asynchronous preflight, stale worktree or task state, duplicate operator submissions, loss of an initial effort override, hidden handoff content in state broadcasts and a browser reload race in the test harness. The bundled launcher now enforces loopback even with an older all-interfaces setting. The local YAML was verified byte-for-byte against the baseline.

## Changed files

| File | Change | Purpose |
| --- | --- | --- |
| `backend/knowledge.py` | New schema, parser, filter and byte budgets | Transfer bounded observations in the existing turn |
| `backend/revisions.py` | New discovery contract, validation, bindings and checks | Preserve completed tasks and authorize exact assignments |
| `backend/adaptive.py` | New pause workflow, planner context, decisions and provider fixtures | Separate spending approval from execution approval |
| `backend/engine.py` | Integrate barriers, dispatch checks, handoffs, retry and recovery | Keep one execution and verification path |
| `backend/db.py`, `backend/config.py` | Additive migrations, transitions, atomic writes and `max_replans` | Protect history and bound cycles |
| `backend/adapters/antigravity.py`, `backend/adapters/codex.py` | Final structured outcomes, progress filtering and launch checks | Preserve native completion and explicit session rules |
| `backend/main.py`, `backend/serve.py` | Revision API, dry scenarios and loopback binding | Expose operator actions locally |
| `ui/index.html`, `ui/assets/adaptive.js`, `ui/assets/monitor.js`, `ui/assets/monitor.css` | Controls, comparison, history, graph, timeline and handoff details | Explain what happened and what would execute |
| `tests/test_knowledge.py`, `tests/test_revisions.py` | Contract and continuity tests | Validate provenance, limits and DAG constraints |
| `tests/test_adaptive.py` | Scheduling, SQLite, Git, command and recovery cases | Exercise all ten acceptance paths |
| `tests/test_adaptive_providers.py`, `tests/test_adaptive_ui.py` | CLI subprocess, API and browser tests | Check actual transports and rendering offline |
| `README.md`, `doc/README.md`, `doc/adaptive.md`, `doc/V1-ACCEPTANCE-REPORT.md` | Entry points, workflow and evidence | Make the milestone discoverable |
| `doc/api.md`, `doc/architecture.md`, `doc/configuration.md`, `doc/operations.md`, `doc/preview.md`, `doc/runs.md`, `doc/setup.md` | Update contracts, controls, startup and troubleshooting | Keep operator and developer instructions aligned |

## Reproduction and results

Local Linux environment with Python 3.15.2, Git 2.56.1, Chrome 157.0.8103.38 and Ruff 0.17.4. Tests used temporary Git repositories, databases, copied configuration, a local HTTP server, isolated Chrome profiles and controlled provider responses. The browser fixture disables server lifespan hooks and stubs quota refresh. No live inference or quota exhaustion was requested.

The baseline command was `STUDIO_TEST_CHROME=/usr/bin/google-chrome pytest -q` in the pre-edit copy using the same virtual environment. **219 passed in 46.39 s**. The final regression and focused measurement commands were run from the project root.

```bash
source .venv/bin/activate
STUDIO_TEST_CHROME=/usr/bin/google-chrome pytest -q --durations=10 --tb=short
pytest -q -s tests/test_adaptive.py -k 'explorer_to_writer or revision_git_and_approval'
python -m compileall -q backend tests
ruff check --isolated backend/{knowledge,adaptive,revisions}.py tests/test_{adaptive*,knowledge,revisions}.py
ruff check --isolated --select E9,F,I backend/{adaptive,knowledge,revisions,engine,db,main,serve,config}.py backend/adapters/{antigravity,codex}.py tests/test_{adaptive*,knowledge,revisions}.py
node --check ui/assets/adaptive.js
node --check ui/assets/monitor.js
git diff --check
```

| Test category | Passed | Failed | Skipped | Status |
| --- | ---: | ---: | ---: | --- |
| Existing core, safety, role, acceptance and correction suites | 219 | 0 | 0 | Pass |
| Knowledge contract and filtering | 15 | 0 | 0 | Pass |
| Revision validation and persistence | 19 | 0 | 0 | Pass |
| Scheduler, Git, migrations, approvals and recovery | 41 | 0 | 0 | Pass |
| Provider CLI fixtures | 18 | 0 | 0 | Pass |
| Adaptive HTTP and Chrome workflows | 3 | 0 | 0 | Pass |
| **Final suite** | **315** | **0** | **0** | **119.89 s** |

The baseline and final suites each produced one existing Starlette warning about the TestClient integration with httpx. Compilation, JavaScript syntax, whitespace, full lint for new modules and tests, and the selected Ruff checks passed. A separate `ruff check --isolated backend --statistics` still reports 20 existing diagnostics, down from 23 in the baseline. Comparing file, rule and message showed no additional findings. These include broad exception handling, exception types, collection syntax and a timezone conversion.

### End-to-end evidence

The named cases are in [test_adaptive.py](../tests/test_adaptive.py) unless otherwise indicated. These scenarios share fixtures and assertions. They are included in the totals above.

| Scenario | Result | Evidence |
| --- | --- | --- |
| E2E-01 · Discovery to implementation | Pass | `test_explorer_to_writer[False]` asserts a clean checkout, actual outbound constraint, file edit and successful local verification subprocess. |
| E2E-02 · Multiple agents | Pass | The `True` case sends both reports, excludes an unrelated third report and delivers the writer's decision to a later reader. |
| E2E-03 · Revised execution | Pass | `test_revision_git_and_approval`, `test_restart_boundaries` and the browser comparison show the first completion survives, the old third step never starts, and revised work waits for approval and passes verification. |
| E2E-04 · Rejection | Pass | `test_rejected_restart_and_cancel` reopens SQLite, checks the partial file at HEAD, rejects implicit resume and cancels. |
| E2E-05 · Planner quota | Pass | `test_planner_headroom_and_resume` checks zero and positive fixture headroom, the same explicit conversation, one pass and mandatory approval. |
| E2E-06 · Restart | Pass | `test_restart_boundaries` stops at request, checkpoint, authorization, planning, proposal, activation and revised execution. A fresh engine reopens the database, reconciles Git and waits. `test_atomic_activation_rollback` interrupts the decision write. |
| E2E-07 · Loop prevention | Pass | `test_live_path_stops_at_budget_without_another_planner` uses real Git and fixture adapters. Two revisions execute. The third discovery preserves all partial files and stops without another planner. |
| E2E-08 · Ordinary execution | Pass | Both explorer cases make one initial plan and zero revision calls. Existing quota, verification, rollback, review and merge tests also passed. |
| E2E-09 · Approval integrity | Pass | `test_revision_git_and_approval` rejects a superseded v2 and executes v3. `test_reject_executable_drift` changes definitions before approval, dispatch and host verification. |
| E2E-10 · Git integrity | Pass | The Git case checks the original branch and SHA, two worktree commits, exact final file set and positive manual merge eligibility. No project merge is needed. |

### Browser and provider compatibility

The [browser cases](../tests/test_adaptive_ui.py) used real headless Chrome at 1440 × 960 and 375 × 812. They covered launch, approval, missed proposal notifications, WebSocket reconnection, page reload, comparison, rejection and regeneration on mobile, activation and both explorer reports. They checked untrusted markup, missing actions in invalid states, horizontal layout and JavaScript errors. Rendered desktop and mobile screenshots were inspected. One intermediate test queried a document during navigation. Waiting for Chrome's new document ID fixed the harness race. Keyboard and screen reader behavior have no formal accessibility certification.

The [adapter matrix](../tests/test_adaptive_providers.py) ran nine cases per provider through local fixture subprocesses. It covered structured, legacy and malformed results, explicit replan requests, interrupted streams, nonzero exits, denials, quota and timeout. The tests checked explicit resume IDs, stripped key variables, disabled automatic updates and process exit. Existing tests exercised model pinning, read-only settings, quota parsing, CLI completion checks, host validation, worktree isolation and merge gates. This is offline protocol evidence.

## Resource observations

The measurement reads the actual UTF-8 writer prompt before and after its dependency block and the sum of SQLite `handoff_json` byte lengths for its direct sources. It excludes database page overhead and the existing raw result storage.

| Fixture | Before | After | Added context | Stored reports |
| --- | ---: | ---: | ---: | ---: |
| One explorer | 1,414 B | 1,981 B | 567 B | 349 B |
| Two explorers | 1,414 B | 2,327 B | 913 B | 694 B |

The focused three-case measurement passed in 1.71 s. A seven-source Unicode stress case enforced the 4 KiB individual and 16 KiB aggregate ceilings. There were zero summarization turns, zero extra planner calls on ordinary runs and one extra planner invocation per authorized successful generation in the Git fixture. Rejecting and regenerating used two additional calls. Each pass can have bounded retries. The selected monitor fetches details on state changes and reconnects without a new timer. A revised execution adds Git identity checks and database reads. Suite duration includes additional cases, browser work and machine load. A previous regression run overlapped part of the final run, so these timings are not an isolated comparison. No production latency, memory, token savings or subscription spending estimate was measured.

## Closure checklist

- [x] Versioned bounded reports, fallback compatibility, direct dependencies, provenance, restart persistence and UI inspection.
- [x] Validated requests, exclusive Git preservation, dispatch barriers, revision history, explicit approval and stale decision rejection.
- [x] Budget, quota, cancellation, retry, recovery, rollback and legacy migration exercises.
- [x] All ten acceptance scenarios, browser checks, both CLI fixture suites, regression tests and documentation.
- [ ] Real signed-in CLI smoke test with separate operator authorization.

**Release blockers** No critical or high-severity defect was identified in the offline review. Live compatibility remains a release validation gate.

**Known limits** Structural checks cannot establish that a proposed replacement satisfies the user's intent. Scrubbing cannot recognize every secret. Manual Git edits can invalidate a proposal. The budget cannot be extended in place. An interrupted planner may require a new authorized pass. The remaining lint diagnostics and TestClient warning predate this milestone.

**Unverified** Current subscription access, installed CLI response formats, real model compliance with the report and request contracts, and real quota reset timing. Restart fixtures exercise engine shutdown, interruption and database reopening. They do not reproduce power loss or all platform-specific orphan behavior.

**Optional follow-up** Add a keyboard and assistive technology audit and measure production latency only with explicit authorization.

### Minimal live smoke procedure, only after authorization

1. Start one local Studio process with the normal subscription-only preflight and both signed-in CLIs. Stop if credit protections or available capacity cannot be confirmed. Use a new disposable Git repository with one committed parser, one client that requires its existing return type and a small local regression test. Leave the project under development out of the exercise.
2. Use a read-only Antigravity explorer and a dependent Codex writer. Approve only the intended roles and a known local test. Ask for compatibility with existing clients. Check the explorer's validated handoff, writer source list, result, verification and original SHA.
3. In a separate run reverse the worker providers, if available. Use a goal to replace the return type while preserving every client unchanged. Ask the worker to report any genuine incompatibility using the supplied contract. If the planner resolves the conflict up front, record that live replanning remains untested. If a discovery pauses execution, authorize one read-only pass and check the proposal before approving any safe remaining work or cancelling. Inspect the checkpoint and leave the branch unmerged.
4. Do not deliberately exhaust quota. Verify a natural quota pause and explicit session resumption separately if one occurs.

## Final assessment

**V1 RELEASE CANDIDATE — Implementation and offline validation complete, with specific remaining validation identified.** Real-provider validation requires separate authorization.
