// Membership is always derived from the editable config. Only Save writes to Studio.
function profileRoles(config, profileId) {
  const p = config.profiles[profileId];
  return [p.planner, ...p.workers].map((id, index) => ({
    id, role: config.roles[id],
    assignment: !index ? "Planner" : config.roles[id].reviewer ? "Independent reviewer" : "Worker",
  }));
}

function roleUses(config, id) {
  const uses = [];
  for (const [key, p] of Object.entries(config.profiles)) {
    if (p.planner === id || p.workers.includes(id)) {
      uses.push({ key, name: p.name, planner: p.planner === id });
    }
  }
  return uses;
}

function roleProvider(key) {
  return { openai: "OpenAI", antigravity: "Antigravity" }[key] || key;
}

function roleAccess(role) {
  return role.sandbox === "workspace-write" ? "Workspace write" : "Read-only";
}

function usageText(uses) {
  if (!uses.length) return "Unassigned";
  return uses.map(u => `${u.name} (${u.planner ? "planner" : "worker"})`).join(" · ");
}

function eligibleReviewer(role) {
  return role.enabled && role.reviewer && role.sandbox === "read-only";
}

function missingReviewers(config, id, proposed, profile) {
  return Object.entries(config.profiles)
    .filter(([key, p]) => (!profile || key === profile) && p.require_review &&
      (!id || p.workers.includes(id)) &&
      !p.workers.some(k => eligibleReviewer(k === id ? proposed : config.roles[k])))
    .map(([key, p]) => p.name + " (" + key + ")");
}

function roleIssue(config, id, role, replacingIn = null) {
  // A replacement must still satisfy its current slot, even before its new ID exists.
  const uses = roleUses(config, id).filter(u => !replacingIn || u.key === replacingIn);
  const planners = uses.filter(u => u.planner);
  const problems = [];
  if (planners.length && (!role.enabled || role.sandbox !== "read-only"))
    problems.push("Choose another enabled read-only planner first in " + planners.map(u => u.name).join(", ") + ".");
  if (!role.enabled) {
    const blocked = uses.filter(u => !config.profiles[u.key].workers.some(k => k !== id && config.roles[k].enabled));
    if (blocked.length) problems.push("Assign another enabled worker first in " + blocked.map(u => u.name).join(", ") + ".");
  }
  if (role.reviewer && role.sandbox !== "read-only") return "Independent reviewers must stay read-only.";
  const missing = missingReviewers(config, id, role, replacingIn);
  if (missing.length)
    problems.push("Assign another enabled read-only independent reviewer first in " + missing.join(", ") + ".");
  if (problems.length) return problems.join(" ");
  const levels = state.catalog[role.model] || [];
  if (!levels.includes(role.effort)) return "Choose a supported effort for this model.";
  const ladder = [role.effort, ...role.escalate_to];
  if (role.escalate_to.some((step, i) => levels.indexOf(step) <= levels.indexOf(ladder[i])))
    return "Escalation must increase from the base effort. Available levels are " + levels.join(", ") + ".";
  return "";
}

function assignCopy(profile, source, id) {
  if (profile.planner === source) profile.planner = id;
  else {
    const index = profile.workers.indexOf(source);
    if (index < 0) throw new Error("This assignment has changed. Reopen the role.");
    profile.workers[index] = id;
  }
}

function roleMatches(id, role, uses, filters) {
  const text = [id, role.name, role.provider, roleProvider(role.provider), role.model].join(" ").toLowerCase();
  return text.includes(filters.search) &&
    (!filters.provider || role.provider === filters.provider) &&
    (!filters.model || role.model === filters.model) &&
    (!filters.status || role.enabled === (filters.status === "enabled")) &&
    (!filters.assignment || (filters.assignment === "current"
      ? uses.some(u => u.key === selectedProfile)
      : Boolean(uses.length) === (filters.assignment === "assigned")));
}

let roleConflict = false, savingRoles = false, configRevision;
function compareSettings() {
  const lines = [];
  for (const section of ["roles", "profiles", "policy", "default_profile"]) {
    const draft = state.config[section], saved = savedConfig[section];
    const keys = typeof draft === "object" ? Object.keys({...saved, ...draft}) : [null];
    for (const key of keys) {
      const a = JSON.stringify(key ? draft[key] : draft, null, 2);
      const b = JSON.stringify(key ? saved[key] : saved, null, 2);
      if (a !== b) lines.push([section, key].filter(Boolean).join(".") +
        "\nDraft\n" + (a || "Removed") + "\nSaved\n" + (b || "Removed"));
    }
  }
  return lines.join("\n\n") || "File formatting changed. No differences in editable settings.";
}
const hasRoleDraft = () => JSON.stringify(state.config) !== JSON.stringify(savedConfig);

function markDraft() {
  const dirty = hasRoleDraft();
  renderTeam(dirty);
  const missing = missingReviewers(state.config);
  $("reviewerWarning").textContent = missing.length ?
    "Edit profile and assign an enabled read-only independent reviewer as a worker in " + missing.join(", ") : "";
  $("draftNote").hidden = !dirty && !roleConflict;
  $("discardRoles").hidden = roleConflict;
  $("configConflict").hidden = !roleConflict;
  $("configChanges").textContent = roleConflict ? compareSettings() : "";
  $("draftMessage").textContent = roleConflict
    ? "Settings changed elsewhere. Your draft is intact. Review changes in Role settings before reloading."
    : "Unsaved changes";
  $("libraryStatus").textContent = dirty ? $("draftMessage").textContent : "All changes saved";
  for (const btn of document.querySelectorAll('[data-action="saveRoleConfig"]'))
    btn.disabled = !dirty || savingRoles || roleConflict || missing.length > 0;
}

function receiveRoleConfig(data, submitted) {
  // WebSocket notifications can arrive before the PUT response or during another edit.
  const editorOpen = $("profileEditor").open || !$("libraryEditor").hidden;
  const pending = hasRoleDraft() || editorOpen;
  const changed = data.revision !== configRevision;
  if (submitted) {
    if (!editorOpen && JSON.stringify(state.config) === submitted) state.config = data.config;
    roleConflict = false;
  } else if (!pending) {
    state.config = data.config;
    roleConflict = false;
  } else if (changed && !savingRoles) {
    roleConflict = true;
  }
  if (!roleConflict) configRevision = data.revision;
  savedConfig = structuredClone(data.config);
  state.yaml = data.yaml;
  renderRoles();
  renderYaml();
  if ($("roleLibrary").open && !$("libraryBrowse").hidden) renderLibrary();
}

async function saveRoleConfig() {
  if (savingRoles || !hasRoleDraft()) return;
  if (roleConflict || missingReviewers(state.config).length) return;
  const body = JSON.stringify(state.config);
  savingRoles = true;
  markDraft();
  try {
    receiveRoleConfig(await api("/api/config", { method: "PUT", headers: {"Content-Type":"application/json", "If-Match":configRevision}, body }), body);
    $("roleStatus").textContent = hasRoleDraft() ? "Earlier changes saved. New edits remain." : "Roles and profiles saved";
  } catch (error) {
    if (error.status === 412) {
      roleConflict = true;
      try {
        receiveRoleConfig(await api("/api/config"));
      } catch (err) { showError(err); }
    } else alert("Unable to save settings. " + error.message);
  } finally {
    savingRoles = false;
    markDraft();
  }
}

function renderRoles() {
  if (!state.config) return;
  updateProfiles();
  $("roleStatus").textContent = "";
  const items = profileRoles(state.config, selectedProfile);
  $("assignedCount").textContent = items.length;
  $("assignedProfile").textContent = state.config.profiles[selectedProfile].name;
  $("rolesContainer").innerHTML = items.map(({id, role, assignment}) => {
    const uses = roleUses(state.config, id);
    return `<button type="button" class="assignedRole" data-name="${esc(id)}" aria-haspopup="dialog">
      ${logo(role.provider)}
      <span><strong>${esc(roleLabel(id, role))}</strong>
        <small>${assignment} · ${roleAccess(role)}${role.enabled ? "" : " · Disabled"}${uses.length > 1 ? " · Shared" : ""}</small>
        <small>${esc(roleProvider(role.provider))} · ${esc(role.model)} · ${esc(role.effort)}</small>
      </span>${icon("pencil")}</button>`;
  }).join("");
}

function renderLibrary() {
  const roles = Object.values(state.config.roles);
  for (const key of ["provider", "model"]) {
    const select = $(key === "provider" ? "filterProvider" : "filterModel");
    const values = [...new Set(roles.map(role => role[key]))].sort();
    const prior = select.value;
    select.innerHTML = profileOptions([["", key === "provider" ? "All providers" : "All models"],
      ...values.map(v => [v, key === "provider" ? roleProvider(v) : v])], "");
    if (values.includes(prior)) select.value = prior;
  }
  filterLibrary();
}

function filterLibrary() {
  const filters = {
    search: $("roleSearch").value.trim().toLowerCase(), provider: $("filterProvider").value,
    model: $("filterModel").value, assignment: $("filterAssignment").value, status: $("filterStatus").value,
  };
  const rows = [];
  const registry = Object.entries(state.config.roles);
  for (const [id, role] of registry) {
    const uses = roleUses(state.config, id);
    if (!roleMatches(id, role, uses, filters)) continue;
    const name = esc(roleLabel(id, role));
    rows.push(`<article class="libraryRole" data-id="${esc(id)}">
      ${logo(role.provider)}
      <div><strong>${name}</strong> <code>${esc(id)}</code>
        <small>${esc(roleProvider(role.provider))} · ${esc(role.model)} · ${esc(role.effort)} · ${roleAccess(role)}${role.reviewer ? " · Independent reviewer" : ""}</small>
        <small class="roleUsage">${esc(usageText(uses))}</small>
      </div>
      <span class="roleState ${role.enabled ? "" : "warn"}">${role.enabled ? "Enabled" : "Disabled"}</span>
      <div class="roleTools">
        <button class="sm" data-edit aria-label="Edit ${name}">Edit</button>
        <button class="sm" data-copy aria-label="Duplicate ${name}">Duplicate</button>
      </div>
    </article>`);
  }
  $("libraryCount").textContent = `${rows.length} of ${registry.length} roles`;
  $("libraryResults").innerHTML = rows.join("") || `<div class="empty">${icon("inbox")}
    <strong>No matching roles</strong><span>Change your search or clear filters to see all roles.</span></div>`;
}

let roleOrigin, editingRole = false;

function showRolePage(title, subtitle, content) {
  $("libraryTitle").textContent = title;
  $("librarySubtitle").textContent = subtitle;
  $("libraryBrowse").hidden = $("addRole").hidden = Boolean(content);
  $("libraryEditor").hidden = !content;
  $("libraryEditor").innerHTML = content || "";
  $("libraryEditor").scrollTop = 0;
  editingRole = false;
  if (!$("roleLibrary").open) $("roleLibrary").showModal();
  if (content) $("libraryTitle").focus();
}

function browseRoles(focusId) {
  showRolePage("Role library", "Shared across profiles · " + state.config.profiles[selectedProfile].name + " selected");
  renderLibrary();
  const target = focusId && $("libraryResults").querySelector(`[data-id="${CSS.escape(focusId)}"] [data-edit]`);
  (target || $("roleSearch")).focus();
}

function finishRole(id) {
  editingRole = false;
  if (!roleOrigin) return browseRoles(id);
  $("roleLibrary").close();
  const target = roleOrigin.matches("[data-member]") ? "data-member" : "data-name";
  (document.querySelector(`[${target}="${CSS.escape(id)}"]`) || $("manageRoles")).focus({preventScroll: true});
}

function openRole(id, origin = null) {
  roleOrigin = origin;
  const role = state.config.roles[id], uses = roleUses(state.config, id);
  if (uses.length < 2) return editRole(id);
  const current = uses.some(u => u.key === selectedProfile);
  showRolePage("Shared role", roleLabel(id, role) + " · " + id, `
    <div class="roleNotice"><strong>Changes affect ${uses.length} profiles</strong>
      <p>${esc(usageText(uses))}</p></div>
    <p>Edit the shared configuration for every assignment.${current ?
      ` To customize only <b>${esc(state.config.profiles[selectedProfile].name)}</b>, duplicate the role first.` :
      " Select an assigned profile to make a profile-specific copy."}</p>
    <div class="roleTools"><button id="cancelRole">Cancel</button>
      ${current ? '<button id="replaceRole">Duplicate for this profile</button>' : ""}
      <button class="primary" id="editShared">Edit shared role</button></div>`);
  $("cancelRole").onclick = () => finishRole(id);
  $("editShared").onclick = () => editRole(id);
  if (current) $("replaceRole").onclick = () => editRole(id, "replace");
}

function editRole(source, mode = "edit") {
  const { roles, profiles } = state.config;
  const profile = profiles[selectedProfile], original = roles[source];
  const create = mode === "create", replace = mode === "replace", copy = mode === "copy" || replace;
  const uses = source ? roleUses(state.config, source) : [];
  const here = uses.find(u => u.key === selectedProfile);
  const planner = replace ? here.planner : !copy && uses.some(u => u.planner);
  const base = create ? { ...roles[profile.planner], name: "", description: "", instructions: "",
    enabled: true, reviewer: false, sandbox: "read-only", escalate_to: [] } : original;
  const name = copy ? roleLabel(source, base).slice(0, 59) + " copy" : base.name;
  const title = create ? "New role" : copy ? "Duplicate role" : uses.length > 1 ? "Edit shared role" : "Edit role";
  const notice = replace
    ? `Replace only the ${planner ? "planner" : "worker"} assignment in ${esc(profile.name)}. The original stays unchanged.`
    : copy || create ? "New roles stay unassigned unless you add them to a profile."
    : `${uses.length ? "Used by " + uses.length + (uses.length === 1 ? " profile" : " profiles") + " · " : ""}${esc(usageText(uses))}`;
  const providers = [...new Set([...Object.keys(state.providerModels), base.provider])];
  showRolePage(title, copy ? "Copy of " + source : create ? "Role library" : source, `
    <form id="roleForm">
      <div class="roleNotice">${notice}
        ${copy ? "<p>Check instructions for references to role IDs. Copied text stays unchanged.</p>" : ""}
      </div>
      <label class="field">Role name<input name="name" maxlength="64" ${copy || create ? "required" : ""} value="${esc(name)}"></label>
      <small id="roleKey"></small>
      <div class="grid-2">
        <label class="field">Provider<select name="provider">${profileOptions(providers.map(p => [p, roleProvider(p)]), base.provider)}</select></label>
        <label class="field">Pinned model<select name="model" required></select></label>
        <label class="field">Base effort<select name="effort" required></select></label>
        <label class="field">Sandbox<select name="sandbox">${profileOptions([["read-only","Read-only"],["workspace-write","Workspace write"]], base.sandbox)}</select></label>
      </div>
      <div class="roleChecks">
        <label><input type="checkbox" name="enabled" ${base.enabled ? "checked" : ""}>Enabled</label>
        <label><input type="checkbox" name="reviewer" ${base.reviewer ? "checked" : ""}>Independent reviewer</label>
      </div>
      <small id="roleConstraint"></small>
      <label class="field">Responsibility shown to planner<textarea name="description" maxlength="500"></textarea></label>
      <label class="field">Agent instructions<textarea name="instructions" maxlength="8000" rows="4"></textarea></label>
      <details><summary>Advanced settings ${icon("chevron-down")}</summary>
        <label class="field">Escalation ladder · comma separated<input name="ladder" type="text" value="${esc(base.escalate_to.join(", "))}"></label>
      </details>
      ${!replace && (create || copy) ? `<label class="remember"><input type="checkbox" name="assign">Add as a worker in ${esc(profile.name)}</label>` : ""}
      <div id="roleIssue" class="err" role="alert"></div>
      <div class="roleTools">
        ${mode === "edit" && here ? '<button type="button" id="replaceRole">Duplicate for this profile</button>' : ""}
        ${mode === "edit" ? '<button type="button" class="err" id="deleteRole">Delete</button>' : ""}
        <button type="button" id="cancelRole">Cancel</button>
        <button class="primary">Apply changes</button>
      </div>
    </form>`);
  const form = $("roleForm"), f = form.elements;
  // Assign properties so HTML parsing cannot remove a leading newline.
  f.description.value = base.description;
  f.instructions.value = base.instructions;
  countFields(form);
  const initialText = {description: f.description.value, instructions: f.instructions.value};
  const readText = key => f[key].value === initialText[key] ? base[key] : f[key].value;
  const key = () => mode === "edit" ? source : keyFor(f.name.value.trim(), roles);
  const updateKey = () => $("roleKey").textContent = "Role ID · " + key();
  updateKey();
  f.name.oninput = updateKey;
  function updateEfforts(effort) {
    const options = state.catalog[f.model.value] || [];
    f.effort.innerHTML = profileOptions(options.map(e => [e, e]), effort);
    if (!options.includes(effort)) {
      f.effort.insertAdjacentHTML("afterbegin", '<option value="">Choose effort</option>');
      f.effort.value = "";
    }
    $("roleIssue").textContent = options.length ? "" : "No available model or effort. Recheck setup.";
  }
  function updateModels() {
    const models = [...(state.providerModels[f.provider.value] || [])];
    if (f.provider.value === base.provider && !models.includes(base.model)) models.unshift(base.model);
    const effort = f.effort.value || base.effort;
    f.model.innerHTML = profileOptions(models.map(m => [m, m]), base.model);
    updateEfforts(effort);
  }
  function access() {
    f.sandbox.disabled = planner || f.reviewer.checked;
    f.reviewer.disabled = f.sandbox.value !== "read-only";
    $("roleConstraint").textContent = planner ? "Planner assignments require enabled, read-only access." :
      f.reviewer.checked ? "Independent review requires read-only access." :
      f.reviewer.disabled ? "Choose read-only access to enable independent review." : "";
  }
  updateModels();
  access();
  f.provider.onchange = updateModels;
  f.model.onchange = () => updateEfforts(f.effort.value);
  f.sandbox.onchange = f.reviewer.onchange = access;
  form.oninput = () => {
    editingRole = true;
    $("roleIssue").textContent = "";
  };
  $("cancelRole").onclick = () => finishRole(source);
  if ($("replaceRole")) $("replaceRole").onclick = () => {
    if (!editingRole || confirm("Discard these unapplied fields and duplicate the original role?"))
      editRole(source, "replace");
  };
  if ($("deleteRole")) $("deleteRole").onclick = () => {
    if (uses.length) {
      $("roleIssue").textContent = "Reassign or remove this role first in " + usageText(uses) + ".";
      return;
    }
    if (!confirm("Delete the unassigned role " + source + " from this draft?")) return;
    delete roles[source];
    renderRoles();
    finishRole();
  };
  form.onsubmit = event => {
    event.preventDefault();
    const id = key();
    const role = { ...base, name: f.name.value.trim(), enabled: f.enabled.checked, reviewer: f.reviewer.checked,
      description: readText("description"),
      instructions: readText("instructions"),
      provider: f.provider.value,
      model: f.model.value, effort: f.effort.value, sandbox: f.sandbox.value,
      escalate_to: f.ladder.value.split(",").map(s => s.trim()).filter(Boolean) };
    const issue = replace
      ? roleIssue(state.config, source, role, selectedProfile)
      : roleIssue(state.config, id, role);
    if (issue || (mode !== "edit" && !role.name)) {
      $("roleIssue").textContent = issue || "Enter a role name.";
      if (issue.startsWith("Escalation")) form.querySelector("details").open = true;
      return;
    }
    if (replace) assignCopy(profile, source, id);
    if (f.assign?.checked) profile.workers.push(id);
    roles[id] = role;
    renderRoles();
    finishRole(id);
  };
  f.name.focus();
}

function initRoleLibrary() {
  $("rolesContainer").onclick = e => {
    const button = e.target.closest("[data-name]");
    if (button) openRole(button.dataset.name, button);
  };
  $("manageRoles").onclick = () => {
    if (!state.config) return;
    roleOrigin = null;
    $("roleFilters").reset();
    browseRoles();
  };
  $("libraryResults").onclick = e => {
    const button = e.target.closest("button");
    if (!button) return;
    const id = button.closest("[data-id]").dataset.id;
    if (button.hasAttribute("data-copy")) editRole(id, "copy");
    else openRole(id);
  };
  $("addRole").onclick = () => editRole(null, "create");
  $("roleFilters").onsubmit = e => e.preventDefault();
  $("roleFilters").oninput = filterLibrary;
  $("clearRoleFilters").onclick = () => {
    $("roleFilters").reset();
    filterLibrary();
    $("roleSearch").focus();
  };
  const dialog = $("roleLibrary");
  $("libraryDone").onclick = () => dialog.close();
  function closeLibrary() {
    if ($("libraryEditor").hidden) return dialog.close();
    if (editingRole && !confirm("Discard the changes in this role editor?")) return;
    $("cancelRole").click();
  }
  $("closeLibrary").onclick = closeLibrary;
  dialog.oncancel = event => {
    event.preventDefault();
    closeLibrary();
  };
  dialog.onclose = () => {
    if (dialog.open) return;
    $("libraryEditor").hidden = true;
    $("libraryEditor").replaceChildren();
    editingRole = false;
  };
  $("reloadSettings").onclick = async () => {
    if (!confirm("Discard your local draft and load the latest saved settings?")) return;
    try {
      const latest = await api("/api/config");
      state.config = latest.config;
      receiveRoleConfig(latest, true);
    } catch (err) { showError(err); }
  };
  $("discardRoles").onclick = () => {
    state.config = structuredClone(savedConfig);
    roleConflict = false;
    renderRoles();
  };
  window.addEventListener("beforeunload", e => {
    if (editingRole || hasRoleDraft()) {
      e.preventDefault();
      e.returnValue = true;
    }
  });
}

