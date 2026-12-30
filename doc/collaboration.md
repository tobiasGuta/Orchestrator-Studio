# Working together in Agent Office

Start Studio with `./run.sh`, open the address it prints and select a **dry run** with a saved team. Dry runs simulate replies. They exercise the workflow without sending a coding prompt. Studio can still check account quotas.

## Try a meeting

1. Open **Agent Office → Discuss**. Select two speakers in order. Check the displayed provider, model and effort for each one.
2. Ask “Which changes would you propose, and what could go wrong?” Choose **Two rounds · debate**. With two speakers, the preview should show four planned turns.
3. Choose a quota threshold and start the discussion. Read the transcript in **Handoffs**. Turn on **Replies** to show an excerpt for the selected character. This setting resets on a run change.
4. Use **Floors** to return to the original run. It shows active and recent runs with their project paths, roles, progress and reported tokens. **Servers** shows current shared subscription readings across projects.

Each speaker works read-only in a separate discussion run based on the project's current commit. They cannot see pending edits from the original worktree. Studio supplies the original project goal excerpt and task summaries, including recent check outcomes. Later speakers get bounded excerpts from earlier successful replies. Round two asks for challenges and the last speaker is asked to summarize disagreements and propose tests. A meeting has at most eight planned turns. A second round is a new task for each speaker, with context from the reports.

**Report in prompt** records what Studio put in the prompt. **Receipt returned** means the response included the matching per-turn code. Neither status proves comprehension or agreement. A missing receipt leaves the report unconfirmed. A receipt alone is insufficient for a successful answer.

## Coordinate an active task

- **Whiteboard → Message** adds a question or direction to queued work. During a successful turn it requests another turn in the same worker session before verification. A writer retains write access. Use **Second opinion** for a separate read-only assessment. A worker can suggest a question with a line beginning `[HELP] `. **Ask team** opens a draft for your review. The suggestion cannot launch a run.
- **Hold after turn** waits for the worker to finish. Studio checkpoints live work before waiting at the verification gate. **Release** continues. A hold can delay other tasks in the same run. Use **Hold** on queued work to keep it from starting.
- Drag an untouched task to a compatible role or use its menu. Review the model and effort. The worker must belong to the saved team and have matching sandbox permissions. Withdraw queued messages before moving the task. Existing command and checkpoint approvals still apply.
- **Handoffs** shows message states. Withdraw a message while it is queued. Once scheduled, it waits for quota and stays attached to its follow-up turn. An answer may arrive without a receipt. An interrupted dispatch can leave delivery unconfirmed. Studio does not automatically send that message again. There is one outstanding message at a time and a limit of three per task.

## Steer an active Codex worker

Before a live run, enable **Enable live Codex steering** on the dashboard. This opts the run into an experimental, local [Codex App Server](https://learn.chatgpt.com/docs/app-server) worker transport. The ordinary CLI path remains the default. The planner, Antigravity, discussions and simulations keep their existing transports.

On the whiteboard select **Steer now** while a Codex worker is running. Review the task and confirm. Studio sends one update bound to the active thread and turn. It cannot change the model, sandbox, approval policy or effort. A writer can still edit within its existing permissions. Steering may consume more of your subscription. The normal **Message** button still queues work at a turn boundary. Only one message can be outstanding on a task.

An expired update is rejected or left unconfirmed. Review the final reply under **Handoffs** before deciding whether to send another message. A returned receipt only confirms the worker echoed the code. Steering never approves commands, skips verification or authorizes a merge.

## Choose what to remember

**Memory** saves searchable text in the local Studio SQLite database. A project uses its repository path. A project role labels a note for a role in that project. All roles in this single-user interface share the operator's library view. **All projects** makes a personal note visible across projects on this server. The separate **Role notebook** uses browser storage by role ID.

Studio disables native Codex memory reading, generation and dedicated memory tools in its worker configuration. Same-task session history remains available on resume. Existing conversations, project instructions and provider-side records are separate from the Studio library. Antigravity has no equivalent native memory switch verified here.

Only the operator saves library entries. Use **Insert memory**, review the draft and check every recipient. Meeting participants can use either provider. Inserted text becomes part of the submitted prompt. A later meeting carries the original project goal and task summaries, without copying an earlier meeting's question or recovery instructions. Reports, task titles and session history can still reflect earlier context. Review sensitive data before sharing. The credential filter catches some common patterns and cannot guarantee redaction.

Deleting a note removes the library entry. It leaves previously submitted messages, history, provider records and backups intact. Deleting a run leaves saved memories available to future runs. These are plain-text records. Keep credentials out of both stores.

## Recover work

**New plan** asks the saved planner to investigate a blocker, break work into smaller tasks or request independent review first. These are planning instructions. Inspect the proposed tasks before approval. Check the original worktree separately for unmerged edits. The replacement run starts from the current committed project and requires approval.

At plan approval you can opt into a single replacement plan on verification retry exhaustion or a repeated failure. A setup error, denied action, quota pause, tamper guard or cancellation does not authorize automatic replanning. No meeting, question or replacement plan automatically merges code.

## Provider behavior and design references

- [Codex non-interactive mode](https://learn.chatgpt.com/docs/non-interactive-mode) supports resuming an explicit session. [Codex App Server](https://learn.chatgpt.com/docs/app-server) has its own steering protocol. Studio uses the existing CLI worker transport. [Antigravity headless mode](https://antigravity.google/docs/cli/headless/) documents a result per streamed input turn. Studio checks the session, permissions and quota at turn boundaries. Opt-in steering adds input during the current Codex worker turn.
- [Codex usage and pricing](https://learn.chatgpt.com/docs/pricing) and [Antigravity plans and credits](https://antigravity.google/docs/plans/) describe account-dependent limits and credits. The preview counts turns. A live meeting pauses when the relevant remaining quota is unknown or at or below the selected threshold. Resuming requires a fresh reading above it. Other clients, concurrent runs, retries and a single expensive turn can consume more than expected. The threshold is a preflight check, not a billing cap. Keep paid overage disabled and review account settings before live work.
- [OWASP on memory poisoning](https://genai.owasp.org/agentic-applications-2026/asi06-memory-context-poisoning/) and [inter-agent communication](https://genai.owasp.org/agentic-applications-2026/asi07-insecure-inter-agent-communication/) informed explicit insertion, source tracking, bounded reports and operator-controlled routing. Treat all agent text as untrusted. Receipts are bookkeeping, not authenticated attestations.
- Review the terms applicable to your account, including [OpenAI's terms](https://openai.com/policies/terms-of-use/) and [Antigravity's additional terms](https://antigravity.google/terms/). OpenAI's consumer terms include restrictions on automated extraction and bypassing limits. Google describes how interaction data is handled. CLI support for automation alone does not settle whether a particular workflow is permitted under a particular subscription.
