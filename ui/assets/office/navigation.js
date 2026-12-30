// Reuse the dashboard's authenticated socket, run selection and quota reports.
// The room and sprite atlases are only loaded when someone opens the office.
let officeView, officeTimer, officePreview = false, officeDisconnected = true;
let officeNeedsRefresh = false;
const inOffice = () => !document.getElementById("office").hidden;

function officeError(error) {
  $("officeError").hidden = !error;
  $("officeError").textContent = error ? "Could not update Agent Office. " + error.message : "";
}

async function changeView(open) {
  if (open === inOffice()) return;
  $("office").hidden = !open;
  $("dashboard").hidden = open;
  $(open ? "officeTab" : "dashboardTab").setAttribute("aria-current", "page");
  $(open ? "dashboardTab" : "officeTab").removeAttribute("aria-current");
  clearTimeout(officeTimer);
  officeTimer = null;
  if (!open) {
    officeView?.hide();
    officePreview = false;
    return;
  }
  try {
    officeError(null);
    officeView = await import("/assets/office/office.js");
    if (!inOffice()) return;
    officeView.show();
    syncOffice();
  } catch (error) { officeError(error); }
}

function officeRuns() {
  if (inOffice() && officeView) officeView.runs(state.runs, officePreview ? null : state.activeRun);
}

function syncOffice() {
  if (!inOffice() || !officeView) return;
  clearTimeout(officeTimer);
  officeTimer = null;
  try {
    officeRuns();
    officeView.update(officePreview ? null : state.activeRun, state.events, reports,
      savedConfig, selectedProfile, officeDisconnected || officeNeedsRefresh);
  } catch (error) { officeError(error); }
}

function officeEvent(event) {
  if (inOffice() && !officeTimer && ["step_update","item_event","verification_result","turn_completed"].includes(event.kind))
    officeTimer = setTimeout(syncOffice, 100);
}

function officeOffline() {
  officeDisconnected = officeNeedsRefresh = true;
  syncOffice();
}

function officeConnected() {
  officeDisconnected = false;
  syncOffice();
  refreshVisibleRuns(true);
}

function openMonitor(task) {
  const preview = officePreview;
  changeView(false);
  if (!state.activeRun || preview) {
    showNewRun();
    return $("goalInput").focus();
  }
  showRunSetup();
  focusStep = task || null;
  renderActiveRun();
  if (state.activeRun.status === "AWAITING_VERIFICATION") switchTab("diff");
  const target = (task && $("graph").querySelector('[aria-pressed="true"]')) || $("activeRunCard");
  if (target === $("activeRunCard")) target.tabIndex = -1;
  target.focus({preventScroll:true});
  target.scrollIntoView({block:"start"});
}

document.getElementById("officeTab").onclick = () => changeView(true);
document.getElementById("dashboardTab").onclick = () => changeView(false);
document.getElementById("officeMonitor").onclick = () => openMonitor();
document.getElementById("officeRun").onchange = async function () {
  officeError(null);
  const id = this.value;
  officePreview = !id;
  if (officePreview) return syncOffice();
  this.disabled = true;
  try {
    if (id === state.activeRunId && !officeNeedsRefresh) syncOffice();
    else await selectRun(id);
  } catch (error) {
    if (state.activeRunId === id) state.activeRunId = state.activeRun?.id || null;
    if (error.status === 404) removeHistory(id);
    officeError(error);
    officeRuns();
  } finally { this.disabled = false; }
};
