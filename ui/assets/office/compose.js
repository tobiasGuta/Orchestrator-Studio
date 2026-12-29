import {safe} from './inspector.js';
import {roleProvider} from './adapter.js';

// User-written notes stay in the browser unless explicitly included in a message.
export function compose(getContext, showRun) {
  const dialog = $('officeCompose'), form = $('officeMessage'), input = $('messageText');
  let action, origin, participants, key;
  const notes = () => {
    try { return localStorage.getItem(key) || ''; }
    catch { return ''; }
  };
  function open(mode) {
    const {run, selected, looks} = getContext();
    if (!selected || run?.replay) return;
    action = mode;
    origin = run;
    key = 'studio.office.notebook.'+selected;
    const editing = mode === 'notes', asking = mode === 'discuss';
    if (!editing && !run?.team?.length) return;
    $('messageTitle').textContent = editing ? 'Role notebook' : asking ? 'Ask the team' : 'Request a new plan';
    $('messageScope').textContent = editing ? 'Private to this browser · '+selected :
      (run.simulate ? 'Dry run · simulated responses' : 'Live · uses subscription quota')+' · '+safe(run.repo_path);
    $('messageLabel').textContent = editing ? 'Notes for this role across projects' : asking ? 'Question' : 'What should change?';
    input.required = !editing;
    input.value = editing ? notes() : asking ? '' :
      'Revisit the original goal. '+run.steps.filter(s=>s.status==='FAILED').map(s=>'Investigate '+s.task_id+' before retrying.').join(' ');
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
      asking ? 'Each participant gets a read-only turn on a separate copy of the current committed project. Later participants receive excerpts of earlier replies. The question and replies are saved in run history.' :
      'The saved planner will create a separate plan from the committed project. The existing run stays unchanged. Execution needs your approval.';
    $('sendMessage').textContent = editing ? 'Save notes' : asking ? 'Start discussion' : 'Request plan';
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
    $('sendMessage').disabled = !participants.length;
  }
  $('agentNotes').onclick = () => open('notes');
  $('officeAsk').onclick = () => open('discuss');
  $('officeReplan').onclick = () => open('replan');
  $('cancelMessage').onclick = () => dialog.close();
  function insert(context) {
    const message = (input.value+'\n'+context).trim();
    if (message.length>input.maxLength) return alert('Shorten the message before inserting this context.');
    input.value = message;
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
    const pins = (action==='discuss' ? roles.map(id=>origin.team.find(m=>m.role===id)) : origin.team.filter(m=>m.planner))
      .map(m=>m.role+' · '+m.model+' · '+m.effort).join('\n');
    if (!origin.simulate && !confirm('Start a separate LIVE run using subscription quota?\n'+origin.repo_path+'\n'+pins+
        '\nThe new run will receive your message and source goal and task summary.')) return;
    $('sendMessage').disabled = true;
    try {
      const {run} = await api('/api/runs/'+encodeURIComponent(origin.id)+'/office',{
        method:'POST',body:JSON.stringify({action, roles, message, confirm_live:!origin.simulate})
      });
      dialog.close();
      await showRun(run);
    } catch (error) { alert(error.message); }
    finally { $('sendMessage').disabled = false; }
  };
  dialog.onclose = () => { input.value=''; $('sendMessage').disabled=false; };
}
