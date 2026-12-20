// Runs inside Chrome on a disposable Studio instance.
(async () => {
  const assert = (ok, what) => { if (!ok) throw Error(what); };
  const find = selector => document.querySelector(selector);
  const count = selector => document.querySelectorAll(selector).length;
  const click = selector => find(selector).click();
  const input = (el, value) => {
    if (typeof value === "boolean") el.checked = value;
    else el.value = value;
    for (const name of ["input", "change"]) el.dispatchEvent(new Event(name, {bubbles:true}));
  };
  const submit = () => $("roleForm").requestSubmit();
  const fields = () => $("roleForm").elements;
  const change = (key, value) => input(fields()[key], value);
  const switchTo = key => input($("profileSelect"), key);
  const edit = id => click(`[data-id="${id}"] [data-edit]`);
  const assigned = id => click(`[data-name="${id}"]`);
  const checkWidth = () => {
    for (const el of [document.body, $("roleLibrary"), $("libraryEditor"), $("libraryResults")])
      assert(el.scrollWidth <= el.clientWidth + 1, "Overflow in " + el.id);
  };
  const order = ids => {
    const names = [...document.querySelectorAll(".assignedRole")].map(el=>el.dataset.name);
    const team = [...document.querySelectorAll(".teamMember")].map(el=>el.dataset.member);
    assert(names.join() === ids && team.join() === ids && +$("assignedCount").textContent === names.length, "Order: " + names);
  };
  const original = structuredClone(state.config);
  const candidate = structuredClone(original);
  candidate.profiles.build.workers = ["core_logic", "security_review"];
  candidate.profiles.inspect.require_review = true;
  candidate.profiles.inspect.workers.push("core_logic");
  const demoted = {...candidate.roles.security_review, reviewer:false};
  const denied = roleIssue(candidate, "security_review", demoted);
  assert(denied.includes("Build") && denied.includes("Inspection"), "Shared review coverage");
  candidate.profiles.build.workers.push("audit");
  assert(!roleIssue(candidate, "security_review", demoted, "build"), "Atomic replacement");
  assert(roleIssue(candidate, "security_review", demoted, "inspect"), "Private copy still needs a reviewer");
  order("planner,core_logic,security_review,audit,reserve");
  assert($("rolesContainer").innerText.includes("Disabled"), "Disabled worker");
  assert($("rolesContainer").innerText.match(/Independent reviewer/g).length === 2, "Two reviewers");
  assert($("libraryEditor").innerText.includes("Inspection") && $("libraryEditor").innerText.includes("Build"),"Affected profiles");
  checkWidth();
  click("#replaceRole");
  assert(fields().instructions.value === original.roles.security_review.instructions, "Verbatim instructions");
  checkWidth();
  click("#cancelRole");
  assert(!hasRoleDraft() && count(".libraryRole") === 8, "Cancel copy");
  edit("security_review");
  click("#editShared");
  change("enabled",false);
  submit();
  assert($("roleIssue").innerText.includes("Inspection"), "Sole enabled worker");
  change("enabled",true);
  change("name","Shared review");
  submit();
  assert(!find("#libraryStatus").hidden && hasRoleDraft(), "Shared draft");
  for (const [id,value,n] of [
    ["roleSearch","CORE_LOGIC",1],["roleSearch","shared review",1],
    ["roleSearch","openai",3],["roleSearch",original.roles.core_logic.model,3],
    ["filterProvider","antigravity",5],["filterModel",original.roles.planner.model,2],
    ["filterAssignment","assigned",7],["filterAssignment","current",5],
    ["filterStatus","enabled",7],["filterStatus","disabled",1],["filterAssignment","unassigned",1],
    ["roleSearch","zzz-nomatch",0]]) {
    input($(id),value);
    assert(count(".libraryRole") === n,"Filter " + id + "=" + value + " actual=" + count(".libraryRole"));
    if (!n) assert($("libraryResults").innerText.includes("No matching"),"Empty state");
    click("#clearRoleFilters");
  }
  input($("filterProvider"), "openai");
  input($("filterAssignment"), "current");
  click("[data-id=audit] [data-copy]");
  assert(fields().reviewer.checked && fields().sandbox.disabled, "Copy keeps reviewer restrictions");
  change("name", "Second opinion");
  submit();
  assert(!roleUses(state.config,"second_opinion").length && count(".libraryRole") === 3, "Copy stays unassigned");
  click("#clearRoleFilters");
  assert(count(".libraryRole") === 9, "Clear filters after rerender");
  edit("second_opinion");
  const previousConfirm = window.confirm;
  window.confirm = () => true;
  click("#deleteRole");
  window.confirm = previousConfirm;
  click("#addRole");
  change("name","New unassigned role");
  change("provider",original.roles.core_logic.provider);
  assert(fields().model.value === original.roles.core_logic.model, "Provider models");
  change("ladder", fields().effort.value);
  submit();
  assert($("roleIssue").textContent.includes("increase"), "Invalid escalation blocked");
  change("ladder", "");
  submit();
  assert(count(".libraryRole")===9 && !roleUses(state.config,"new_unassigned_role").length,"Create unassigned");
  edit("new_unassigned_role");
  const oldConfirm = window.confirm;
  window.confirm = () => true;
  click("#deleteRole");
  window.confirm = oldConfirm;
  assert(count(".libraryRole")===8,"Delete unused");
  edit("reserve");
  click("#deleteRole");
  assert($("roleIssue").innerText.includes("Build"),"Assigned deletion");
  change("enabled",true);
  submit();
  assert(state.config.roles.reserve.enabled, "Enable worker");
  edit("reserve");
  change("enabled",false);
  submit();
  assert(!state.config.roles.reserve.enabled, "Disable worker");
  click("#libraryDone");
  const requests = performance.getEntriesByType("resource").filter(r=>r.name.includes("/api/")).length;
  switchTo("inspect");
  order("lead,security_review");
  assert($("rolesContainer").innerText.includes("Shared review"),"Shared edit persists across profiles");
  assigned("security_review");
  click("#replaceRole");
  change("enabled",false);
  submit();
  assert($("roleIssue").innerText.includes("Inspection") && !state.config.roles.shared_review_copy,
    "Disabled copy cannot replace the last worker");
  click("#cancelRole");
  switchTo("daily");
  assert(performance.getEntriesByType("resource").filter(r=>r.name.includes("/api/")).length === requests,
    "Switching uses the local configuration");
  order("planner,boilerplate,core_logic");
  assigned("planner");
  click("#editShared");
  change("enabled",false);
  submit();
  assert($("roleIssue").innerText.includes("Build") && $("roleIssue").innerText.includes("Daily"), "Planner guard");
  click("#cancelRole");
  assigned("planner");
  click("#replaceRole");
  submit();
  assert(state.config.profiles.daily.planner === "planner_copy" && state.config.profiles.build.planner === "planner", "Planner copy");
  assert(JSON.stringify(state.config.profiles.daily.workers) === JSON.stringify(original.profiles.daily.workers),"Worker order preserved");
  click("#discardRoles");
  assert(JSON.stringify(state.config) === JSON.stringify(original), "Discard restores all");
  click("#addProfile");
  input($("profileName"), "New project");
  input($("profilePlanner"), "lead");
  $("profileForm").requestSubmit();
  order("lead,boilerplate,core_logic");
  assert($("assignmentNote").hidden === false && $("rememberProfile").disabled, "Reassignment and unsaved profile");
  click("#discardRoles");
  switchTo("build");
  assigned("security_review");
  click("#replaceRole");
  submit();
  assert(state.config.roles.security_review_copy.reviewer &&
    state.config.roles.security_review_copy.instructions === original.roles.security_review.instructions &&
    state.config.profiles.inspect.workers[0] === "security_review", "Private reviewer copy");
  click("#discardRoles");
  assigned("core_logic");
  click("#replaceRole");
  submit();
  order("planner,implementation_copy_2,security_review,audit,reserve");
  const copy = state.config.roles.implementation_copy_2;
  assert(JSON.stringify({...copy,name:original.roles.core_logic.name}) === JSON.stringify(original.roles.core_logic),"Exact worker copy");
  assert(state.config.profiles.daily.workers[1]==="core_logic" && roleUses(state.config,"core_logic").length===1,"Other profile unchanged");
  assigned("security_review");
  click("#editShared");
  change("name","Shared review");
  submit();
  click("#editProfile");
  assert(count("#profileWorkers input")===8 && find("#profileWorkers input[value=lead]"),"All profile candidates");
  $("profileForm").requestSubmit();
  assert(state.config.profiles.build.require_review && state.config.profiles.build.verification_mode==="external","Acceptance preserved");
  switchTo("daily");
  click("#rememberProfile");
  click('.roles [data-action=saveRoleConfig]');
  while(savingRoles) await new Promise(resolve=>setTimeout(resolve,20));
  assert(!hasRoleDraft() && $("draftNote").hidden,"Save");
  checkWidth();
  return true;
})()

