// Reports are evidence only. The server binds decisions to the displayed revision.
function observationFields(record, names) {
  return names.map(name => {
    const items = record[name] || [];
    return items.length ? `<b>${esc(human(name))}</b><ul>${items.map(x => "<li>"+esc(x)+"</li>").join("")}</ul>` : "";
  }).join("");
}

function taskKnowledge(step) {
  const h = step.handoff;
  const sources = (step.supplied || []).map(s => esc(s.step.split(":").pop()) + (s.truncated ? " (shortened)" : ""));
  return (sources.length ? `<small>Reports supplied · ${sources.join(", ")}</small>` : "") +
    (h ? `<details class="knowledge"><summary>Handoff · ${esc(h.validation)}${h.truncated ? " · shortened" : ""}</summary>
      <small>${esc(h.task)} · v${esc(h.revision)} · attempt ${esc(h.attempt)} · ${esc(h.provider)}</small>
      <p>${esc(h.summary || h.excerpt)}</p>
      ${observationFields(h, ["constraints","risks","relevant_files","decisions","findings","recommendations","open_questions"])}
      </details>` : "");
}

function assignment(t) {
  return `<div class="assignment">
    <b>${esc(t.task_id)} · ${esc(t.title)}</b><p>${esc(t.goal)}</p>
    <div>${esc(t.role)} · ${esc(t.provider)} / ${esc(t.model)} · ${esc([t.base_effort, ...t.escalate_to].join(" → "))}</div>
    <div>${esc(t.sandbox)}${t.reviewer ? " · independent reviewer" : ""}</div>
    <div>Depends on · ${esc(t.depends_on.join(", ") || "None")}</div>
    <div>Targets · ${esc(t.target_files.join(", ") || "Unspecified")}</div>
    <div>Host check · <b>${esc(t.verify_cmd || "None")}</b></div></div>`;
}

function discoveries(requests) {
  return requests.map(({task,request:r}) => `<div class="discovery">
    <b>${esc(task)} · ${esc(r.reason)}</b>
    <p>Affected · ${esc(r.affected_tasks.join(", "))} · Partial changes reported · ${r.partial_changes ? "Yes" : "No"}</p>
    ${observationFields(r,["evidence","work_completed","discovered_constraints","recommended_changes"])}</div>`).join("");
}

function comparison(p) {
  return `<p>${esc(p.summary)}</p>
    <b>✓ Preserved · ${esc(p.preserved.map(t => t.task_id + " " + t.title).join(", ") || "None")}</b>
    ${p.changes.map((c,i) => {
      const before = p.superseded.filter(t => c.replaces.includes(t.task_id));
      const fields = ["goal","depends_on","target_files","role","sandbox","provider","model","base_effort","escalate_to","verify_cmd"];
      const changed = fields.filter(k=>before.some(t=>JSON.stringify(t[k])!==JSON.stringify(p.tasks[i][k])));
      return `<div class="change"><b>${before.length ? "↻ Replace " + esc(c.replaces.join(", ")) + " with " : "+ Add "}${esc(c.task)}</b>
        · ${esc(c.reason)}
        ${changed.length ? "<div>Changed · " + esc(changed.map(human).join(", ")) + "</div>" : ""}
        <div class="compare"><div><small>Removed from v${esc(p.parent)}</small>${before.map(assignment).join("") || "None"}</div>
        <div><small>Proposed v${esc(p.version)}</small>${assignment(p.tasks[i])}</div></div></div>`;
    }).join("")}`;
}

function revisionPanel(run, data) {
  const {state:s, revisions:rows, status} = data;
  const proposal = status === "AWAITING_REPLAN_APPROVAL" ? rows.at(-1) : null;
  const generate = ["AWAITING_REPLAN","REPLAN_FAILED","REPLAN_REJECTED"].includes(status) && s.pass < s.limit;
  const panel = $("adaptive");
  panel.hidden = !rows.length;
  panel.innerHTML = `<div class="row"><b>Plan v${esc(s.active)}</b>
    <small>${s.limit-s.pass} of ${s.limit} planner passes left</small></div>
    ${s.requests.length ? `<p class="warn">${esc(human(status))} · ${status==="FAILED" ? "Execution stopped" : "Dispatch paused"}</p>
      <small>Completed · ${esc(run.steps.filter(t=>t.task_id!=="plan" && t.status==="SUCCEEDED").map(t=>t.task_id+" "+t.title).join(", ") || "None")}</small>
      ${discoveries(s.requests)}` : ""}
    ${generate ? `<p>${run.simulate ? "Simulated pass · no subscription use." : "Uses subscription capacity for a read-only planner pass."} Execution requires a separate approval.</p>
      <button class="sm primary" data-replan="generate">${status==="REPLAN_FAILED"?"Retry planning":"Generate revised plan"}</button>` : ""}
    ${s.requests.length && !generate && !proposal && ["REPLAN_LIMIT","REPLAN_REJECTED","REPLAN_FAILED","REPLAN_CHECKPOINT_FAILED"].includes(status)
      ? "<p>Inspect the checkpoint and history. Cancel to close this run and start a new plan.</p>" : ""}
    ${proposal ? `<h3>Compare revision ${esc(proposal.version)}</h3>${comparison(proposal.payload)}
      <p>Confirm the scope, role permissions and host checks above before continuing.</p>
      <div class="tools"><button class="sm ok" data-replan="approve">Approve revised plan</button>
      <button class="sm err" data-replan="reject">Reject and stay paused</button></div>` : ""}
    <details><summary>Revision history (${rows.length - (proposal ? 1 : 0)})</summary>
    ${rows.filter(r => r!==proposal).map(r => `<details><summary>v${esc(r.version)} · ${esc(r.decision || "Proposed")} · ${esc(new Date(r.created).toLocaleString())}</summary>
      <small>Planner · ${esc(r.payload.planner.model)} · ${esc(r.payload.planner.effort)} · ${esc(r.payload.snapshot?.checkpoint || r.payload.snapshot || "Dry run")}</small>
      ${r.decided ? "<small>Decision · "+esc(new Date(r.decided).toLocaleString())+"</small>" : ""}
      ${r.version===1 ? "<p>"+esc(r.payload.summary)+"</p>"+r.payload.tasks.map(assignment).join("") :
        discoveries(r.payload.requests)+comparison(r.payload)}</details>`).join("")}
      ${data.history.map(t=>`<small>v${esc(t.plan_version)} · ${esc(t.task_id)} · ${esc(human(t.status))} · ${esc(t.dispatch_count)} attempts
        · ${esc(t.model)} · ${esc(t.effort)}${t.usage.total_tokens ? " · "+esc(t.usage.total_tokens)+" tokens" : ""}
        ${t.wake_at && s.planner===t.id ? " · Check quota "+esc(new Date(t.wake_at).toLocaleString()) : ""}</small>`).join("")}
    </details>`;
  const buttons = panel.querySelectorAll("[data-replan]");
  for (const button of buttons) button.onclick = async () => {
    const action = button.dataset.replan;
    const commands = action==="approve" ? proposal.payload.tasks.map(t=>t.verify_cmd).filter(Boolean) : [];
    if (!run.simulate && commands.some(c=>!confirm("Allow " + c + " on this computer, including retries? This runs repository code outside the worker sandbox."))) return;
    buttons.forEach(b=>b.disabled=true);
    try {
      await api("/api/runs/"+encodeURIComponent(run.id)+"/adaptive", {method:"POST",
        body: JSON.stringify({action, version:proposal?.version || s.pass + 1,
          binding:proposal?.binding || data.authorization, approved_commands:commands})});
    } catch (e) {
      showError(e);
    } finally {
      if (state.activeRunId===run.id) await selectRun(run.id).catch(showError);
    }
  };
}

let adaptiveRequest = 0;
async function renderAdaptive(run) {
  const panel = $("adaptive");
  const number = ++adaptiveRequest;
  if (!run.adaptive?.active || run.status==="AWAITING_APPROVAL" || run.status==="PLANNING") {
    panel.snapshot = null;
    panel.hidden = true;
    panel.replaceChildren();
    return;
  }
  const signature = JSON.stringify([run.id,run.status,run.adaptive.active,run.adaptive.pass,run.revision_planner?.updated_at,
    run.steps.filter(t=>t.status==="REPLAN_REQUESTED").map(t=>t.id),
    run.steps.filter(t=>t.has_handoff || t.handoff).map(t=>t.id)]);
  if (panel.dataset.key===signature && panel.snapshot?.state && panel.childElementCount) {
    for (const step of run.steps) step.handoff ??= panel.records.get(step.id);
    return;
  }
  panel.snapshot = null;
  panel.hidden = true;
  panel.replaceChildren();
  try {
    const data = await api("/api/runs/"+encodeURIComponent(run.id)+"/adaptive");
    if (number!==adaptiveRequest || run!==state.activeRun) return;
    // A run can advance between the run fetch and this detail fetch, including on reconnect.
    if (run.status!==data.status) {
      await selectRun(run.id);
      return;
    }
    panel.dataset.key=signature;
    panel.records=new Map(data.handoffs.map(h=>[h.step,h]));
    run.steps = run.steps.map(step => ({...step, handoff: step.handoff ?? panel.records.get(step.id)}));
    panel.snapshot = data;
    revisionPanel(run,data);
    syncOffice();
    renderTasks(run,monitorSteps(run));
  } catch (e) {
    if (number!==adaptiveRequest) return;
    panel.hidden=false;
    panel.snapshot = {unavailable:true};
    syncOffice();
    panel.textContent="Could not load plan details. Reselect the run to retry. "+e.message;
  }
}
