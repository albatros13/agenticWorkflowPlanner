import {request, node} from './api.js';
import {Workbench} from './state.js';
import {Editor, DraftBuffer} from './editors.js';
import {normativeAction, saveProperties, renderNormative} from './normative.js';
import {physicalAction, renderPhysical} from './physical.js';
import {qualificationAction, renderQualification, navigateQuestions} from './qualification.js';
import {captureQuestionAnswer} from './questions.js';
import {renderVerification, history, check} from './verification.js';
import {renderModel, fitModel, resetViewers} from './viewers.js';

const w = new Workbench();
const destinations = {normative:document.getElementById('properties-drawer'),compliance:document.getElementById('compliance-dialog')};
const safely = (fn,destination = 'app-status') => async event => {
  const epoch = w.epoch;
  try { await fn(event); } catch (error) { if (epoch === w.epoch) w.error(error,destination); }
};
const editorStatus = kind => ({legal_text:'legal-status',eflint:'eflint-status',description:'description-status',requirements:'properties-status',ltl:'properties-status'}[kind] || 'physical-status');
for (const [kind,host,label,extension,prose] of [
  ['legal_text','legal-editor','Legal text','.txt,.md',true], ['eflint','eflint-editor','eFLINT','.eflint'],
  ['description','description-editor','Process description','.txt,.md',true],
  ['requirements','requirements-editor','Requirements','.txt,.md',true], ['ltl','ltl-editor','LTL properties','.ltl']
]) w.editors[kind] = new Editor(host,kind,label,extension,() => { w.changed(); w.onRender(); },error => w.error(error,editorStatus(kind)),prose);
for (const [kind,extension] of [['bpmn','.bpmn,.xml'],['petri_net','.pnml,.pn']]) {
  w.editors[kind] = new DraftBuffer(kind,extension,() => { w.changed(); w.onRender(); },error => w.error(error,'physical-status'));
  document.getElementById('physical').append(w.editors[kind].file);
}
const validate = node('button','Validate eFLINT'); validate.dataset.mutation = ''; validate.dataset.action = 'validate_eflint';
const diagnostics = node('details'), diagnosticsTitle = node('summary','Diagnostics'), diagnosticsBody = node('div'); diagnosticsBody.id = 'eflint-diagnostics'; diagnostics.append(diagnosticsTitle,diagnosticsBody);
w.editors.eflint.tools.append(validate,diagnostics);
w.onRender = () => {
  if (!w.data) return;
  renderNormative(w); renderPhysical(w); renderQualification(w);
  for (const [mode,destination] of Object.entries(destinations)) renderVerification(w,mode,destination);
  w.paintBusy();
};
function tab(name, focus = false) {
  w.tab = name;
  if (name !== 'physical') { document.getElementById('model-stage').classList.remove('expanded'); document.getElementById('collapse-model').hidden = true; document.getElementById('expand-model').setAttribute('aria-pressed','false'); }
  for (const button of document.querySelectorAll('[role=tab]')) {
    const selected = button.dataset.tab === name; button.setAttribute('aria-selected',String(selected)); button.tabIndex = selected ? 0 : -1;
    document.getElementById(button.dataset.tab).hidden = !selected; if (selected && focus) button.focus();
  }
  w.onRender();
}
const tabs = [...document.querySelectorAll('[role=tab]')];
tabs.forEach((button,index) => {
  button.onclick = () => tab(button.dataset.tab);
  button.onkeydown = event => {
    const next = event.key === 'ArrowRight' ? (index+1)%tabs.length : event.key === 'ArrowLeft' ? (index+tabs.length-1)%tabs.length : event.key === 'Home' ? 0 : event.key === 'End' ? tabs.length-1 : null;
    if (next !== null) { event.preventDefault(); tab(tabs[next].dataset.tab,true); }
  };
});
// Native modal dialogs provide the focus trap and Escape handling; closing is never a mutation.
function openDialog(id, opener = document.activeElement) {
  const dialog = document.getElementById(id);
  dialog.returnFocus = opener.closest?.('.menu')?.querySelector('summary') || opener;
  document.querySelectorAll('.menu[open]').forEach(menu => { menu.open = false; });
  dialog.showModal();
}
document.querySelectorAll('dialog').forEach(dialog => dialog.addEventListener('close',() => {
  const target = dialog.returnFocus; if (target?.isConnected && target.getClientRects().length) target.focus();
}));
document.querySelectorAll('[data-close]').forEach(button => button.onclick = () => document.getElementById(button.dataset.close).close());
document.addEventListener('click',event => document.querySelectorAll('.menu[open]').forEach(menu => {
  if (!menu.contains(event.target) || event.target.closest('button,a')) menu.open = false;
}));
document.addEventListener('keydown',event => {
  if (event.key !== 'Escape') return;
  const menu = document.querySelector('.menu[open]'); if (menu) { event.preventDefault(); menu.open = false; menu.querySelector('summary').focus(); }
});
document.querySelectorAll('[data-pane]').forEach(button => button.onclick = () => {
  const controls = button.parentElement, pane = document.getElementById(controls.dataset.panes); pane.dataset.activePane = button.dataset.pane;
  controls.querySelectorAll('button').forEach(b => b.setAttribute('aria-pressed',String(b === button))); w.onRender();
});
w.showVerificationView = (mode,view) => {
  const prefix = mode === 'normative' ? 'property' : 'compliance';
  destinations[mode].querySelectorAll(`[data-${prefix}-view]`).forEach(button => button.setAttribute('aria-pressed',String(button.dataset[`${prefix}View`] === view)));
  for (const name of mode === 'normative' ? ['author','results','history'] : ['results','history']) document.getElementById(prefix + '-' + name).hidden = name !== view;
};
for (const [mode,destination] of Object.entries(destinations)) {
  const prefix = mode === 'normative' ? 'property' : 'compliance';
  destination.querySelectorAll(`[data-${prefix}-view]`).forEach(button => button.onclick = safely(async () => {
    const view = button.dataset[`${prefix}View`]; w.showVerificationView(mode,view); if (view === 'history') await history(w,mode,destination);
  },mode === 'normative' ? 'properties-status' : 'compliance-status'));
  destination.querySelector('[data-check]').onclick = safely(() => check(w,mode,destination),mode === 'normative' ? 'properties-status' : 'compliance-status');
}
document.getElementById('open-properties').onclick = event => { openDialog('properties-drawer',event.currentTarget); w.onRender(); };
document.getElementById('open-compliance').onclick = event => { openDialog('compliance-dialog',event.currentTarget); w.onRender(); };
document.getElementById('open-description').onclick = event => openDialog('description-drawer',event.currentTarget);
async function listProjects(selected = '') {
  const user = document.getElementById('user').value.trim() || 'default';
  const data = await request(user,'/coordinator/projects');
  if (user !== (document.getElementById('user').value.trim() || 'default')) return;
  const select = document.getElementById('projects'); select.replaceChildren(new Option('Select a project',''));
  data.projects.forEach(p => select.add(new Option(p.name,p.id))); select.value = selected;
}
async function selectProject(id) {
  document.querySelectorAll('dialog[open]').forEach(dialog => dialog.close());
  resetViewers(); w.verification = {}; w.validation = null;
  document.querySelectorAll('.local-status').forEach(el => { el.hidden = true; el.textContent = ''; });
  for (const destination of Object.values(destinations)) {
    destination.selection = (destination.selection || 0) + 1;
    destination.querySelector('[data-verification-result]').replaceChildren(node('p','Run a check or choose a result from History.','empty'));
    destination.querySelector('[data-run-list]').replaceChildren();
  }
  await w.select(id,document.getElementById('user').value.trim() || 'default');
  try { localStorage.setItem('workbench-project',w.id); localStorage.setItem('workbench-user',w.user); } catch (_) {}
}
document.getElementById('projects').onchange = safely(event => selectProject(event.target.value));
document.getElementById('user').onchange = safely(async () => { await selectProject(''); await listProjects(); });
document.getElementById('refresh').onclick = safely(() => w.task('Refreshing',() => Promise.resolve(),async () => {
  for (const [mode,destination] of Object.entries(destinations)) if (destination.open) await history(w,mode,destination);
}));
document.getElementById('new-project').onclick = event => { openDialog('project-dialog',event.currentTarget); document.getElementById('new-name').focus(); };
document.getElementById('project-form').onsubmit = safely(async event => {
  event.preventDefault(); const button = event.submitter; if (button.disabled) return; button.disabled = true;
  try {
    const user = document.getElementById('user').value.trim() || 'default';
    const response = await request(user,'/coordinator/projects','POST',{name:document.getElementById('new-name').value});
    if (user !== (document.getElementById('user').value.trim() || 'default')) return;
    document.getElementById('project-dialog').close(); await listProjects(response.project.id); await selectProject(response.project.id);
  } finally { button.disabled = false; }
},'project-status');
document.querySelectorAll('[data-save]').forEach(button => button.onclick = safely(() => w.save(button.dataset.save),editorStatus(button.dataset.save)));
document.querySelectorAll('[data-discard]').forEach(button => button.onclick = () => w.editors[button.dataset.discard].discard());
document.querySelectorAll('[data-action]').forEach(button => {
  const action = button.dataset.action, destination = {generate_bpmn:'description-status',translate_bpmn:'physical-status',generate_properties:'properties-status',generate_eflint:'legal-status',validate_eflint:'eflint-status'}[action];
  button.onclick = safely(() => ['generate_bpmn','translate_bpmn'].includes(action) ? physicalAction(w,action) : normativeAction(w,action),destination);
});
document.querySelectorAll('[data-dialog]').forEach(button => button.onclick = safely(() => qualificationAction(w,button.dataset.dialog),'qualification-status'));
document.getElementById('answer').oninput = () => { captureQuestionAnswer(w); w.changed(); renderQualification(w); w.paintBusy(); };
document.getElementById('answer-back').onclick = () => navigateQuestions(w,-1);
document.getElementById('answer-next').onclick = () => navigateQuestions(w,1);
document.getElementById('answer-mode').onclick = () => navigateQuestions(w,'mode');
document.getElementById('answer-form').onsubmit = safely(async event => { event.preventDefault(); await qualificationAction(w,'answer'); },'qualification-status');
document.getElementById('accept-rules').onclick = safely(() => qualificationAction(w,'accept'),'qualification-status');
document.querySelectorAll('[data-model]').forEach(button => button.onclick = () => { w.model = button.dataset.model; renderPhysical(w); w.paintBusy(); });
document.getElementById('import-model').onclick = () => w.editors[w.model].file.click();
document.getElementById('download-model').onclick = () => w.editors[w.model].download();
document.getElementById('save-model').onclick = safely(() => w.save(w.model),'physical-status');
document.getElementById('discard-model').onclick = () => w.editors[w.model].discard();
document.getElementById('fit-model').onclick = () => fitModel(w);
// Expand the diagram over the whole window; the viewers follow their container's size.
function expandModel(on) {
  const stage = document.getElementById('model-stage'), button = document.getElementById('expand-model');
  stage.classList.toggle('expanded',on); button.setAttribute('aria-pressed',String(on));
  document.getElementById('collapse-model').hidden = !on;
  requestAnimationFrame(() => fitModel(w));
  (on ? document.getElementById(w.model === 'bpmn' ? 'bpmn-view' : 'net-view') : button).focus();
}
document.getElementById('expand-model').onclick = () => expandModel(!document.getElementById('model-stage').classList.contains('expanded'));
document.getElementById('collapse-model').onclick = () => expandModel(false);
document.addEventListener('keydown',event => {
  if (event.key === 'Escape' && document.getElementById('model-stage').classList.contains('expanded') && !document.querySelector('dialog[open],.menu[open]')) { event.preventDefault(); expandModel(false); }
});
document.getElementById('retry-model').onclick = () => renderModel(w,true);
document.getElementById('property-bound').oninput = () => { w.changed(); w.onRender(); };
document.getElementById('compliance-bound').oninput = () => w.changed();
document.getElementById('save-properties').onclick = safely(() => saveProperties(w),'properties-status');
document.getElementById('discard-properties').onclick = () => {
  const active = w.data.proposals.active_property;
  w.editors.ltl.discard(); w.editors.requirements.set(active?.inputs.requirements || w.editors.requirements.saved);
  document.getElementById('property-bound').value = active?.inputs.options.max_states ?? w.data.default_bound;
  w.changed(); w.onRender();
};
window.addEventListener('beforeunload',event => { if (w.pending.has(w.key)) { event.preventDefault(); event.returnValue = ''; } });
(async () => {
  try {
    let id = '';
    try { document.getElementById('user').value = localStorage.getItem('workbench-user') || 'you@example.com'; id = localStorage.getItem('workbench-project') || ''; } catch (_) {}
    await listProjects(id); if (document.getElementById('projects').value) await selectProject(id);
  } catch (error) { w.error(error); }
})();
