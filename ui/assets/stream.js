// Keep the full event sequence for search and copy. Limit only the initial DOM window.
const logPage = 500;
let stream, logFrame;
function resetStream(events) {
  state.events = events;
  stream = {seen: 0, matches: [], tasks: new Set(), start: 0, more: events.length >= 300,
    pending: false, following: true, unseen: 0, refresh: true};
  $("logTask").innerHTML = '<option value="">All tasks</option>';
  $("logSearch").value = $("logKind").value = "";
  $("rawLog").checked = false;
  $("tab-stream").replaceChildren();
  $("latestLog").textContent = "Jump to latest";
  $("logCount").textContent = "";
  $("expandLog").setAttribute("aria-pressed", "false");
  $("expandLog").textContent = "Expand log";
  $("activeRunCard").classList.remove("logExpanded");
  resetCopyLog();
}

function mergeEvents(events) {
  const last = state.events.at(-1)?.id || 0;
  for (const event of events) if (event.id > last) state.events.push(event);
}

function eventCategory(ev) {
  const p = ev.payload || {};
  if (p.error || p.exit_code > 0 || /error|fail|blocked|changes_required/i.test(ev.kind + (p.status || p.verdict || ""))) return "Error";
  if (/warn|pause|interrupt|retry|quota|escalat|cancel/i.test(ev.kind)) return "Warning";
  if (ev.kind.startsWith("verification")) return "Verification";
  if (p.tool_name || p.command || /tool|command/.test(p.item_type || p.step_type)) return "Tool";
  if (p.text || p.text_delta || /response|review_result|plan_generated/.test(ev.kind)) return "Response";
  return "Info";
}

function logText(event) {
  return $("rawLog").checked ? JSON.stringify(event) : streamFields(event).join("  ");
}

function logLine(ev) {
  const [time, task, message] = streamFields(ev);
  const category = eventCategory(ev);
  return `<div class="ev-line"><span class="ev-ts">${esc(time)}</span><span class="ev-kind">${esc(task)}</span><span><b class="log${category}">${category}</b> ${esc($("rawLog").checked ? JSON.stringify(ev) : message)}</span></div>`;
}

function filterEvents(events) {
  const search = $("logSearch").value.trim().toLowerCase();
  const category = $("logKind").value, task = $("logTask").value;
  return events.filter(ev => (!task || task === streamFields(ev)[1]) &&
    (!category || category === eventCategory(ev)) &&
    (!search || logText(ev).toLowerCase().includes(search) || ev.kind.toLowerCase().includes(search)));
}

function queueStream() {
  if (!logFrame) logFrame = requestAnimationFrame(() => {
    logFrame = null;
    if (state.activeTab === "stream") renderStream();
  });
}

async function loadEarlier(current) {
  current.pending = true;
  try {
    const { events } = await api("/api/runs/" + encodeURIComponent(state.activeRunId) + "/events");
    if (current !== stream) return;
    const live = state.events;
    state.events = events;
    mergeEvents(live);
    current.more = false;
    current.refresh = true;
    queueStream();
  } catch (err) {
    if (current === stream) {
      current.failed = true;
      updateLogCount();
      $("logCount").textContent = "Earlier events unavailable. " + err.message;
    }
  } finally { current.pending = false; }
}

function renderStream() {
  const visible = state.activeTab === "stream" && state.activeRunId;
  $("logFilters").hidden = $("streamTools").hidden = !visible;
  if (!visible) return;
  if (stream.more && !stream.pending && !stream.failed) loadEarlier(stream);
  const box = $("tab-stream");
  const oldCount = stream.matches.length;
  const batch = state.events.slice(stream.refresh ? 0 : stream.seen);
  if (!stream.refresh && !batch.length) return;
  for (const ev of batch) {
    const task = streamFields(ev)[1];
    if (!stream.tasks.has(task)) {
      stream.tasks.add(task);
      $("logTask").add(new Option(task, task));
    }
  }
  const hits = filterEvents(batch);
  if (stream.refresh) stream.matches = hits;
  else for (const ev of hits) stream.matches.push(ev);
  const total = stream.matches.length;
  const top = box.scrollTop;
  const anchor = !stream.following && box.querySelector(".ev-line")?.dataset.event;
  if (stream.refresh || !oldCount) {
    stream.start = Math.max(0, total - logPage);
    if (anchor) {
      const idx = stream.matches.findIndex(e => String(e.id) === anchor);
      if (idx >= 0) stream.start = idx;
    }
    box.innerHTML = stream.matches.slice(stream.start).map(logLine).join("") ||
      (state.events.length ? "No matching events." : "Waiting for events…");
    if (!stream.following) box.scrollTop = top;
  } else if (hits.length) {
    box.insertAdjacentHTML("beforeend", hits.map(logLine).join(""));
    if (!stream.following) stream.unseen += hits.length;
    if (stream.following && box.childElementCount > logPage * 2) {
      while (box.childElementCount > logPage) box.firstElementChild.remove();
      stream.start = total - logPage;
    }
  }
  if (box.firstElementChild) box.firstElementChild.dataset.event = stream.matches[stream.start].id;
  stream.refresh = false;
  stream.seen = state.events.length;
  if (stream.following) box.scrollTop = box.scrollHeight;
  updateLogCount();
}

function updateLogCount() {
  const n = stream.matches.length;
  $("logCount").textContent = (stream.more ? stream.failed ? "Earlier events unavailable · " : "Loading history · " : "") +
    (stream.start ? (stream.start + 1) + "–" + n + " of " : "") + n + " matches";
  $("latestLog").textContent = stream.unseen ? stream.unseen + " new · Jump to latest" : "Jump to latest";
  $("olderLog").hidden = !stream.start && !stream.failed;
  $("olderLog").textContent = stream.failed ? "Retry history" : "Earlier events";
}

function resetCopyLog() {
  $("copyLogStatus").textContent = "";
  $("logFallback").hidden = true;
  $("logFallback").value = "";
}

async function copyLog(filtered = false) {
  const current = stream, id = state.activeRunId;
  if (!id) return;
  const status = $("copyLogStatus");
  resetCopyLog();
  status.textContent = "Loading saved events…";
  try {
    const {events} = await api("/api/runs/" + encodeURIComponent(id) + "/events");
    if (stream !== current) return;
    const rows = filtered ? filterEvents(events) : events;
    if (!rows.length) {
      status.textContent = "No events to copy.";
      return;
    }
    const text = rows.map(logText).join("\n");
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      if (stream !== current) return;
      const field = $("logFallback");
      field.value = text;
      field.hidden = false;
      field.select();
      status.textContent = "Log selected. Press Ctrl+C or ⌘C to copy.";
      if (!document.execCommand?.("copy")) return;
      resetCopyLog();
    }
    if (stream === current) status.textContent = "Copied " + rows.length.toLocaleString() + " events.";
  } catch (err) {
    if (stream === current) status.textContent = "Copy failed. " + err.message;
  }
}

function initStream() {
  const box = $("tab-stream");
  resetStream([]);
  $("logFilters").oninput = () => {
    stream.refresh = stream.following = true;
    stream.unseen = 0;
    resetCopyLog();
    queueStream();
  };
  $("copyFiltered").onclick = () => copyLog(true);
  $("olderLog").onclick = () => {
    if (stream.failed) {
      stream.failed = false;
      return loadEarlier(stream);
    }
    const start = Math.max(0, stream.start - logPage);
    const height = box.scrollHeight;
    const top = box.scrollTop;
    box.insertAdjacentHTML("afterbegin", stream.matches.slice(start, stream.start).map(logLine).join(""));
    stream.start = start;
    box.firstElementChild.dataset.event = stream.matches[start].id;
    box.scrollTop = top + box.scrollHeight - height;
    updateLogCount();
  };
  $("latestLog").onclick = () => {
    stream.following = true;
    stream.unseen = 0;
    box.scrollTop = box.scrollHeight;
    updateLogCount();
  };
  box.onscroll = () => {
    if (!box.clientHeight) return;
    stream.following = box.scrollHeight - box.clientHeight - box.scrollTop < 12;
    if (stream.following && stream.unseen) {
      stream.unseen = 0;
      updateLogCount();
    }
  };
  $("expandLog").onclick = () => {
    const expanded = $("activeRunCard").classList.toggle("logExpanded");
    $("expandLog").setAttribute("aria-pressed", String(expanded));
    $("expandLog").textContent = expanded ? "Shrink log" : "Expand log";
    if (stream.following) box.scrollTop = box.scrollHeight;
    $("logFilters").scrollIntoView({block:"nearest"});
  };
  $("activeRunCard").addEventListener("keydown", e => {
    if (e.key === "Escape" && state.activeTab === "stream" && $("activeRunCard").classList.contains("logExpanded")) {
      e.stopPropagation();
      $("expandLog").click();
      $("expandLog").focus();
    }
  });
}
