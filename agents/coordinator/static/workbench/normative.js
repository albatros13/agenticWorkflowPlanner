import {details, node, status} from './api.js';
export function propertiesNeedSaving(w) {
  const active = w.data?.proposals.active_property;
  return !active || active.outdated || !w.data.readiness.properties_current || w.editors.ltl.value !== active.ltl ||
    (w.editors.requirements.value || 'Manually supplied LTL') !== active.inputs.requirements ||
    document.getElementById('property-bound').value === '' || Number(document.getElementById('property-bound').value) !== active.inputs.options.max_states;
}
export function renderNormative(w) {
  if (!w.data) return;
  const out = w.data.generated.eflint, host = document.getElementById('eflint-diagnostics'); host.replaceChildren();
  if (out) {
    host.append(status(out.activated ? 'Generated specification activated' : 'Generated draft · not activated', out.activated ? 'good' : 'warn'));
    if (out.diagnostics || out.error) host.append(details('Generation diagnostics', out.diagnostics || out.error));
    if (out.source && !out.activated) {
      const load = node('button', 'Load generated draft'); load.onclick = () => { try { w.requireSaved(['eflint']); w.editors.eflint.set(out.source); } catch (e) { w.error(e,'eflint-status'); } }; host.append(load);
    }
  }
  if (w.validation?.key === w.key && w.validation.version === w.editors.eflint.version) {
    const out = w.validation.output; host.append(status(out?.status === 'succeeded' ? 'Validation passed' : 'Validation failed'),details('Validation diagnostics',out));
  }
  const changed = propertiesNeedSaving(w), hasSource = !!w.editors.ltl.value.trim();
  document.getElementById('save-properties').hidden = !changed || !hasSource;
  document.getElementById('discard-properties').hidden = !(w.editors.ltl.dirty || w.editors.requirements.dirty || (w.data.proposals.active_property && changed));
  const generate = document.querySelector('[data-action=generate_properties]');
  generate.dataset.unavailable = String(!w.editors.requirements.value.trim() || !w.data.readiness.normative_model);
  const p = !changed ? w.data.proposals.active_property : w.data.proposals.property || w.data.proposals.active_property, review = document.getElementById('property-review'); review.replaceChildren();
  if (!p) { review.append(node('p', 'Add requirements or import an LTL document.', 'empty')); return; }
  const edited = w.editors.ltl.value !== p.ltl;
  review.append(status(p.outdated ? 'Outdated specification · save to validate' : edited ? 'Edited · save to validate' : p.validation.valid ? 'Compilation passed' : 'Validation failed', p.outdated || edited ? 'warn' : p.validation.valid ? 'good' : 'bad'));
  review.append(node('p', 'Original requirement: ' + p.inputs.requirements));
  review.append(details('Provenance & input versions', {proposal:p.id, provenance:p.provenance_id, source:p.source_kind, inputs:p.inputs}));
  if (p.draft) review.append(details(edited ? 'Original interpretation before edits' : 'Interpretations, assumptions and questions', p.draft));
  review.append(details('Compilation diagnostics', p.validation));
}
function bound() {
  const input = document.getElementById('property-bound');
  if (!input.checkValidity() || input.value === '') throw new Error('Enter a nonnegative whole-number search bound.');
  return Number(input.value);
}
export async function normativeAction(w, action) {
  const editor = w.editors[action === 'generate_properties' ? 'ltl' : 'eflint'], version = editor.version;
  if (action === 'generate_eflint') w.requireSaved(['legal_text','eflint']);
  if (action === 'generate_properties') w.requireSaved(['eflint','ltl']);
  const requirementsVersion = w.editors.requirements.version, requirements = w.editors.requirements.value;
  const normativeVersion = w.editors.eflint.version, requestedBound = document.getElementById('property-bound').value;
  let fields = {}, revisions = ['eflint'];
  if (action === 'generate_eflint') revisions.push('legal_text','description');
  if (action === 'validate_eflint') fields = {source:w.editors.eflint.value};
  if (action === 'generate_properties') fields = {requirements,options:{max_states:bound()}};
  const destination = action === 'generate_properties' ? 'properties-status' : action === 'generate_eflint' ? 'legal-status' : 'eflint-status';
  const labels = {generate_properties:'Generating LTL',generate_eflint:'Generating eFLINT',validate_eflint:'Validating eFLINT'};
  await w.task(labels[action], () => w.apiAction(action, fields, revisions), response => {
    const out = response.agent_result?.output;
    if (action === 'validate_eflint' && editor.version === version) w.validation = {key:w.key, version, output:out};
    if (action === 'generate_properties' && out?.ltl && editor.version === version && w.editors.requirements.version === requirementsVersion && w.editors.eflint.version === normativeVersion && document.getElementById('property-bound').value === requestedBound) editor.set(out.ltl);
    if (action === 'generate_eflint' && out?.files?.['spec.eflint'] && !out.activated && editor.version === version) editor.set(out.files['spec.eflint']);
    w.changed();
  }, destination);
}
export async function saveProperties(w) {
  w.requireSaved(['eflint']);
  const epoch = w.epoch, source = w.editors.ltl.value, version = w.editors.ltl.version, normativeVersion = w.editors.eflint.version, requirementsVersion = w.editors.requirements.version;
  const options = {max_states:bound()}, requirements = w.editors.requirements.value || 'Manually supplied LTL';
  await w.task('Saving properties', async () => {
    let p = w.data.proposals.property || w.data.proposals.active_property;
    if (!p || p.outdated || !p.validation.valid || p.ltl !== source || p.inputs.options.max_states !== options.max_states || p.inputs.requirements !== requirements) {
      const response = await w.apiAction('prepare_properties', {source, requirements, options, proposal_id:p?.id || null}, ['eflint','ltl']);
      if (response.agent_result?.status !== 'succeeded') return response;
      p = response.agent_result.output;
    }
    if (epoch !== w.epoch) return;
    if (w.editors.ltl.version !== version || w.editors.eflint.version !== normativeVersion || w.editors.requirements.version !== requirementsVersion || bound() !== options.max_states) throw new Error('Inputs changed during validation. Review the current draft and save again.');
    if (!p.validation.valid) throw new Error('LTL did not compile: ' + (p.validation.error || 'Review the compilation diagnostics.'));
    return w.apiAction('activate_properties', {proposal_id:p.id}, ['eflint','ltl']);
  }, async () => { w.changed(); await w.persistDrafts(); }, 'properties-status');
}
