import {request, projectPath, node, details, status} from './api.js';
import {propertiesNeedSaving} from './normative.js';
const verificationKinds = mode => mode === 'normative' ? ['eflint','ltl'] : ['eflint','petri_net','qualification'];
export function renderVerification(w, mode, destination) {
  if (!w.data) return;
  const normative = mode === 'normative', host = destination.querySelector('[data-verification-inputs]'); host.replaceChildren();
  const table = node('table'), header = node('tr'); header.append(node('th','Saved input'),node('th','Version')); table.append(header);
  for (const kind of verificationKinds(mode)) { const a = w.data.artifacts[kind], row = node('tr'); row.append(node('td',a.filename),node('td',a.source ? a.revision : 'Missing')); table.append(row); }
  host.append(table);
  const p = w.data.proposals.active_property;
  if (normative) host.append(node('p',`Saved bound: ${p ? p.inputs.options.max_states : 'no active properties'} additional transitions`));
  const dirty = (normative ? ['eflint','ltl'] : ['eflint','petri_net','description','legal_text']).some(kind => w.editors[kind].dirty);
  const ready = (normative ? w.data.readiness.normative_verification && !propertiesNeedSaving(w) : w.data.readiness.compliance_verification) && !dirty;
  destination.querySelector('[data-verification-readiness]').textContent = ready ? 'Ready · results apply within the bound.' : dirty ? 'Save or discard the changed inputs first.' : normative ? 'Save current eFLINT and properties first.' : 'Save eFLINT, a Petri net, and accept current rules first.';
  const check = destination.querySelector('[data-check]'); check.dataset.unavailable = String(!ready);
  const record = w.verification?.[mode];
  if (record) {
    const stale = record.outdated || Object.entries(record.revisions).some(([kind,value]) => w.data.revisions[kind] !== value);
    const badge = destination.querySelector('[data-result-state]');
    if (badge) { badge.textContent = stale ? 'Outdated · earlier inputs' : 'Saved result'; badge.className = 'status ' + (stale ? 'warn' : ''); }
  }
}
export async function history(w, mode, destination) {
  if (!w.id) return;
  const epoch = w.epoch, sequence = (destination.historySequence || 0) + 1; destination.historySequence = sequence;
  const data = await request(w.user, projectPath(w.id) + '/verification');
  if (epoch !== w.epoch || sequence !== destination.historySequence) return;
  const host = destination.querySelector('[data-run-list]'); host.replaceChildren();
  const runs = data.runs.filter(run => run.mode === mode);
  if (!runs.length) host.append(node('p','No saved checks yet.','empty'));
  for (const run of runs) {
    const button = node('button',`${run.verdict || 'inconclusive'}${run.outdated ? ' · outdated' : ''}`, 'run');
    button.append(node('small',run.run_id),node('small',run.created_at ? new Date(run.created_at).toLocaleString() : 'Earlier check'));
    button.onclick = async () => {
      const selection = (destination.selection || 0) + 1; destination.selection = selection;
      try {
        const data = await request(w.user, projectPath(w.id) + '/verification/' + encodeURIComponent(run.run_id));
        if (epoch !== w.epoch || selection !== destination.selection) return;
        showResult(w,data.agent_result,mode,destination,w.expected(verificationKinds(mode)),run.outdated); w.showVerificationView(mode,'results');
      } catch (error) { if (epoch === w.epoch) w.error(error,mode === 'normative' ? 'properties-status' : 'compliance-status'); }
    }; host.append(button);
  }
  const record = w.verification?.[mode];
  if (record) {
    const run = runs.find(run => run.run_id === record.runId); if (run?.outdated) record.outdated = true;
    renderVerification(w,mode,destination);
  }
}
export function showResult(w, result, mode, destination, revisions = {}, outdated = false) {
  const host = destination.querySelector('[data-verification-result]'); host.replaceChildren();
  if (!result) { host.append(node('p','The check did not run. Review the operation status.')); return; }
  const out = result.output || {}, counterexample = out.properties?.some(p => p.outcome === 'counterexample');
  const state = result.status === 'failed' ? 'Execution error' : out.verdict === 'passed' ? 'Passed within bound' : counterexample ? 'Counterexample' : 'Inconclusive';
  const badge = status('Saved result'); badge.dataset.resultState = '';
  host.append(node('h3',state),badge,node('p',result.error || out.summary || 'No summary returned.'));
  host.append(details('Checked inputs and search options', {run:out.run_id, model_fingerprint:out.model_fingerprint, bound:out.property_bound, inputs:out.checked_inputs || out.analysis || out.ltl, options:out.checked_options}));
  host.append(details('Full verification result', out));
  const advice = node('button','Show counterexample advice'); advice.hidden = !out.advice_available;
  const diagram = node('div'); host.append(advice,diagram);
  const context = {projectId:w.id,userId:w.user};
  window.Counterexamples.render(diagram,{...out,advice_available:false},context);
  advice.onclick = () => { diagram.replaceChildren(); window.Counterexamples.render(diagram,out,context); advice.hidden = true; };
  w.verification ||= {}; w.verification[mode] = {runId:out.run_id,revisions,outdated:outdated || out.outdated};
  renderVerification(w,mode,destination);
}
export async function check(w, mode, destination) {
  const normative = mode === 'normative';
  w.requireSaved(normative ? ['eflint','ltl'] : ['eflint','petri_net','description','legal_text']);
  if (normative && propertiesNeedSaving(w)) throw new Error('Save the changed properties and bound before checking.');
  const input = document.getElementById('compliance-bound');
  if (!normative && (!input.checkValidity() || input.value === '')) throw new Error('Enter a nonnegative whole-number search bound.');
  const revisions = w.expected(verificationKinds(mode));
  w.showVerificationView(mode,'results');
  await w.task(normative ? 'Checking properties' : 'Checking compliance', () => w.apiAction(normative ? 'check_properties' : 'check_compliance', normative ? {} : {max_states:Number(input.value)}, verificationKinds(mode)), async response => {
    // A newer explicit history selection owns the result pane until this check finishes.
    destination.selection = (destination.selection || 0) + 1;
    showResult(w,response.agent_result,mode,destination,revisions); await history(w,mode,destination);
  }, normative ? 'properties-status' : 'compliance-status');
}
