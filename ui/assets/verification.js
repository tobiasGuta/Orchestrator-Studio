// Agent responses are untrusted. Keep HTML inert and never fetch embedded media.
const reportMarkdown = window.markdownit({ html: false });
reportMarkdown.validateLink = url => /^https?:\/\//i.test(url);
reportMarkdown.renderer.rules.image = (tokens, i) => reportMarkdown.utils.escapeHtml(tokens[i].content);
reportMarkdown.renderer.rules.link_open = (tokens, i, options, env, renderer) => {
  tokens[i].attrSet("rel", "noopener noreferrer");
  tokens[i].attrSet("target", "_blank");
  return renderer.renderToken(tokens, i, options);
};

function renderReport(text) {
  return '<div class="reportBody">' + reportMarkdown.render(text) + '</div>';
}

function reportStep(s) {
  const title = s.task_id + ": " + s.title;
  const details = [
    s.provider + " · " + s.model + " @ " + s.effort + " · " + s.status,
    "Agent execution " + human(s.execution_status) + " · Verification " + human(s.verification_status),
    s.checkpoint_sha && "Checkpoint " + s.checkpoint_sha,
    s.review_verdict && "Independent review " + human(s.review_verdict),
    s.blocker_kind && "Blocker · " + human(s.blocker_kind),
    s.resolved_findings?.length ? "Resolved findings · " + s.resolved_findings.join(", ") : "",
  ].filter(Boolean).join("\n");
  return { title, details, agent: s.output_text, log: s.verify_output };
}

let verificationReport = "";
function renderVerifyTab() {
  const run = state.activeRun;
  retainDetails("acceptance", run?.id, () => renderAcceptance(run));
  const steps = (run?.steps || []).map(reportStep);
  const text = steps.map(({title, details, agent, log}) => [
    "## " + title, details, agent && "Agent output\n\n" + agent,
    log && "Verification output\n\n" + log,
  ].filter(Boolean).join("\n\n")).join("\n\n---\n\n");
  const box = $("verificationOutput");
  const id = run?.id || "";
  if (box.dataset.owner === id && verificationReport === text) return;
  const top = box.dataset.owner === id ? box.scrollTop : 0;
  box.dataset.owner = id;
  verificationReport = text;
  $("verificationTools").hidden = !text;
  $("copyVerificationStatus").textContent = "";
  $("verificationFallback").hidden = true;
  $("verificationFallback").value = "";
  box.innerHTML = steps.map(({title, details, agent, log}) =>
    `<article><h3>${esc(title)}</h3><small>${esc(details)}</small>
      ${agent ? readableOutput(agent) : ""}
      ${log ? `<strong>Verification output</strong><pre>${esc(log)}</pre>` : ""}</article>`
  ).join("") || "No verification output yet.";
  box.scrollTop = top;
}

async function copyVerification() {
  const text = verificationReport;
  const runId = state.activeRunId;
  if (!text) return;
  const field = $("verificationFallback");
  const status = $("copyVerificationStatus");
  const current = () => state.activeRunId === runId && verificationReport === text;
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    if (!current()) return;
    field.value = text;
    field.hidden = false;
    field.select();
    status.textContent = "Full report selected. Press Ctrl+C or ⌘C to copy.";
    if (!document.execCommand?.("copy")) return;
  }
  if (!current()) return;
  field.hidden = true;
  field.value = "";
  status.textContent = "Full report copied.";
}
