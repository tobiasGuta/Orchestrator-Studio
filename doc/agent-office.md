# Agent Office

[Handbook](README.md) · [Run monitor](runs.md) · [Adaptive execution](adaptive.md) · [V1.1 acceptance report](V1.1-ACCEPTANCE-REPORT.md)

**Agent Office** shows the selected Studio run on a pixel-art floor. Each character represents a role in that run's saved team. Select a person on the canvas or use the **Team** buttons with Tab and Enter. The inspector shows their assignment, permissions, evidence and provider capacity. Pick **View in run monitor** to find their task. Use the top **Run monitor** button for decisions affecting the whole run.

![Studio with the Agent Office tab open during a Coding dry run](agent-office/running.png)

## Try it locally

Start [Studio on loopback](setup.md). These exercises use **Dry run** on **Dashboard**. Studio can still refresh its usual provider checks. The dry-run engine skips coding turns, host commands and edits to the target project.

1. Pick a saved team, enter a short goal and leave **Require approval** on. Select **Launch run**, then **Agent Office**. The run selector follows your dashboard selection. Check the **Dry run** label. A live run is marked **Live** and can use subscription capacity.
2. Open **Run monitor** and inspect the plan. Choose **Approve & Execute Plan** if appropriate. Return to **Agent Office** to watch the assignments change. The dashboard and monitor work independently of whether you visit the office.
3. For a handoff, launch **Two explorers → writer** with a writer and an ordinary read-only worker. Open the writer and expand the two entries under **Received handoffs**. The same explorer may execute both source tasks.
4. For a plan change, launch **Architecture discovery**. Inspect the affected tasks, preserved work and remaining passes. In **Run monitor**, choose **Generate revised plan**. Return to the office to see the pending proposal. Compare it in the monitor before choosing **Approve revised plan** or **Reject and stay paused**. A live planner pass spends capacity. Authorizing it leaves execution subject to a separate decision.
5. For a worker pause, choose the standard scenario, clear **Require approval** and enable **Simulate quota pause**. In the office, select the paused role. Open **Run monitor** and use **Verify Quota & Resume**. A live worker resumes only when the backend confirms headroom. To see a paused revision planner, try **Planner quota pause** instead.

The simulated planner and some scenarios can finish in less time than it takes to switch tabs. Inspect the final assignment, handoffs and revision history after the run. For a continuous view during decisions, keep Agent Office open in a second local browser tab with the same run selected.

## Read the floor

| Studio signal | What appears |
| --- | --- |
| No selected run | Enabled roles from the saved dashboard profile appear idle. No process or CLI session is implied. |
| No task for a configured role | Idle pose, usually in the Break Room. A finished task instead keeps its last recorded outcome. |
| Planning or a running revision planner | Work at the War Room whiteboard. Planner preflight, delay and quota states take precedence over work. |
| Initial approval | Approval alert on pending assignments. |
| Queued, dependency pending, preflight | Queued, Waiting on tasks, or Preflight. A paused provider can hold another queued role. |
| Running worker | A workstation and a general Running label. An active read, file-change or tool event can narrow this to Reading, Editing or Using a tool. A write-capable sandbox alone says nothing about files changed. |
| Independent reviewer | Reviewing in QA. An ordinary read-only role uses a research station. |
| Verification gate | Gate status at QA. Verifying requires a running check. Dry checks can be skipped. See the inspector for the recorded outcome. |
| Handoff supplied | A folder travels to the destination role. The source stays free to do other work. |
| Discovery and dispatch barrier | The requesting role shows Discovery and heads to the War Room. Pending work shows Dispatch paused. An already-running reader can finish. |
| Pending revision, rejection or planning failure | Revised approval alert, rejection or failure notice. The old revision remains active until the backend activates a replacement. |
| Quota, overload, crash recovery or recovered run | Quota pause in the Break Room, Provider delay, Recovery or a run-level recovery notice. The assignment stays visible. |
| Success, failure, operator cancellation | A brief celebration for a newly observed success, a failure warning or Cancelled. Studio stores cancellation as a failed run with an operator cancellation record. |
| Lost connection or unknown state | A stale-data warning freezes the floor during reconnection. Unsupported step states use Unknown. |

### Evidence and revisions

![Two delivered reports in the implementation role's inspector](agent-office/handoffs.png)

Select a source role to see its stored reports. On a destination, the arrow connects **source task → destination task**. Expand the entry for the report's version, validation, provider, findings, constraints, files, decisions, risks and other available fields. Fallback text and withheld or invalid content retain the server's labels. If Studio shortened a report for delivery, the inspector identifies that fact and shows the stored source. A legacy receipt without a stored source may only identify the source step.

The effect uses the persisted list of reports supplied for a dispatch. A dependency edge by itself produces no transfer. The same rule applies to all read/write combinations and provider pairs. Preserved tasks keep their original revision and report. The run's **plan** number comes from adaptive execution, separate from the acceptance ledger.

![A pending replacement plan with a discovery and preserved work](agent-office/proposal.png)

The office summarizes the request and proposal. The existing comparison, command confirmations, revision binding and activation checks remain in **Run monitor**. Rejecting a proposal leaves dispatch paused. The [replanning guide](adaptive.md) covers limits and recovery.

### Quota and recent activity

The inspector shows shared capacity for the role's provider and model pool, including enabled windows, reported remaining percentages, successful sample time and known resets. Missing readings are unavailable. Provider readings can differ from a simulated pause. A reset time is informational. Only the scheduler can release a pause. Expand **Git & run details** for the run branch, worktree and available checkpoint. Dry-run paths describe simulations.

Recent activity lists up to five event labels from the newest 128 selected-run events. Times are UTC. It omits provider text, arguments, private reasoning and authentication data. The monitor retains the full Studio investigation tools. Treat all worker reports as untrusted evidence. Keep credentials out of input, code and tool output because filtering can only recognize some patterns.

## Appearance, motion and controls

- Open the palette button in the inspector. Set a display name, Ada, Devon or Quinn preset, hair, clothing, glasses, headphones and preferred workstation. **Save** stores cosmetic choices in this browser's local storage by role ID. **Reset** clears them. Profiles using the same role share its appearance. Role settings, permissions, assignment and quota remain unchanged.
- Desktop and phone layouts use the same 384 × 240 artwork. The bitmap labels use a short Latin tag. The team buttons and inspector retain the full name. Station preferences yield to required rooms and occupied seats. Larger rosters use floors of ten. Assigned roles are shown first on large teams.
- **Day**, **Rain**, **Night**, **CRT** and **Labels** affect the room. **Sound** is off initially and turns off on leaving the office. Select the cat for a small reaction. **Motion** stops animation without pausing work. Reduced-motion preferences start the room still.
- The office suspends drawing when the browser hides the tab. Returning rebuilds the display from Studio. Historical effects are suppressed on entry, reload and reconnect. A short animation can be interrupted by a new assignment.

[Phone view during a simulated quota pause](agent-office/quota-mobile.png) · [Night lighting](agent-office/night.png)

## How it works

The local [navigation bridge](../ui/assets/office/navigation.js) uses the dashboard's API client, selected-run mechanism and single WebSocket. It loads the other modules on first use. The [presentation adapter](../ui/assets/office/adapter.js) combines the saved run team, active steps, current revision planner, bounded event metadata and shared adaptive details. The inspector reads Studio's existing quota reports. See the [API contract](api.md) and [architecture notes](architecture.md).

The renderer reuses the supplied AgentHQ matrices, furniture atlas, tile map, A* walking, pixel lettering, directional shadows, palette shading, emissive lighting, weather, cat and synthesized sounds. It caches the room and static lighting, compiles the visible character atlas on appearance changes and targets 20 animation frames per second. It uses integer scaling where space permits and pixelated fitting on narrow screens. Room timers advance movement and decoration only. The prototype scheduler, fake logs, quota controls, mission form, external sprite loader and simulated approvals are absent. Studio serves the assets and its existing Inter font locally.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| Wrong team | Check the run ID and profile. Historical runs use their launch team. If the original profile is missing, only known assignments may be available. |
| A character shows Running | The provider may have no current tool metadata. Check **Run monitor** for recorded activity and the Git diff. |
| No folder or celebration | Check **Motion**, the connection and the destination receipts. Old deliveries are inspectable without replay. |
| Missing quota | Check **Dashboard → Refresh quotas** and provider readiness. A dry run does not create a subscription balance. |
| Stale information | Check the local Studio process. The dashboard reconnects automatically. Reload if necessary, then verify the run ID and revision before deciding. |
| Appearance lost | Use the same browser, host, port and role ID. Private windows and blocked browser storage can prevent persistence. |
