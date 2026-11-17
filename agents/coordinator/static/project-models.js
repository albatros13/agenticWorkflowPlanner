/* Direct project model imports. No chat messages or generation calls. */
window.ProjectModels = (() => {
  const el = id => document.getElementById(id);
  const types = {
    eflint: {label:'eFLINT', accept:'.eflint,.flint,.txt', help:'Upload an eFLINT specification or paste its source.'},
    petri_net: {label:'Petri net', accept:'.pnml,.pn,.xml,.txt', help:'Upload PNML XML or a textual .pn net, or paste its source.'},
    bpmn: {label:'BPMN', accept:'.bpmn,.xml', help:'Upload a BPMN 2.0 XML file or paste its source.'},
  };
  const dialog = el('model-import-dialog');
  const form = el('model-import-form');
  const source = el('model-import-source');
  const file = el('model-import-file');
  const save = el('model-import-save');
  let project = null, owner = null, selectedId = null, refreshVersion = 0;
  let session = null, saving = false, reading = false, fileVersion = 0;
  const api = {onSaved: () => {}};

  function error(message = '') {
    el('model-import-error').textContent = message;
    el('model-import-error').hidden = !message;
  }
  function controls() {
    save.disabled = saving || reading || !source.value.trim();
    save.textContent = saving ? 'Saving…' : 'Save to project';
    file.disabled = saving;
    source.disabled = saving || reading;
    el('model-import-cancel').disabled = saving;
  }
  function render() {
    for (const [kind, type] of Object.entries(types)) {
      const stored = project?.artifacts?.[kind];
      document.querySelector(`[data-model-status="${kind}"]`).textContent = stored || (project ? 'Not added' : 'No project selected');
      const button = document.querySelector(`[data-import-model="${kind}"]`);
      button.textContent = `${stored ? 'Replace' : 'Add'} ${type.label}`;
      button.disabled = !project?.id || project.state === 'RETIRED';
    }
  }
  function close() {
    dialog.close(); session = null; reading = false; ++fileVersion;
  }
  api.refresh = async (projectId, user) => {
    const version = ++refreshVersion;
    const changed = selectedId !== projectId || owner !== user;
    if (changed) {
      close(); project = null; owner = user; selectedId = projectId;
      el('model-import-status').textContent = projectId ? 'Loading project models…' : 'Select a project to add models.';
      render();
    }
    if (!projectId) return;
    try {
      const response = await fetch(`/coordinator/projects/${encodeURIComponent(projectId)}?user_id=${encodeURIComponent(user)}`);
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || 'Could not load project models.');
      if (version !== refreshVersion) return;
      project = data; render();
      if (changed) el('model-import-status').textContent = project.state === 'RETIRED' ? 'This project is retired.' : 'Add a model by pasting its contents or choosing a file.';
    } catch (err) {
      if (version !== refreshVersion) return;
      project = null; render();
      el('model-import-status').textContent = err.message;
    }
  };

  for (const button of document.querySelectorAll('[data-import-model]')) {
    button.addEventListener('click', () => {
      if (!project?.id || project.state === 'RETIRED') return;
      const kind = button.dataset.importModel;
      session = {kind, projectId:project.id, user:owner};
      ++fileVersion; saving = false; reading = false; form.reset(); error();
      el('model-import-title').textContent = `${project.artifacts?.[kind] ? 'Replace' : 'Add'} ${types[kind].label}`;
      el('model-import-project').textContent = project.name;
      el('model-import-help').textContent = types[kind].help;
      el('model-import-note').textContent = kind === 'bpmn' && project.artifacts?.petri_net
        ? 'Saving a changed BPMN clears the current Petri net and makes earlier verification outdated.'
        : 'Saving a changed model makes earlier verification outdated.';
      file.accept = types[kind].accept;
      controls(); dialog.showModal(); source.focus();
    });
  }
  source.addEventListener('input', () => { error(); controls(); });
  file.addEventListener('change', async () => {
    const chosen = file.files[0];
    const version = ++fileVersion;
    if (!chosen) { reading = false; controls(); return; }
    reading = false; error(); controls();
    if (chosen.size > 2_000_000) { error('Choose a file smaller than 2 MB.'); return; }
    reading = true; controls();
    try {
      const text = await chosen.text();
      if (version !== fileVersion || !session) return;
      source.value = text;
    } catch (err) {
      if (version === fileVersion) error('Could not read that file. Try another file or paste the contents.');
    } finally {
      if (version === fileVersion) { reading = false; controls(); }
    }
  });
  el('model-import-cancel').addEventListener('click', close);
  dialog.addEventListener('cancel', event => { if (saving) event.preventDefault(); });
  dialog.addEventListener('close', () => { if (!dialog.open) { session = null; ++fileVersion; } });
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (!session || saving || reading || !source.value.trim()) return;
    const request = session;
    if (source.value.length > 2_000_000) { error('The model is too large. Use less than 2 million characters.'); return; }
    saving = true; error(); controls();
    try {
      const response = await fetch(`/coordinator/projects/${encodeURIComponent(request.projectId)}/artifacts?user_id=${encodeURIComponent(request.user)}`, {
        method:'POST', headers:{'Content-Type':'application/json'},
        body:JSON.stringify({kind:request.kind, source:source.value}),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(Array.isArray(data.detail) ? data.detail.map(item => item.msg).join('; ') : data.detail || 'Could not save the model.');
      if (session !== request) return;
      close();
      el('model-import-status').textContent = data.reply || `${types[request.kind].label} saved.`;
      api.onSaved(data, request.user);
      await api.refresh(request.projectId, request.user);
    } catch (err) {
      if (session === request) error(err.message);
    } finally {
      if (!session || session === request) { saving = false; controls(); }
    }
  });
  return api;
})();
