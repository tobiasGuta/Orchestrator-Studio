// Store only transient interaction state. Verdicts and merge eligibility come from the server.
function concise(text, limit = 88) {
  const line = (text || "").trim().split(/\r?\n/, 1)[0].replace(/^#+\s*/, "").replace(/\s+/g, " ");
  return line.length > limit ? line.slice(0, limit - 1).trimEnd() + "…" : line;
}

function runTitle(run) {
  return concise(run.display_name || run.title || run.goal) || run.id;
}

function renderHeading(run) {
  const box = $("activeRunTitle");
  if (box.dataset.owner !== run.id || !box.childElementCount) {
    box.dataset.owner = run.id;
    box.innerHTML = `<h3></h3><details><summary>Engineering goal <small></small>${icon("chevron-down")}</summary>
      <button class="sm" data-copy-text="goal">Copy goal</button><pre></pre></details>`;
  }
  box.querySelector("h3").textContent = runTitle(run);
  const preview = (run.goal || "").trim().split(/\r?\n/).filter(Boolean);
  box.querySelector("small").textContent = concise(preview[0]) === runTitle(run)
    ? concise(preview[1], 64) : concise(run.goal, 64);
  const pre = box.querySelector("pre");
  if (pre.textContent !== run.goal) pre.textContent = run.goal;
}

function mergeSummary(summary) {
  if (summary.merge_allowed)
    return '<div class="mergeSummary ok">Merge available for manual decision</div>';
  const [first, ...others] = summary.merge_blockers;
  return `<div class="mergeSummary"><strong>Merge blocked</strong> ${esc(first || "")}
    ${others.length ? "<ul>" + others.map(reason => "<li>" + esc(reason) + "</li>").join("") + "</ul>" : ""}
  </div>`;
}

function taskKind(step) {
  if (step.task_id === "plan") return "Planner";
  if (step.reviewer) return "Independent reviewer";
  return step.sandbox === "workspace-write" ? "Implementation" : "Read-only worker";
}

function responseData(step, run) {
  let stored;
  try { stored = JSON.parse(step.structured_json); } catch { /* Older or incomplete record. */ }
  const structured = stored?.structured;
  const raw = stored?.response || (structured && JSON.stringify(structured, null, 2)) ||
    step.structured_json || step.output_text || "";
  const text = step.output_text || raw || (step.task_id === "plan" ? run.plan_summary : "") || "";
  return {raw, text, structured};
}

function readableOutput(text) {
  if (!text) return "<small>No response recorded for this task.</small>";
  if (/^\s*[{[]/.test(text)) {
    try { return "<pre>" + esc(JSON.stringify(JSON.parse(text), null, 2)) + "</pre>"; }
    catch { return "<pre>" + esc(text) + "</pre>"; }
  }
  return renderReport(text);
}

function taskResult(step, run) {
  const {raw, text, structured} = responseData(step, run);
  const review = [
    step.review_verdict && "Verdict · " + human(step.review_verdict),
    step.blocker_kind && "Blocker · " + human(step.blocker_kind),
    step.resolved_findings?.length && "Resolved findings · " + step.resolved_findings.join(", "),
  ].filter(Boolean);
  const plan = step.task_id === "plan" && Array.isArray(structured?.tasks);
  const content = plan ? readableOutput(String(structured.summary || run.plan_summary || "")) +
    "<ol>" + structured.tasks.map(t => `<li>${esc(t?.id)} · ${esc(t?.title)} — ${esc(t?.role)}</li>`).join("") + "</ol>"
    : readableOutput(text);
  const copy = [...review, text, step.verify_output].filter(Boolean).join("\n\n");
  return {result: copy, raw, html: `<div class="taskActions">
    ${copy ? '<button class="sm" data-copy-text="result">Copy result</button>' : ""}
    ${raw ? '<button class="sm" data-copy-text="raw">Copy raw response</button>' : ""}</div>
    ${review.map(line => "<b>" + esc(line) + "</b><br>").join("")}
    ${step.reviewer && text ? "<h4>Findings</h4>" : ""}${content}
    ${step.verify_output ? "<h4>Verification output</h4><pre>" + esc(step.verify_output) + "</pre>" : ""}
    ${raw ? "<details><summary>Raw response</summary><pre>" + esc(raw) + "</pre></details>" : ""}
    ${structured && storedDiffers(raw, structured) ? "<details><summary>Structured response</summary><pre>" +
      esc(JSON.stringify(structured, null, 2)) + "</pre></details>" : ""}`};
}

function storedDiffers(raw, structured) {
  try { return JSON.stringify(JSON.parse(raw)) !== JSON.stringify(structured); }
  catch { return true; }
}

function taskCard(s) {
  const approval = s.status === "AWAITING_APPROVAL";
  const effort = state.approvalOverrides[s.task_id] || s.effort;
  const options = state.catalog[s.model] || [s.effort];
  const tokens = s.token_usage?.total_tokens;
  const result = s.output_text || s.structured_json || s.verify_output || s.review_verdict;
  return `<div class="row"><strong>${esc(s.task_id)} · ${esc(concise(s.title, 96))}</strong>
    <span class="pill ${statusPillClass(s.status)}">${esc(human(s.status))}</span></div>
    <b>${taskKind(s)}${taskKind(s) === (s.role_name || s.role) ? "" : " · " + esc(s.role_name || s.role)}</b>
    <div class="meta-line"><span class="pill">${logo(s.provider)} ${esc(roleProvider(s.provider))} · ${esc(s.model)}</span>
      ${approval ? `<select aria-label="Effort for ${esc(s.task_id)}" data-task="${esc(s.task_id)}">
      ${profileOptions(options.map(k => [k, "Effort · " + k]), effort)}</select>` : esc(s.effort)}
      · ${esc(s.sandbox)} · Attempt ${s.dispatch_count || s.attempt || (approval ? "pending" : "—")}</div>
    ${tokens != null ? `<small>${tokens.toLocaleString()} tokens · ${cacheRate(s)} cached</small>` : ""}
    <small>Execution ${esc(human(s.execution_status || s.status))}
      ${s.verify_cmd || s.verification_status && s.verification_status !== "NOT_CONFIGURED" ? " · " + resultLabel("Verification", s.verification_status) : ""}
      ${s.review_verdict ? " · " + resultLabel("Review", s.review_verdict) : ""}</small>
    ${s.pause_reason || s.status === "PAUSED_QUOTA" ? `<p class="warn">${esc(s.pause_reason || "Waiting for quota")} · ${esc(s.wake_at || "Manual resume")}</p>` : ""}
    <details class="instructions" ${approval ? "open" : ""}><summary>Task instructions ${icon("chevron-down")}</summary>
      <pre>${esc(s.title)}\n${esc(s.goal)}</pre>
      <div>Target files · ${esc(s.target_files?.join(", ") || "None specified")}</div>
      <div>Depends on · ${esc(s.depends_on?.join(", ") || "None")}</div>
      <div>Verification · ${esc(s.verify_cmd || "Not configured")}</div>
      ${approval && s.verify_cmd ? '<small class="warn">Runs repository code outside the worker sandbox, including retries.</small>' : ""}
    </details>
    ${taskKnowledge(s)}
    <details class="taskResults"><summary>Results ${result ? "" : "· No output yet"} ${icon("chevron-down")}</summary><div></div></details>`;
}

function populateResult(card) {
  const target = card.querySelector(".taskResults > div");
  if (target.childNodes.length) return;
  const data = taskResult(card.step, state.activeRun);
  target.innerHTML = data.html;
  if (data.result || data.raw)
    target.querySelector(".taskActions").insertAdjacentHTML("afterbegin",
      '<button class="sm" data-read-result aria-haspopup="dialog">Fullscreen</button>');
  card.copy = data;
}

function renderTasks(run, steps) {
  const grid = $("dagGrid");
  const reader = $("resultReader");
  if (reader.open && (grid.dataset.owner !== run.id ||
      !steps.some(step => step.task_id === reader.dataset.taskId))) reader.close();
  if (grid.dataset.owner !== run.id) {
    grid.replaceChildren();
    grid.dataset.owner = run.id;
  }
  $("taskTools").hidden = !steps.length;
  if (!steps.length) {
    grid.textContent = run.error || "Waiting for planner output…";
    return;
  }
  const previous = new Map([...grid.querySelectorAll(".step-card")].map(c => [c.dataset.taskId,c]));
  if (!previous.size) grid.replaceChildren();
  for (const [index, step] of steps.entries()) {
    const old = previous.get(step.task_id);
    previous.delete(step.task_id);
    const card = old || document.createElement("article");
    card.tabIndex = -1;
    card.dataset.taskId = step.task_id;
    card.className = "step-card " + step.status;
    card.classList.toggle("selected", focusStep === step.task_id);
    if (!old || JSON.stringify(card.step) !== JSON.stringify(step)) {
      const knowledgeOpen = card.querySelector(".knowledge")?.open;
      const keep = card.querySelector(".instructions")?.open;
      const instructionTop = card.querySelector(".instructions pre")?.scrollTop;
      const rawOpen = card.querySelector(".taskResults details")?.open;
      const focused = card.contains(document.activeElement) ? document.activeElement : null;
      const focusTarget = focused?.tagName === "SELECT" ? "select" : focused?.closest(".taskResults") ?
        ".taskResults summary" : ".instructions summary";
      const open = card.querySelector(".taskResults")?.open;
      const top = card.querySelector(".taskResults > div")?.scrollTop;
      const wasApproval = card.step?.status === "AWAITING_APPROVAL";
      card.step = step;
      card.innerHTML = taskCard(step);
      if (old && wasApproval === (step.status === "AWAITING_APPROVAL"))
        card.querySelector(".instructions").open = keep;
      if (knowledgeOpen && card.querySelector(".knowledge")) card.querySelector(".knowledge").open = true;
      if (keep) card.querySelector(".instructions pre").scrollTop = instructionTop;
      const results = card.querySelector(".taskResults");
      results.ontoggle = () => {
        if (results.open && card.isConnected && card.contains(results)) populateResult(card);
      };
      if (open) {
        results.open = true;
        populateResult(card);
        if (rawOpen && results.querySelector("details")) results.querySelector("details").open = true;
        card.querySelector(".taskResults > div").scrollTop = top;
      }
      if (focused) (card.querySelector(focusTarget) || card).focus({preventScroll:true});
    }
    if (grid.children[index] !== card) grid.insertBefore(card, grid.children[index] || null);
  }
  previous.forEach(c => c.remove());
}

function initMonitor() {
  const reader = $("resultReader");
  $("closeReader").onclick = () => reader.close();
  reader.onclose = () => {
    if (reader.open) return;
    $("readerBody").replaceChildren();
    reader.copy = null;
    delete reader.dataset.taskId;
  };
  $("dagGrid").addEventListener("click", event => {
    const trigger = event.target.closest("[data-read-result]");
    if (!trigger) return;
    const card = trigger.closest(".step-card");
    reader.dataset.taskId = card.step.task_id;
    $("readerTitle").textContent = card.step.task_id + " · " + card.step.title;
    // Keep a reading snapshot stable while the monitor receives new events.
    reader.copy = card.copy;
    $("readerBody").innerHTML = reader.copy.html;
    reader.showModal();
    $("readerBody").scrollTop = 0;
  });
  $("taskTools").onclick = event => {
    const toggle = event.target.closest("[data-expand]");
    if (!toggle) return;
    for (const d of $("dagGrid").querySelectorAll(".instructions, .taskResults")) {
      if (toggle.dataset.expand === "none" || d.classList.contains(toggle.dataset.expand))
        d.open = toggle.dataset.expand !== "none";
    }
  };
  $("activeRunCard").addEventListener("click", async event => {
    const button = event.target.closest("[data-copy-text]");
    if (!button) return;
    const key = button.dataset.copyText;
    const text = key === "goal" ? state.activeRun.goal : button.closest(".step-card, #resultReader").copy[key];
    const label = button.dataset.label ||= button.textContent;
    try {
      await navigator.clipboard.writeText(text);
      button.textContent = "Copied";
      setTimeout(() => button.textContent = label, 1600);
    } catch {
      const field = document.createElement("textarea");
      field.readOnly = true;
      field.value = text;
      field.setAttribute("aria-label", "Selected text · press Ctrl+C or ⌘C");
      button.after(field);
      field.focus();
      field.select();
      field.onblur = () => field.remove();
    }
  });
}

function retainDetails(id, runId, render) {
  const box = $(id);
  const expanded = new Set();
  const key = detail => detail.dataset.record || detail.querySelector("summary")?.textContent;
  if (box.dataset.owner === runId)
    box.querySelectorAll("details[open]").forEach(detail => expanded.add(key(detail)));
  render();
  box.dataset.owner = runId;
  box.querySelectorAll("details").forEach(detail => detail.open = expanded.has(key(detail)));
}
