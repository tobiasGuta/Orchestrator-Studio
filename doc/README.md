# Orchestrator Studio handbook

Start with [setup](setup.md), then [run a project](runs.md). To practice quota recovery without sending a coding prompt, try the [standard dry runs](runs.md#practice-without-a-live-worker). For an unattended client, start with the [dry-run API example](api.md#exercise-the-api).

## Agent Office

- [Agent Office guide](agent-office.md) covers viewing runs, inspecting characters, understanding transfers, appearance settings and troubleshooting.
- [V1.1 acceptance report](V1.1-ACCEPTANCE-REPORT.md) records the integrated browser scenarios, screenshots, measurements and release assessment.

## Adaptive execution

- [Handoffs and controlled replanning](adaptive.md) covers the five simulations, two operator decisions, revision history and recovery.
- [V1 acceptance report](V1-ACCEPTANCE-REPORT.md) records offline validation, measured prompt sizes and the remaining live checks.

## Which guide applies?

The main guides describe the code shipped alongside this handbook. Some builds have additional controls. Check the running server's [OpenAPI schema](http://127.0.0.1:8765/openapi.json) or **Role settings** before relying on them.

| If you see… | Follow |
| --- | --- |
| **Dry-run scenario** or **Revision history** | [Adaptive execution](adaptive.md) and [revision API](api.md#plan-revisions) |
| **Default** and **Coding**, with ordinary read-only review | [Run workflow](runs.md) and [configuration](configuration.md) |
| **Manage roles**, an **Independent reviewer** option or a `revision` in `GET /api/config` | [Preview role and configuration changes](preview.md#roles-and-configuration) |
| Run details with `summary.merge_blockers` and an `/evidence` endpoint | [Preview acceptance workflow](preview.md#decide-what-to-do-after-a-run) |

Preview features require their corresponding implementation. Adding fields to an older YAML file cannot enable enforcement. Check the actual profile and permissions shown in **Team overview** even if the profile name looks familiar.

## Reference by task

- **Operators** can [check quota and resume](operations.md#quota-pauses), [investigate a failure](operations.md#diagnosis) or [back up and retire runs](operations.md#backups-and-cleanup).
- **Team designers** can [adapt a profile](configuration.md#build-a-profile), [set retry budgets](configuration.md#policy) and inspect the [four-role example](../examples/hybrid.yaml).
- **Integrators** can look up [routes](api.md#routes), [approval payloads](api.md#approve-a-plan) and [stream messages](api.md#websocket).
- **Contributors** can trace [one run through the backend](architecture.md), compare the [plan schema](../plan.schema.json) with the [example plan](runs.md#read-the-plan) and [run the tests](architecture.md#verification).

[Back to the project](../README.md)
