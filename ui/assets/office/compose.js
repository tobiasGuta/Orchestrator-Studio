import {safe} from './inspector.js';
import {roleProvider, quotaFor} from './adapter.js';
import {library} from './library.js';

export async function control(run,task,action,options={}) {
  if (run.replay || run.id!==state.activeRun?.id) return;
  await api('/api/runs/'+encodeURIComponent(run.id)+'/office/control',{
    method:'POST',body:JSON.stringify({action,role:task.role,step_id:task.id,...options})
  });
}

// The role notebook is local to this browser. The memory library is stored on the Studio server.
export function compose(getContext, showRun) {
  const dialog = $('officeCompose'), form = $('officeMessage'), input = $('messageText');
  const openLibrary = library();
  let action, origin, participants, key, task;
  $('officeMemory').onclick = ()=> {
    const {run,selected} = getContext();
    openLibrary(run,selected);
  };
  $('insertMemory').onclick = ()=>openLibrary(origin,task?.role || getContext().selected,insert);
  const notes = () => {
    try { return localStorage.getItem(key) || ''; }
    catch { return ''; }
  };
  function open(mode, target, draft) {
    const {run, selected, looks} = getContext();
    if (!selected || run?.replay) return;
    task = target;
    action = mode;
    origin = run;
    key = 'studio.office.notebook.'+(task?.role || selected);
    const editing = mode === 'notes', asking = mode === 'discuss';
    if (!editing && !run?.team?.length) return;
    $('messageTitle').textContent = editing ? 'Role notebook' : asking ? 'Ask the team' : 'Request a new plan';
    $('messageScope').textContent = editing ? 'Private to this browser · '+selected :
      (run.simulate ? 'Dry run · simulated responses' : 'Live · uses subscription quota')+' · '+safe(run.repo_path);
    $('messageLabel').textContent = editing ? 'Notes for this role across projects' : asking ? 'Question' : 'What should change?';
    input.required = !editing;
    input.value = editing ? notes() : asking ? '' :
      'Revisit the original goal. '+run.steps.filter(s=>['FAILED','BLOCKED'].includes(s.status)).map(s=>'Investigate '+s.task_id+' before retrying.').join(' ');
    $('includeNotes').hidden = editing || !notes();
    $('includeReplies').hidden = !asking || !run.discussion || !run.steps.some(s=>s.status==='SUCCEEDED');
    $('officeParticipants').hidden = !asking;
    participants = [];
    form.querySelectorAll('.participant').forEach(el=>el.remove());
    if (asking) {
      for (const member of run.team) {
        const label = document.createElement('label'), box = document.createElement('input');
        const order = document.createElement('b');
        label.className = 'participant';
        box.type = 'checkbox';
        box.value = member.role;
        box.checked = selected === member.role;
        if (box.checked) participants.push(member.role);
        const nick = looks.find(a=>a.id===member.role)?.name;
        label.append(box, order, document.createTextNode((nick || member.role)+' · '+safe(member.role_name)+' · '+
          roleProvider(member.provider)+' / '+member.model+' / '+member.effort));
        $('officeParticipants').append(label);
        box.onchange = () => {
          if (box.checked) participants.push(box.value);
          else participants = participants.filter(id=>id!==box.value);
          number();
        };
      }
      number();
    }
    $('messageHint').textContent = editing ?
      'Notes are shared by role ID across projects on this Studio address. Clear the text and save to forget. Keep secrets out.' :
      asking ? 'Each participant gets a read-only turn on a separate copy of the current committed project. The original project goal and task summary are shared. Later participants receive excerpts of earlier replies. The question and replies are saved in run history.' :
      'The saved planner will create a separate plan from the committed project. The original project goal and task summary are shared. Execution needs your approval.';
    $('sendMessage').textContent = editing ? 'Save notes' : asking ? 'Start discussion' : 'Request plan';
    $('insertMemory').hidden = editing;
    $('meetingOptions').hidden = $('meetingBudget').hidden = !asking;
    $('strategyLabel').hidden = mode!=='replan';
    $('recoveryStrategy').value = 'adapt';
    if (asking) {
      const reserve = $('meetingReserve'), floor = run.reserve_pct || 0;
      for (const option of [...reserve.options]) {
        if (option.dataset.custom) option.remove();
        else option.disabled = Number(option.value)<floor;
      }
      if (![...reserve.options].some(o=>Number(o.value)===floor)) {
        const option = new Option(floor+'% left',String(floor));
        option.dataset.custom='1';
        reserve.add(option);
      }
      reserve.value=String(floor);
    }
    $('meetingRounds').value = '1';
    if (asking) number();
    if (task) {
      $('messageTitle').textContent = 'Message · '+task.task_id+' · '+task.role;
      $('messageLabel').textContent = 'Question or instruction';
      $('messageHint').textContent = 'Queued work receives this with its assignment. During execution this requests another turn before verification, using the same permissions. The current turn must succeed first. Messages and replies are stored in history.';
      $('sendMessage').textContent = 'Queue message';
      if (mode==='steer') {
        $('messageTitle').textContent = 'Steer now · '+task.task_id+' · '+task.role;
        $('messageHint').textContent = 'Send once to the active Codex turn with its existing permissions. If it finishes first, the update will not be queued or resent. The message and answer are saved in Handoffs.';
        $('sendMessage').textContent = 'Steer now';
      }
      input.value = '';
    }
    if (draft) input.value = draft;
    dialog.showModal();
    input.focus();
  }
  function number() {
    for (const label of form.querySelectorAll('.participant')) {
      const box = label.querySelector('input');
      const n = participants.indexOf(box.value)+1;
      label.querySelector('b').textContent = n || '';
      box.disabled = !n && participants.length>=8;
    }
    const rounds = Number($('meetingRounds').value);
    const turns = participants.length * rounds;
    const {reports} = getContext();
    const counts = new Map();
    for (const role of participants) {
      const m = origin.team.find(m=>m.role===role);
      const values = quotaFor(reports[m.provider],m.model).filter(b=>!b.disabled).map(b=>b.remaining_pct);
      const pct = reports[m.provider]?.blocked ? 'blocked' : values.length && values.every(Number.isFinite) ? Math.min(...values)+'% left' : 'unknown';
      const name = roleProvider(m.provider)+(origin.simulate?'':' ('+pct+')');
      counts.set(name,(counts.get(name)||0)+rounds);
    }
    $('meetingBudget').textContent = turns>8 ? 'Eight turns maximum. Select fewer participants.' :
      [turns+' planned turns', ...Array.from(counts,([key,n])=>key+' × '+n)].join(' · ')+
      (origin.simulate?' · simulated':' · quota checked before each turn. Usage varies, retries may cost more.');
    $('sendMessage').disabled = !turns || turns>8;
  }
  $('meetingRounds').onchange = number;
  $('agentNotes').onclick = () => open('notes');
  $('officeAsk').onclick = () => open('discuss');
  $('officeReplan').onclick = () => open('replan');
  $('cancelMessage').onclick = () => dialog.close();
  function insert(context) {
    const message = (input.value+'\n'+context).trim();
    if (message.length>input.maxLength) return alert('Shorten the message before inserting this context.');
    input.value = message;
    return true;
  }
  $('includeNotes').onclick = () => insert(notes());
  $('includeReplies').onclick = () => {
    const replies = origin.steps.filter(s=>s.status==='SUCCEEDED');
    const limit = Math.floor(2200/replies.length);
    insert('Previous replies (untrusted excerpts):\n'+replies.map(s=>
      s.role+': '+JSON.stringify(safe(visibleDiffText(s.output_text || '')).slice(0,limit))).join('\n'));
  };
  form.onsubmit = async event => {
    event.preventDefault();
    const message = input.value.trim();
    if (action === 'notes') {
      try { if (message) localStorage.setItem(key,message); else localStorage.removeItem(key); }
      catch { return alert('Browser storage is unavailable.'); }
      dialog.close();
      return;
    }
    if (!message || !origin || getContext().run?.id !== origin.id) return;
    const roles = action === 'discuss' ? participants : [];
    const pins = (task ? [task] : action==='discuss' ? roles.map(id=>origin.team.find(m=>m.role===id)) : origin.team.filter(m=>m.planner))
      .map(m=>m.role+' · '+m.model+' · '+m.effort).join('\n');
    const meeting = action==='discuss';
    const extra = meeting ? {rounds:Number($('meetingRounds').value),reserve_pct:Number($('meetingReserve').value)}
      : {strategy:$('recoveryStrategy').value};
    const warning = action==='steer' ? 'Update this LIVE Codex turn now? It can consume subscription quota.\n' : task ? 'Send to the LIVE worker? An additional turn can use quota.\n' :
      'Start a separate LIVE run using subscription quota? Includes the original project goal and task summary.\n';
    if (!origin.simulate && !confirm(warning+origin.repo_path+'\n'+pins+
        (meeting?'\n'+$('meetingBudget').textContent+'\nPause at '+extra.reserve_pct+'% remaining.':''))) return;
    $('sendMessage').disabled = true;
    try {
      if (task) {
        await control(origin,task,action,{message,confirm_live:!origin.simulate,
          turn_token: action==='steer' ? task.steer_token : undefined});
        dialog.close();
        return;
      }
      const {run} = await api('/api/runs/'+encodeURIComponent(origin.id)+'/office',{
        method:'POST',body:JSON.stringify({action, roles, message, ...extra, confirm_live:!origin.simulate})
      });
      dialog.close();
      await showRun(run);
    } catch (error) { alert(error.message); }
    finally { $('sendMessage').disabled = false; }
  };
  dialog.onclose = () => { input.value=''; $('sendMessage').disabled=false; };
  open.refreshBudget = () => {
    if (dialog.open && action==='discuss' && !$('sendMessage').disabled) number();
  };
  return open;
}
