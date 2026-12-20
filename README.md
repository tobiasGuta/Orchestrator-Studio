# Orchestrator Studio

Run Google Antigravity CLI (`agy`) and OpenAI Codex CLI (`codex`) from one local dashboard. Give Studio a Git repository and a goal. A read-only planner breaks the work into tasks, and you review the plan before workers start. Each live run gets a separate branch and Git worktree. You decide what to merge.

Studio uses the CLIs signed in to your consumer subscriptions. Each role keeps its provider, model and reasoning settings. If quota runs out, Studio checkpoints the work and waits for confirmed capacity. It can continue independent tasks on the other provider.

## Try a dry run

Use Python 3.11 or newer and Git. From the repository root on macOS or Linux, run

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8765 --no-proxy-headers
```

1. Open [Studio](http://127.0.0.1:8765). Leave **Dry run** and **Require approval** checked.
2. Choose **Coding** and enter a goal such as “Add a regression test for empty input, fix the parser, then review the diff.”
3. Select **Launch run**. Inspect the graph and choose **Approve & Execute Plan**.
4. Open **Run monitor** and check **Timeline**, **Verification** and **Diff**. The run should reach `SUCCEEDED`.

Dry runs store history and simulate agent work, usage and changes. They don't start coding turns, run host tests or modify the target repository. Studio can still check installed CLIs and refresh quota information.

## Watch a run in Agent Office

Open **Agent Office** beside **Dashboard** to follow a live or dry run on the original AgentHQ pixel-art floor. Pick a character or use the team buttons to inspect assignments, shared quota and received reports. **Run monitor** returns to the selected run for approvals, recovery and Git decisions. Opening the office never starts a worker.

See the [Agent Office guide](doc/agent-office.md) for a dry-run walkthrough and the [V1.1 acceptance report](doc/V1.1-ACCEPTANCE-REPORT.md) for browser and performance results.

[![Agent Office showing two source reports delivered to a writer](doc/agent-office/handoffs.png)](doc/agent-office.md)

## Pass findings between tasks and revise a plan

Choose **Two explorers → writer** in **Dry-run scenario** to see how a writer receives reports from both direct dependencies. Open **Handoff** on a completed task to inspect its findings, constraints and decisions.

Try **Architecture discovery** to see Studio pause before a blocked task starts. **Generate revised plan** authorizes one read-only planner pass. Check the comparison and choose **Approve revised plan** or **Reject and stay paused**. Live planning consumes subscription capacity. Revised work always needs explicit approval, even when initial approval was disabled.

See the [workflow, limits and recovery guide](doc/adaptive.md) and [V1 acceptance report](doc/V1-ACCEPTANCE-REPORT.md).

## Before a live run

Follow the [setup and subscription checks](doc/setup.md) first. Default profiles vary by installation. Check **Team overview** for the actual permissions in your saved profiles. Use an absolute path to a trusted Git checkout with at least one commit. Live planning uses quota before you approve the plan.

**Keep Studio on `127.0.0.1`.** Approved verification commands run repository code on your machine, outside the agent sandbox. Check the command output, reviewer findings and actual Git diff before merging. Studio checks the original branch before merging. Choose **Merge Branch** to retain checkpoints or **Squash Merge** to make one local commit. See [file warnings and merge checks](doc/runs.md#decide-whether-to-merge).

## Documentation

| I want to… | Read |
| --- | --- |
| Install Studio, sign in and check readiness | [Setup](doc/setup.md) |
| Plan work, approve commands, review results and merge | [Running a project](doc/runs.md) |
| Use a project virtual environment or a different test tool | [Trusted project runners](doc/configuration.md#trusted-project-runners) |
| Choose models, build a team or tune retry limits | [Configuration reference](doc/configuration.md) |
| Diagnose pauses, recover work or clean up disk space | [Operations and troubleshooting](doc/operations.md) |
| Automate runs and follow events | [HTTP and WebSocket API](doc/api.md) |
| Understand scheduling, CLI transports, storage and tests | [Architecture and development](doc/architecture.md) |
| Use a build with structured review, external verification and corrective runs | [Preview features](doc/preview.md) |

The [documentation index](doc/README.md) explains version differences. In Studio, open **Guide** for example goals and role instructions. Contributors should read [AGENTS.md](AGENTS.md) and run `pytest -q` in the virtual environment.
