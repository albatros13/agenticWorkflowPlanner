import {details, node, status} from './api.js';
import {renderModel} from './viewers.js';
export function renderPhysical(w) {
  if (!w.data) return;
  const editor = w.editors[w.model], artifact = w.data.artifacts[w.model];
  const badge = document.getElementById('model-state'); badge.textContent = editor.stale ? 'Outdated base · draft kept' : editor.dirty ? 'Draft preview · not active' : artifact.source ? 'Active model' : 'No model';
  badge.className = 'editor-status ' + (editor.stale ? 'stale' : editor.dirty ? 'dirty' : '');
  document.getElementById('save-model').hidden = !editor.dirty;
  document.getElementById('discard-model').hidden = !editor.dirty;
  document.querySelectorAll('[data-model]').forEach(button => button.setAttribute('aria-pressed',String(button.dataset.model === w.model)));
  document.getElementById('bpmn-view').hidden = w.model !== 'bpmn'; document.getElementById('net-view').hidden = w.model !== 'petri_net';
  const translate = document.querySelector('[data-action=translate_bpmn]'); translate.dataset.unavailable = String(!w.data.artifacts.bpmn.source);
  const host = document.getElementById('model-diagnostics'), out = w.data.generated[w.model]; host.replaceChildren(details('Saved model',artifact.source ? {filename:artifact.filename,origin:artifact.origin,revision:artifact.revision} : 'No active model.'));
  if (out) {
    host.append(status(out.activated ? 'Generated model activated' : 'Generated draft not activated',out.activated ? 'good' : 'warn'),details('Generation findings',out.diagnostics || out.error || 'No findings returned.'));
    if (out.source && !out.activated && out.source !== editor.value) {
      const load = node('button','Load generated draft'); load.onclick = () => { try { w.requireSaved([w.model]); editor.set(out.source); } catch (e) { w.error(e,'physical-status'); } }; host.append(load);
    }
  }
  if (w.tab === 'physical') renderModel(w);
}
export async function physicalAction(w, action) {
  const relevant = action === 'generate_bpmn' ? ['description','bpmn','petri_net'] : ['bpmn','petri_net'];
  w.requireSaved(relevant);
  const kind = action === 'generate_bpmn' ? 'bpmn' : 'petri_net', editor = w.editors[kind], version = editor.version, selected = w.model;
  return w.task(action === 'generate_bpmn' ? 'Generating BPMN' : 'Translating BPMN', () => w.apiAction(action, {}, relevant), response => {
    const out = response.agent_result?.output, source = kind === 'bpmn' ? out?.bpmn_xml : out?.pnml;
    if (source && !out.activated && editor.version === version) editor.set(source);
    if (source && w.model === selected) w.model = kind;
    w.changed();
  }, action === 'generate_bpmn' ? 'description-status' : 'physical-status');
}
