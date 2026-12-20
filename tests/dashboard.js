// Exercise the real run monitor with synthetic snapshots supplied by pytest.
window.addEventListener("load", () => {
  function check(value, name) {
    if (!value) {
      document.body.dataset.failure = name;
      throw Error(name);
    }
  }
  const select = s => document.querySelector(s);
  const merge = () => select('[data-action="mergeRun"]');
  const review = () => select('[data-accept="reviews"]');
  const meta = () => $("activeRunMeta").innerText;
  function show(run) {
    state.activeRun = run;
    state.activeRunId = run.id;
    renderActiveRun();
  }
  select('[data-mode="' + mode + '"]').click();
  switchTab("verify");
  const markdown = [
    "## Readiness", "**Offline** with `code`", "- one\n- two", "|A|B|\n|---|---|\n|1|2|",
    "```text\n**literal**\n```", "<img src=x onerror=alert(1)>",
    "![remote](https://example.invalid/image) [bad](javascript:alert(1))",
  ].join("\n\n");
  const log = "## raw\n  **terminal** <tag>";
  const step = {...initial.steps[0], output_text:markdown, verify_output:log};
  show({...initial, steps:[step, {...step, output_text:"last response"}]});
  const box = $("verificationOutput");
  check(box.querySelector("h2")?.textContent === "Readiness" &&
    box.querySelector("strong")?.textContent === "Offline" && box.querySelector("li") &&
    box.querySelector("td") && box.querySelector("pre code").textContent.includes("**literal**"),
    "Markdown report");
  check(!box.querySelector("img,script,a") && box.querySelector("article > pre").textContent === log,
    "inert HTML and literal logs");
  check(box.scrollWidth <= box.clientWidth + 1, "report width");
  let copied;
  Object.defineProperty(navigator, "clipboard", {value:{writeText: value => { copied = value; }}});
  $("copyVerification").click();
  check(copied.includes(markdown) && copied.includes(log) && copied.includes("last response"), "copy all steps");
  navigator.clipboard.writeText = () => { throw Error("denied"); };
  document.execCommand = () => false;
  $("copyVerification").click();
  check(!$("verificationFallback").hidden && $("verificationFallback").value === copied, "copy fallback");
  show({...initial, steps:[]});
  check($("verificationTools").hidden && !$("verificationFallback").value, "clear previous output");
  show(initial);
  check(document.documentElement.dataset.scheme === mode, "scheme");
  check(review().disabled && !merge() && meta().includes("Further verification required"), "initial");
  select('[data-accept="evidence"]').click();
  const dialog = $("acceptDialog");
  check(dialog.open && dialog.scrollWidth <= dialog.clientWidth, "dialog width");
  dialog.close();
  show(pending);
  check(!review().disabled && !merge() && meta().includes("operator reported"), "pending");
  check(!select("#acceptance script") && $("acceptance").textContent.includes("<script>"), "escaping");
  show(accepted);
  check(merge() && meta().includes("Independent review accepted"), "accepted");
  show(corrected);
  check(!merge() && meta().includes("failed") && meta().includes("stale"), "corrected");
  check(document.querySelectorAll("#acceptance details[data-record]").length === 3 &&
    $("acceptance").innerText.includes("superseded"), "history");
  check(document.body.scrollWidth <= innerWidth, "page width");
  check(!select("#startCorrection"), "no correction without a remediable finding");
  show(rejected);
  check(!merge() && select("#startCorrection"), "correction available");
  state.missionLimit = 32000;
  select("#startCorrection").click();
  check(dialog.open && dialog.scrollWidth <= dialog.clientWidth, "correction dialog width");
  const form = $("acceptForm");
  check(form.innerText.includes(rejected.wip_commit_sha) &&
    form.innerText.includes("reviewed all prior concerns") && form.elements.approval.disabled &&
    !form.elements.confirm.checked, "live confirmation");
  let posted;
  startChecked = async (body, endpoint) => { posted = {body, endpoint}; };
  const objective = form.elements.objective;
  objective.value = "x".repeat(state.missionLimit + 1);
  objective.dispatchEvent(new Event("input"));
  check(!objective.checkValidity() && objective.value.length === state.missionLimit + 1, "oversized correction preserved");
  objective.value = "Resolve only the defect";
  objective.dispatchEvent(new Event("input"));
  form.elements.confirm.checked = true;
  form.requestSubmit();
  check(posted.endpoint === "/api/runs/parent/corrections" &&
    posted.body.checkpoint === rejected.wip_commit_sha && posted.body.confirm_live &&
    posted.body.objective === form.elements.objective.value, "bound correction request");
  dialog.close();
  check(document.body.scrollWidth <= innerWidth, "correction action width");
  document.body.dataset.checked = mode;
});
