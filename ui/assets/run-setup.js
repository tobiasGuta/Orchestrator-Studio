// The saved registry can change after launch, and CLI profiles may never have
// been in it. Project display fields only. Never turn a snapshot into a launch.
function recordedSetup(run, config) {
  const roles = Object.create(null);
  for (const member of run.team || []) {
    roles[member.role] = { ...member, name: member.role_name, enabled: true, tasks: [] };
  }
  for (const step of run.steps || []) {
    const { role, role_name, task_id, model, provider, effort, sandbox } = step;
    const member = roles[role] ??= {
      name: role_name, planner: task_id === "plan", enabled: true, tasks: [],
    };
    member.tasks.push({ task_id, model, provider, effort, sandbox });
  }
  const ids = Object.keys(roles);
  const planner = ids.find(id => roles[id].planner);
  const workers = ids.filter(id => id !== planner);
  const profile = { name: run.profile_name || run.profile || "Legacy run", planner, workers };
  const saved = run.profile && Object.hasOwn(config.profiles, run.profile) && config.profiles[run.profile];
  const matching = !!saved && saved.name === profile.name && saved.planner === planner &&
    saved.workers.filter(id => config.roles[id]?.enabled).length === workers.length &&
    ids.every(id => {
      const original = config.roles[id];
      return original?.enabled && (id === planner || saved.workers.includes(id)) &&
        ["provider", "model", "effort", "sandbox"].every(key => original[key] === roles[id][key]);
    });

  for (const member of Object.values(roles)) {
    // Approval overrides and escalation can give one role several assignments.
    // Keep the individual pins in the details instead of counting tasks as agents.
    const tasks = member.tasks;
    if (!tasks.length) continue;
    for (const field of ["model", "effort"]) {
      member[field] = [...new Set(tasks.map(task => task[field]))].join(" / ");
    }
    member.provider = tasks[0].provider;
    member.sandbox = tasks[0].sandbox;
  }
  return { profile, roles, matching };
}

// Keep the editable form and its safety defaults separate from the monitor.
let setupDraft = null, setupKey = "", draftTouched = false;

// Only the initial dashboard follows newly created runs. Never move an
// operator off an explicit selection, a pending decision, or an edited form.
function shouldFollowRun(latest) {
  if (!latest || latest.id === state.activeRunId || inOffice() || launching || document.querySelector("dialog[open]"))
    return false;
  const current = state.activeRun;
  if (!current) return !draftTouched && !state.activeRunId;
  return setupDraft && latest.created_at > current.created_at &&
    ["SUCCEEDED", "BLOCKED", "FAILED"].includes(current.status);
}
for (const panel of document.querySelectorAll(".composer, .roles")) {
  panel.addEventListener("input", () => {
    if (!setupDraft) draftTouched = true;
  });
}

function setSetupMode(recorded) {
  $("setupHeading").textContent = recorded ? "Run setup" : "New run";
  $("switchSetup").hidden = !state.activeRun;
  $("switchSetup").textContent = recorded ? "New run" : "View run setup";
  $("repoPath").readOnly = recorded;
  $("chkSimulate").disabled = $("profileSelect").disabled = recorded;
  for (const id of ["launchFields", "browseRepo", "editTeam", "registryTools"])
    $(id).hidden = recorded;
  document.querySelector('[data-action="saveRoleConfig"]').hidden = recorded;
  $("setupInfo").hidden = $("recordedRoleNote").hidden = !recorded;
}

function showRunSetup() {
  const run = state.activeRun;
  if (!run) return;
  const setup = recordedSetup(run, savedConfig);
  const preference = remembered(run.repo_path);
  const preferredName = preference && savedConfig.profiles[preference]?.name;
  const key = JSON.stringify([run.id, run.repo_path, run.profile, run.simulate, run.require_approval,
    run.reserve_pct, run.steering, setup, preference, preferredName]);
  if (key === setupKey) return;
  setupKey = key;
  setupDraft ??= { path: $("repoPath").value, simulate: $("chkSimulate").checked };
  setSetupMode(true);
  $("repoPath").value = run.repo_path;
  $("repoPath").title = run.repo_path;
  $("chkSimulate").checked = run.simulate;
  $("profileSelect").replaceChildren(new Option(setup.profile.name, run.profile || ""));
  $("rememberProfile").checked = setup.matching && preference === run.profile;
  $("rememberProfile").disabled = !setup.matching;
  $("setupInfo").textContent = [
    run.id, run.simulate ? "Dry run" : "Live", run.require_approval ? "Approval required" : "No plan approval",
    ...(run.reserve_pct ? [run.reserve_pct + "% quota reserve"] : []),
    ...(run.steering ? ["Steering enabled"] : []),
    ...(setup.matching ? [] : ["Run-specific profile"]),
    ...(preferredName && !$("rememberProfile").checked ? ["Remembered for new runs · " + preferredName] : []),
  ].join(" · ");
  $("recordedRoleNote").textContent = "Recorded for " + run.id + " · Edit roles under New run";
  renderTeam(false, setup);

  const open = new Set([...$("rolesContainer").querySelectorAll("details[open]")].map(el => el.dataset.name));
  $("rolesContainer").innerHTML = Object.entries(setup.roles).map(([id, role]) => {
    const assignment = role.planner ? "Planner" : "Worker";
    const policy = role.sandbox === "workspace-write" ? "Workspace write" : "Read-only";
    const tasks = role.tasks.map(task =>
      `<small>${esc(task.task_id)} · ${esc(task.model)} · ${esc(task.effort)}</small>`).join("");
    return `<details data-name="${esc(id)}" ${open.has(id) ? "open" : ""}>
      <summary>${logo(role.provider)}<span><strong>${esc(roleLabel(id, role))}</strong>
      <small>${assignment} · ${esc(role.model)}</small></span><em>${esc(role.effort)}</em>
      <svg class="ico" aria-hidden="true"><use href="/assets/icons.svg#chevron-down"/></svg></summary>
      <div class="recordedTasks">${role.provider === "openai" ? "Codex" : "Antigravity"} · ${policy}
      ${tasks || "<small>No task recorded</small>"}</div></details>`;
  }).join("") || "<small>No team recorded for this run.</small>";
}

function showNewRun() {
  const draft = setupDraft;
  setupDraft = null;
  setupKey = "";
  setSetupMode(false);
  if (!draft) return;
  $("repoPath").removeAttribute("title");
  $("chkSimulate").checked = draft.simulate;
  $("repoPath").value = draft.path;
  const run = state.activeRun;
  if (!draftTouched && run && JSON.stringify(state.config) === JSON.stringify(savedConfig)) {
    $("repoPath").value = run.repo_path;
    selectedProfile = recordedSetup(run, savedConfig).matching ? run.profile : savedConfig.default_profile;
    // A remembered local preference takes precedence only for the new draft.
    const key = remembered();
    if (key && Object.hasOwn(savedConfig.profiles, key)) selectedProfile = key;
  }
  renderRoles();
}

document.getElementById("switchSetup").onclick = () => {
  state.followLatest = false;
  if (setupDraft) showNewRun();
  else showRunSetup();
};
