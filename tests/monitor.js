(async () => {
  const check = (ok, name) => { if (!ok) throw Error(name); };
  const find = selector => document.querySelector(selector);
  const tick = () => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
  Object.defineProperty(navigator,"clipboard",{value:{writeText: text => window.copied = text}});
  const run = state.activeRun;
  check(run.goal.length > 20000 && find(".selected").innerText.includes("Attempt 2"), "long mission and retries");
  find("#activeRunTitle summary").click();
  find("[data-copy-text=goal]").click();
  check(window.copied === run.goal,"copy goal");
  find("#activeRunTitle summary").click();
  find("[data-expand=instructions]").click();
  check(document.querySelectorAll(".instructions[open]").length===4,"expand");
  find("[data-expand=none]").click();
  find("[data-expand=taskResults]").click();
  // Native toggle events may run after animation frames. Wait for all four results.
  const deadline = performance.now() + 3000;
  while (document.querySelectorAll(".taskResults[open] > div:not(:empty)").length !== 4) {
    check(performance.now() < deadline, "result panels did not populate");
    await new Promise(resolve => setTimeout(resolve, 15));
  }
  check(!find(".taskResults script") && $("dagGrid").innerText.includes("No response recorded"),"missing output");
  find("[data-task-id=t2] [data-copy-text=raw]").click();
  check(window.copied==="original response","raw response");
  find("[data-task-id=t2] [data-copy-text=result]").click();
  check(window.copied.includes("changes required") && window.copied.includes("Recheck"),"structured result");
  check(readableOutput("{invalid <script>").includes("&lt;script&gt;"),"malformed JSON");
  const graph = find(".graphScroll");
  if (innerWidth <= 600) {
    check(graph.scrollWidth <= graph.clientWidth, "graph overflow");
    check(find("[data-node=t2] .nodeDeps").innerText.includes("t1") &&
      find("[data-node=t2]").offsetTop > find("[data-node=t1]").offsetTop, "vertical dependencies");
  }
  check(find(".mergeSummary").innerText.includes("Orchestration incomplete") &&
    find(".mergeSummary").innerText.includes("Unresolved findings"), "merge reasons");
  const openReader = find(".selected [data-read-result]");
  openReader.focus();
  openReader.click();
  check($("resultReader").open && find("#readerBody table") &&
    $("resultReader").clientWidth >= innerWidth - 20, "fullscreen reader");
  find("#readerBody [data-copy-text=result]").click();
  check(window.copied.includes("Recovery behavior"),"reader copy");
  $("closeReader").click();
  check(!$("resultReader").open && document.activeElement === openReader, "reader focus");
  const pane = find(".selected .taskResults > div");
  pane.scrollTop = 120;
  state.activeRun = {...run,status:"RUNNING"};
  renderActiveRun();
  check(find(".selected .taskResults").open && pane.scrollTop===120,"resume preserves reading");
  const task = {...run.steps[1],status:"AWAITING_APPROVAL"};
  state.activeRun = {...run,status:"AWAITING_APPROVAL",steps:[task]};
  renderActiveRun();
  check(find(".instructions").open && find(".instructions").innerText.includes("test_queue.py") &&
    find(".instructions").innerText.includes("pytest -q"),"plan scope");
  state.activeRun = run;
  renderActiveRun();
  find("[data-expand=none]").click();
  const box = $("tab-stream");
  check(box.childElementCount === 500 && stream.matches.length === 1251,"bounded log");
  box.scrollTop = 55;
  await tick();
  const first = box.firstElementChild;
  state.events.push({...state.events.at(-1), id:5000, kind:"attempt_interrupted", payload:{message:"Worker waiting for quota recovery"}});
  queueStream();
  await tick();
  check(first===box.firstElementChild && box.scrollTop===55 && stream.unseen===1,"incremental stream");
  $("latestLog").click();
  check(stream.following && !stream.unseen,"jump");
  $("logKind").value = "Warning";
  $("logKind").dispatchEvent(new Event("input",{bubbles:true}));
  await tick();
  check(stream.matches.length===2,"category");
  $("logKind").value = "";
  $("logTask").value = "t1";
  $("logTask").dispatchEvent(new Event("input",{bubbles:true}));
  await tick();
  check(stream.matches.length===1250,"task");
  $("logTask").value = "";
  $("logTask").dispatchEvent(new Event("input",{bubbles:true}));
  await tick();
  return true;
})()
