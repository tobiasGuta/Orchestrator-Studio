// Dashboard bridge. The renderer loads on first use, always on Studio's one socket.
let officeView, reconnecting = false, disconnected = true, eventTimer, retryTimer;
const inOffice = () => !$("office").hidden;

function rememberView() {
  try {
    if (inOffice()) sessionStorage.setItem("studio.office.run", state.activeRunId || "");
    else sessionStorage.removeItem("studio.office.run");
  } catch { /* Session storage may be blocked. */ }
}

function officeError(error) {
  $("officeError").hidden = !error;
  $("officeError").textContent = error ? "Could not update Agent Office. " + error.message : "";
}

async function changeView(open) {
  $("office").hidden = !open;
  $("dashboard").hidden = open;
  $(open ? "officeTab" : "dashboardTab").setAttribute("aria-current", "page");
  $(open ? "dashboardTab" : "officeTab").removeAttribute("aria-current");
  rememberView();
  clearTimeout(eventTimer); eventTimer = null;
  if (!open) {
    officeView?.hide();
    return;
  }
  try {
    officeError(null);
    officeView = await import("/assets/office/office.js");
    if (inOffice()) {
      officeView.show();
      officeRuns();
      syncOffice();
    }
  } catch (error) { officeError(error); }
}

async function restoreView() {
  let prior;
  try { prior = sessionStorage.getItem("studio.office.run"); } catch { /* Use dashboard. */ }
  const id = prior ?? state.runs[0]?.id;
  if (id) {
    try { await selectRun(id); }
    catch (e) {
      if (e.status !== 404) throw e;
      removeHistory(id);
    }
  }
  if (prior != null) await changeView(true);
}

function officeRuns() {
  if (inOffice() && officeView) officeView.runs(state.runs, state.activeRun);
}

function syncOffice() {
  if (!inOffice() || !officeView) return;
  clearTimeout(eventTimer); eventTimer = null;
  rememberView();
  try {
    officeView.update(state.activeRun, state.events, reports, savedConfig, selectedProfile,
      $("adaptive").snapshot, disconnected || reconnecting);
  } catch (error) { officeError(error); }
}

function officeEvent(e) {
  if (!inOffice() || !officeView || !["step_update","item_event","verification_result","turn_completed"].includes(e.kind)) return;
  if (!eventTimer) eventTimer = setTimeout(() => { eventTimer = null; syncOffice(); }, 100);
}

// Compare run AND step timestamps. A step can progress without touching the runs row.
function olderSnapshot(incoming) {
  const known = state.activeRunId === incoming.id ? state.activeRun : state.runs.find(r => r.id === incoming.id);
  if (!known?.steps || !incoming.steps) return false;
  const latest = r => [r.updated_at, r.revision_planner?.updated_at, ...r.steps.map(s=>s.updated_at)]
    .filter(Boolean).sort().at(-1);
  return latest(incoming) < latest(known);
}

function studioOffline() {
  clearTimeout(retryTimer);
  disconnected = reconnecting = true;
  syncOffice();
}

async function studioHello() {
  disconnected = false;
  if (reconnecting) {
    const id = state.activeRunId;
    try {
      if (stream) {
        stream.more = true;
        stream.failed = false;
      }
      // Preserve the selected snapshot until the new run and its history arrive.
      const requests = [loadRuns(), refreshQuotas(false)];
      if (id) requests.push(selectRun(id).catch(e => {
        if (e.status !== 404) throw e;
        removeHistory(id);
      }));
      if (savedConfig) requests.push(api("/api/config").then(data => {
        if (data.revision !== configRevision) receiveRoleConfig(data);
      }));
      await Promise.all(requests);
      reconnecting = false;
      officeError(null);
    } catch (e) {
      officeError(e);
      if (!disconnected) retryTimer = setTimeout(studioHello, 5000);
    }
  }
  syncOffice();
}

function openMonitor(task) {
  changeView(false);
  if (!state.activeRun) return $("goalInput").focus();
  focusStep = task || null;
  renderActiveRun();
  const target = (task && $("dagGrid").querySelector(".selected")) || $("activeRunCard");
  target.tabIndex = -1;
  target.focus({preventScroll:true});
  target.scrollIntoView({block:"start"});
}

document.getElementById("officeTab").onclick = () => changeView(true);
document.getElementById("dashboardTab").onclick = () => changeView(false);
document.getElementById("officeMonitor").onclick = () => openMonitor();
document.getElementById("officeRun").onchange = async function () {
  officeError(null);
  const id = this.value;
  try { await selectRun(id); }
  catch (e) {
    if (e.status === 404) removeHistory(id);
    else officeError(e);
    officeRuns();
  }
};
