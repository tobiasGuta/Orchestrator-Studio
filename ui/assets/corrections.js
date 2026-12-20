// Historical links are distinct from the task dependency graph.
function findingList(items) {
  return items.map(i => `<p><b>${esc(human(i.review_verdict))}${i.blocker_kind ? " · " + esc(human(i.blocker_kind)) : ""}</b>
    <br>${esc(i.id)}<br>${esc(i.output_text)}</p>`).join("");
}

function renderLineage(run) {
  const edge = run.lineage, offer = run.correction_offer;
  const link = (id, label) => `<button class="sm" data-run="${esc(id)}">${esc(label)}</button>`;
  const children = (run.corrections || []).map(c =>
    link(c.child, `Correction ${c.generation} · attempt ${c.attempt} · ${human(c.status)}`));
  const related = [];
  if (run.review_of) related.push(link(run.review_of, "Reviewed implementation"));
  if (edge) {
    related.push(link(edge.root, "Original implementation"));
    if (edge.parent !== edge.root) related.push(link(edge.parent, "Parent implementation"));
  }
  for (const item of run.acceptance_history || []) {
    if (item.child) {
      const verdict = item.results.map(r => human(r.review_verdict || r.status)).join(", ");
      related.push(link(item.child, "Review · " + (verdict || human(item.status))));
    }
  }
  related.push(...children);
  $("lineage").innerHTML = `${edge ? `<strong>Corrective implementation ${edge.generation}</strong>
      <small>Parent checkpoint ${esc(edge.start_sha.slice(0, 12))} · Evidence and acceptance apply to this generation only</small>
      <details><summary>Checkpoint lineage and inherited findings</summary>
        <p>Destination ${esc(edge.destination.branch)}<br>Original baseline ${esc(run.base_sha)}
        <br>Starting checkpoint ${esc(edge.start_sha)}<br>Current checkpoint ${esc(run.wip_commit_sha)}</p>
        ${edge.context.map(h => `<b>${esc(h.run)} · ${esc(h.checkpoint.slice(0,12))}</b>${findingList(h.findings)}`).join("")}
        <small>Prior reports are historical. See Verification for current evidence and review decisions.</small>
      </details>` : ""}
    ${related.length ? `<div class="acceptActions"><small>Related runs</small>${related.join("")}</div>` : ""}
    ${run.correction_error ? `<p class="warn">${esc(run.correction_error)}</p>` : ""}
    ${offer ? `<div class="acceptActions"><button class="sm" id="startCorrection">Start corrective run</button>
      <small>Continue from ${esc(run.wip_commit_sha.slice(0,12))} in a new worktree. Retry starts from the repository HEAD.</small></div>` : ""}`;
  if (offer) $("startCorrection").onclick = () => correctionDialog(run);
}

function correctionDialog(run) {
  const { options, findings, destination } = run.correction_offer;
  const dialog = $("acceptDialog"), form = $("acceptForm");
  form.innerHTML = `<h2>Start corrective run</h2>
    <small>Parent ${esc(run.id)}<br>Original repository ${esc(run.repo_path)}
      <br>Destination ${esc(destination.branch)}<br>Original baseline ${esc(run.base_sha)}
      <br>Starting checkpoint ${esc(run.wip_commit_sha)}</small>
    <div class="priorIssues"><strong>Outstanding findings</strong>${findingList(findings)}</div>
    <label class="field">Corrective objective
      <textarea name="objective" required rows="7">Address the outstanding implementation findings while preserving the original scope and acceptance criteria.</textarea></label>
    <label class="field">Orchestration profile<select name="profile">
      ${options.map(o => `<option value="${esc(o.profile)}" ${o.profile === run.profile ? "selected" : ""}>${esc(o.name)}</option>`).join("")}
    </select></label>
    <small id="correctPolicy"></small>
    <label class="remember"><input type="checkbox" name="approval" checked>Require plan approval</label>
    <small>Live execution uses subscription quota. Studio creates a separate worktree and leaves the parent unchanged.
      The selected providers receive the original and corrective goals, task and implementation summaries, prior findings,
      requirements, verification summaries and limitations. Check for sensitive text first.</small>
    <label class="remember"><input type="checkbox" required name="confirm">I authorize this live run and sharing these inputs.</label>
    <small role="alert" id="acceptError" class="err"></small>
    <div class="row"><button type="button" id="cancelCorrection">Cancel</button>
      <button class="primary" type="submit">Start corrective run</button></div>`;
  const fields = form.elements;
  countCharacters(fields.objective, state.missionLimit);
  const chosen = () => options.find(o => o.profile === fields.profile.value);
  fields.profile.onchange = () => {
    const option = chosen();
    $("correctPolicy").textContent = option.providers.join(", ") + " · " + describePolicy(option.policy);
    fields.approval.disabled = option.approval_required;
    if (option.approval_required) fields.approval.checked = true;
    fields.confirm.checked = false;
  };
  fields.profile.onchange();
  $("cancelCorrection").onclick = () => dialog.close();
  form.onsubmit = async event => {
    event.preventDefault();
    const submit = form.querySelector('[type="submit"]');
    submit.disabled = true;
    try {
      const result = await startChecked({...runBinding(run), profile: fields.profile.value,
        option: chosen().option, objective: fields.objective.value,
        require_approval: fields.approval.checked, confirm_live: fields.confirm.checked},
        "/api/runs/" + run.id + "/corrections");
      if (!result) return;
      dialog.close();
      upsertRunSummary(result.run);
      await selectRun(result.run.id);
    } catch (err) {
      $("acceptError").textContent = err.message;
    } finally {
      submit.disabled = false;
    }
  };
  dialog.showModal();
}

function diffControls(run, scope) {
  if (!run?.lineage) return "";
  return `<div class="acceptActions">
    <button class="sm" data-diff="cumulative" ${scope === "cumulative" ? "disabled" : ""}>Cumulative · from ${esc(run.base_sha.slice(0,10))}</button>
    <button class="sm" data-diff="correction" ${scope === "correction" ? "disabled" : ""}>Correction only · from ${esc(run.lineage.start_sha.slice(0,10))}</button>
  </div>`;
}

document.getElementById("tab-diff").addEventListener("click", ({target}) => {
  if (target.dataset.diff) loadDiff(state.activeRunId, target.dataset.diff).catch(showError);
});
