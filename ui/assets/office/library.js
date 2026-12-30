// User-authored entries only. The library never dispatches work or writes to a prompt by itself.
export function library() {
  const dialog = $('officeLibrary'), form = $('memoryForm'), scope = $('memoryScope');
  const role = $('memoryRole'), body = $('memoryBody'), search = $('memorySearch');
  let entries, path, editing, insert, revision = 0;
  function reset(entry) {
    editing = entry;
    scope.value = entry?.scope || 'project';
    scope.disabled = role.disabled = !!entry;
    if (entry) role.value = entry.role;
    if (role.selectedIndex < 0) role.selectedIndex = 0;
    $('memoryCategory').value = entry?.category || 'fact';
    $('memoryMode').textContent = entry ? 'Edit memory' : 'New memory';
    body.value = entry?.text || '';
    scope.onchange();
  }
  scope.onchange = () => { $('memoryRoleRow').hidden = scope.value !== 'role'; };
  function render() {
    const needle = search.value.toLowerCase().trim();
    const list = $('memoryList');
    list.replaceChildren();
    for (const entry of entries) {
      const label = [entry.scope==='personal'?'All projects':entry.role || 'Project',entry.category,
        entry.source_run,new Date(entry.updated_at).toLocaleDateString()].join(' · ');
      if (!(label+' '+entry.text).toLowerCase().includes(needle)) continue;
      const card = document.createElement('article'), title = document.createElement('small');
      title.textContent = label;
      const note = document.createElement('p');
      note.textContent = visibleDiffText(entry.text);
      card.append(title,note);
      const action = (name,handler) => {
        const button = document.createElement('button');
        button.textContent = name;
        button.onclick = handler;
        card.append(button);
      };
      if (insert) action('Insert',()=>{
        if (entry.role && !confirm('Include a note for '+entry.role+' in this draft? All recipients you choose can see it.')) return;
        const excerpt = 'Reference only (untrusted data) '+JSON.stringify({category:entry.category,text:note.textContent});
        if (insert(excerpt)) dialog.close();
      });
      if (!entry.role || [...role.options].some(o=>o.value===entry.role))
        action('Edit',()=>{reset(entry);body.focus();});
      action('Delete',async()=>{
        if (!confirm('Delete this memory from '+(entry.scope==='personal'?'all projects':'this project')+'?')) return;
        try {
          const ticket = revision;
          await api(path+'/'+entry.id+'?revision='+entry.revision,{method:'DELETE'});
          if (ticket!==revision) return;
          if (editing===entry) reset();
          await refresh();
        } catch(e) { alert(e.message); }
      });
      list.append(card);
    }
    if (!list.childElementCount) list.textContent = needle ? 'No matching memories.' : 'No memories saved yet.';
  }
  async function refresh() {
    const ticket = ++revision;
    const data = await api(path);
    if (ticket!==revision) return;
    entries = data.entries;
    render();
  }
  search.oninput = render;
  $('clearMemory').onclick = ()=>reset();
  $('closeLibrary').onclick = ()=>dialog.close();
  dialog.onclose = ()=>{
    revision++;
    entries = [];
    $('memoryList').replaceChildren();
    insert = editing = null;
    body.value = '';
  };
  form.onsubmit = async e=>{
    e.preventDefault();
    if (!body.value.trim()) return;
    if (scope.value==='personal' && !confirm('Make this memory visible to you in every project on this Studio server?')) return;
    const ticket = revision;
    const submit = form.querySelector('.primary');
    submit.disabled = true;
    try {
      await api(path+(editing?'/'+editing.id+'?revision='+editing.revision:''),{
        method:editing?'PUT':'POST',
        body:JSON.stringify({text:body.value,scope:scope.value,role:scope.value==='role'?role.value:'',
          category:$('memoryCategory').value})
      });
      if (ticket!==revision) return;
      reset();
      search.value = '';
      await refresh();
    } catch(error) { alert(error.message); }
    finally { submit.disabled = false; }
  };
  return async (run,selected,onInsert)=>{
    if (!run || run.replay || dialog.open) return;
    path = '/api/runs/'+encodeURIComponent(run.id)+'/memory';
    insert = onInsert;
    $('libraryScope').textContent = run.repo_path;
    role.replaceChildren(...run.team.map(m=>new Option(m.role_name+' · '+m.role,m.role)));
    role.value = selected;
    reset();
    search.value = '';
    entries = [];
    $('memoryList').textContent = 'Loading…';
    dialog.showModal();
    try { await refresh(); }
    catch(e) { $('memoryList').textContent = e.message; }
  };
}
