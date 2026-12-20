// Presentation only. The server decides applicability and merge eligibility.
function policyFields(p) {
  const modes = {none: "No mandatory method", studio: "Studio", external: "External",
    either: "Either Studio or external", both: "Both Studio and external"};
  return `<label class="field">Required verification
    <select name="verification_mode">${Object.entries(modes).map(([key, label]) =>
      `<option value="${key}" ${p.verification_mode === key ? "selected" : ""}>${label}</option>`).join("")}</select></label>
    <label class="field">External scopes · comma separated
      <input name="external_scopes" required maxlength="600" value="${esc((p.external_scopes || ["default"]).join(", "))}"></label>
    <label class="field">External assurance
      <select name="external_assurance"><option value="operator">Allow operator reports</option>
      <option value="authenticated" ${p.external_assurance === "authenticated" ? "selected" : ""}>Authenticated only · unavailable, blocks external passes</option></select></label>`;
}

function readPolicy(form) {
  const data = new FormData(form);
  return {verification_mode: data.get("verification_mode"),
    external_scopes: data.get("external_scopes").split(",").map(s => s.trim()),
    external_assurance: data.get("external_assurance")};
}

function describePolicy(p) {
  return `Verification ${p.verification_mode} · scopes ${p.external_scopes.join(", ")} · assurance ${p.external_assurance} · review ${p.require_review ? "required" : "optional"}`;
}

function runBinding(r) {
  return {checkpoint: r.wip_commit_sha, revision: r.revision};
}

function historyItem(item, history) {
  let title, body, reviews = "";
  if (item.kind === "evidence") {
    const replaced = history.find(i => i.supersedes === item.id);
    title = `${item.scope} · ${human(item.outcome)} · operator reported${replaced ? " · superseded" : ""}`;
    body = [`${item.procedure} · ${item.version} · ${item.environment}`, `Reported verifier · ${item.verifier}`,
      item.executed_at, item.summary, "Limitations · " + item.limitations, ...(item.references || []),
      item.sha256 && "SHA-256 · " + item.sha256,
      item.supersedes && `Supersedes ${item.supersedes} · ${item.reason}`,
      replaced && "Replaced by " + replaced.id];
  } else if (item.kind === "review") {
    title = "Follow-up review · " + human(item.status);
    body = [item.error, "Inputs · " + item.inputs.join(", ")];
    reviews = item.results.map(s => {
      const label = s.role + " · " + s.model + " / " + s.effort + " · " + human(s.review_verdict || s.status);
      return `<strong>${esc(label)}</strong>${renderReport(s.output_text || "")}
        ${s.resolved_findings?.length ? "<p>Resolved findings · " + esc(s.resolved_findings.join(", ")) + "</p>" : ""}`;
    }).join("");
  } else {
    title = "Requirements strengthened";
    body = [describePolicy(item.policy), item.reason];
  }
  return `<details data-record="${esc(item.id)}"><summary>${esc(title)} · ${esc(item.created_at.slice(0, 19))} UTC</summary>
    <p>${esc(body.filter(Boolean).join("\n"))}</p>${reviews}
    <small>Record ${esc(item.id)}<br>Checkpoint ${esc(item.identity.checkpoint)}<br>Tree ${esc(item.identity.tree)}</small>
    ${item.child ? `<button class="sm" data-run="${esc(item.child)}">Open review, usage and controls</button>` : ""}</details>`;
}

function renderAcceptance(run) {
  const box = $("acceptance");
  box.replaceChildren();
  if (!run || run.simulate) return;
  if (run.review_of) {
    box.innerHTML = `<button class="sm" data-run="${esc(run.review_of)}">View original implementation</button>`;
    return;
  }
  if (run.status !== "SUCCEEDED") return;
  const s = run.summary, history = run.acceptance_history || [];
  const noReviewer = !run.reviewers?.length;
  box.innerHTML = `<div class="row"><strong>Engineering acceptance · ${esc(human(s.acceptance))}</strong>
    <button class="sm" data-run="${esc(run.id)}">Recheck checkpoint</button></div>
    <small>${esc(describePolicy(s.policy))}</small>
    ${run.identity ? `<details><summary>Git identity</summary>
      <small>Baseline ${esc(run.identity.baseline)}<br>Checkpoint ${esc(run.identity.checkpoint)}<br>Tree ${esc(run.identity.tree)}</small></details>` : ""}
    ${run.identity_error ? `<p class="warn">${esc(run.identity_error)}. Evidence and decisions apply only to the recorded clean checkpoint.</p>` : ""}
    ${s.review_status === "STALE" && s.can_review ? '<p class="warn">The earlier decision no longer applies. Request a follow-up review for the current evidence.</p>' : ""}
    ${s.external_status === "INCOMPLETE" ? '<p class="warn">Correct the report with a reference or digest before merging.</p>' : ""}
    ${s.external_status === "INSUFFICIENT_ASSURANCE" ? '<p class="warn">This policy requires authenticated evidence. Studio cannot authenticate operator reports.</p>' : ""}
    ${["FAILED", "CANCELLED", "INCONCLUSIVE"].includes(s.external_status) ? '<p class="warn">Check the latest report in each scope. Record a new result with a reason after repeating verification.</p>' : ""}
    ${s.external_status === "MISSING_SCOPES" ? `<p class="warn">Missing scopes · ${esc(s.missing_scopes.join(", "))}</p>` : ""}
    ${s.can_record ? `<div class="acceptActions">
      <button class="sm" data-accept="evidence">Record external verification</button>
      <button class="sm" data-accept="requirements">Apply acceptance requirements</button>
      <button class="sm" data-accept="reviews" ${s.can_review && !noReviewer ? "" : "disabled"}>Request follow-up review</button></div>
      <small>${noReviewer ? "Enable an independent read-only reviewer in a saved profile." :
        s.active_review ? "Open the linked review below to resume or cancel it." :
        s.external_status === "MISSING" ? "Record external verification before requesting review." :
        s.can_review ? "A new review supersedes the current decision and uses subscription quota." : ""}</small>` : ""}
    ${history.length ? `<h3>Evidence and review history</h3><small>Original policy · ${esc(describePolicy(s.original_policy))}</small>
      ${history.slice().reverse().map(i => historyItem(i, history)).join("")}` : ""}`;
}

function evidenceFields(run) {
  const scope = run.summary.missing_scopes[0] || run.summary.policy.external_scopes[0];
  return `<small>Operator reported. Studio runs no commands and opens no references. Enter a reference or SHA-256 digest for a complete report. Neither authenticates the outcome. Never paste secrets.</small>
    <label class="field">Scope<input name="scope" required maxlength="48" pattern="[a-z][a-z0-9_\\-]*" value="${esc(scope)}"></label>
    <div id="correction"></div>
    <label class="field">Outcome<select name="outcome" required><option value="">Select outcome</option>
      <option>PASSED</option><option>FAILED</option><option>INCONCLUSIVE</option><option>CANCELLED</option></select></label>
    ${[["procedure","Procedure"],["version","Version"],["environment","Environment"],["verifier","Reported verifier"]].map(([key,label]) =>
      `<label class="field">${label}<input name="${key}" required maxlength="160"></label>`).join("")}
    <label class="field">Summary for review<textarea name="summary" required maxlength="1600"></textarea></label>
    <label class="field">Limitations and unresolved issues<textarea name="limitations" required maxlength="1600"></textarea></label>
    <label class="field">References · one per line, up to eight<textarea name="references" maxlength="1288"></textarea></label>
    <label class="field">SHA-256 digest<input name="sha256" pattern="[a-fA-F0-9]{64}"></label>
    <label class="field">Execution time · optional, include timezone<input name="executed_at" placeholder="2026-12-19T15:00:00Z"></label>
    <small>A new report invalidates prior approval, including any review in progress.</small>`;
}

function reviewFields(run) {
  const choices = run.reviewers.map(r => `<option>${esc(r)}</option>`).join("");
  return `${run.fixed_reviewers ? `<p>${run.reviewers.map(esc).join("<br>")}</p>` :
    `<label class="field">Independent reviewer<select name="reviewer">${choices}</select></label>`}
    <p>This starts a live read-only review using subscription quota. It sends the objective, plan summary, task goals, cumulative diff, restrictions, prior read-only outputs and findings, policy, and all reports’ scopes, outcomes, procedures, versions, times, limitations, correction reasons and summaries.</p>
    ${run.lineage ? "<p>This also shares the correction-only diff and earlier implementation goals, findings, task and report summaries and limitations.</p>" : ""}
    <p>References, digests, verifier names and environment fields stay local. Review the history first. A new round replaces the previous decision even if cancelled.</p>
    <label class="remember"><input type="checkbox" required name="share_summaries">I authorize sharing these inputs with the listed provider(s).</label>`;
}

document.getElementById("acceptance").onclick = ({target}) => {
  const action = target.dataset.accept;
  if (!action) return;
  const run = state.activeRun, form = $("acceptForm"), dialog = $("acceptDialog");
  const policy = run.summary.policy;
  const fields = action === "evidence" ? evidenceFields(run) : action === "reviews" ? reviewFields(run) :
    `<small>Only stronger requirements can be adopted. Prior decisions will need reassessment.</small>
    ${policyFields(policy)}
    <label class="remember"><input name="require_review" type="checkbox" ${policy.require_review ? "checked disabled" : ""}>Require independent acceptance</label>
    <label class="field">Reason<input required name="reason" maxlength="160"></label>`;
  form.innerHTML = `<h2>${esc(target.textContent)}</h2><small>Checkpoint ${esc(run.wip_commit_sha)}</small>
    ${fields}<small role="alert" id="acceptError" class="err"></small>
    <div class="row"><button type="button" id="acceptCancel">Cancel</button>
    <button class="primary" type="submit">${action === "reviews" ? "Start live review" : "Save record"}</button></div>`;
  countFields(form);
  $("acceptCancel").onclick = () => dialog.close();
  if (action === "evidence") {
    const scope = form.elements.scope;
    scope.oninput = () => {
      const prior = run.acceptance_history.findLast(i => i.kind === "evidence" && i.scope === scope.value.trim());
      $("correction").innerHTML = prior ? `<label class="field">Supersede ${esc(prior.id)} (${esc(prior.outcome)}) · reason
        <input type="hidden" name="supersedes" value="${esc(prior.id)}"><input required name="reason" maxlength="160"></label>` : "";
    };
    scope.oninput();
  }
  form.onsubmit = async e => {
    e.preventDefault();
    const data = Object.fromEntries(new FormData(form));
    if (action === "evidence") {
      data.references = data.references.split("\n").map(s => s.trim()).filter(Boolean);
      if (!data.sha256) delete data.sha256;
      if (!data.executed_at) delete data.executed_at;
    } else if (action === "reviews") {
      data.reviewers = run.fixed_reviewers ? run.reviewers : [data.reviewer];
      delete data.reviewer;
      data.share_summaries = form.elements.share_summaries.checked;
    } else {
      Object.assign(data, readPolicy(form), {require_review: form.elements.require_review.checked});
    }
    const button = form.querySelector('[type="submit"]');
    button.disabled = true;
    try {
      await api(`/api/runs/${run.id}/${action}`, {method:"POST", body:JSON.stringify({...runBinding(run), ...data})});
      dialog.close();
      if (state.activeRunId === run.id) await selectRun(run.id);
    } catch (error) {
      $("acceptError").textContent = error.message;
    } finally {
      button.disabled = false;
    }
  };
  dialog.showModal();
};
