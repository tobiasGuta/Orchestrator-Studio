# Setup and subscription checks

[Handbook](README.md) · [Next → Running a project](runs.md)

Studio is a single-user application. Run one server process under the same OS account that owns your Git checkout and CLI logins. The examples use Bash, Python 3.11+ with `venv`, Git with worktree support and a modern browser. The dashboard assets ship in the repository. There is no frontend build step.

## Install and launch

From the Studio checkout, create an environment once and install the Python dependencies.

```bash
python3 --version
git --version
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8765 --no-proxy-headers
```

Open [http://127.0.0.1:8765](http://127.0.0.1:8765). Stop the server with Ctrl+C when runs are idle. Reactivate the environment in each new shell. The bundled [run.sh](../run.sh) automates environment creation, package installation, preflight and startup. It continues after a preflight warning so you can simulate runs. The baseline launcher fixes the address at `127.0.0.1:8765`. For a checkout with a configurable launcher, check [the binding instructions](preview.md#startup-and-upgrades) first.

Keep the listener local. Studio can list directories, read run data, launch processes and merge Git changes. Host and Origin validation filters browser requests. Other local programs can still call the API. Avoid public port forwarding, shared hosts, automatic reload and multiple Uvicorn workers.

## Prepare live providers

Install the unmodified local CLIs for your selected planner and workers. The repository's configured minimums are `agy` 1.5.28 and `codex` 0.177.4. Check that the server shell finds the intended installations. The two baseline profiles use both providers.

```bash
command -v agy
command -v codex
agy --version
codex --version
agy login
codex login
agy login --status
codex login status
```

Use subscription sign-in. Keep keys and tokens out of the project, YAML and goals. Studio invokes the CLIs directly and strips the four [key and authentication overrides](architecture.md#process-boundaries) from subprocess environments.

For Antigravity, merge these top-level entries into the existing JSON files under your home directory. Preserve unrelated settings. Create a missing file with the indicated object.

| File | Required JSON |
| --- | --- |
| `~/.gemini/config/config.json` | `{"useAiCredits": false}` |
| `~/.gemini/antigravity-cli/settings.json` | `{"useG1Credits": false}` |

Use the JSON boolean `false`. A missing key, a quoted string, invalid JSON or `"modelProvider": "gemini"` in the CLI settings fails the credit guard. Remove the API-key mode override for subscription login. The adapter repeats these checks before sending a turn.

## Check readiness

In the activated environment, run

```bash
python verify_env.py
python verify_env.py --probe-quota
```

Add `--json` for machine-readable results. The verifier reports Git, CLI versions, login status, the names of any stripped environment variables and credit settings. Exit code 0 means the combined readiness checks passed. Exit code 1 means at least one failed. The combined check includes **both** providers even for a custom profile using only one.

Inspect the quota section separately. A successful readiness check does not guarantee available quota. Check both the five-hour and weekly windows for the roles you selected. A missing model or unreadable quota can still block a turn. In the dashboard, **Refresh quotas** requests fresh reports. See [quota pauses](operations.md#quota-pauses).

## Prepare the target project

Use a trusted checkout. In its root, run

```bash
git rev-parse --show-toplevel
git rev-parse --verify HEAD
git status --short --branch
git worktree list
```

Copy the absolute path from the first command. The server needs permission to create a branch and a sibling `.orch-worktrees/` directory. A live run starts from committed `HEAD`. Commit any inputs that the agents need before launching. Local edits, ignored files and installed project dependencies in the original checkout are generally absent from the peer worktree.

Check that the Studio process can find the test tools for the target project. A test runs with the server's environment and the peer worktree as its working directory. Studio does not automatically install project dependencies or activate the target project's virtual environment. To select an installed toolchain, configure a [trusted project runner](configuration.md#trusted-project-runners). If the environment is unsuitable, ask for `verify_cmd: null` and perform the check separately before deciding whether to merge.
