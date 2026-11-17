"""Exercise the model import popup in Chrome using the real page and controlled HTTP replies."""
import re
import shutil
import subprocess

import pytest

from agents.coordinator.service import STATIC_DIR


def test_project_model_imports_in_chrome(tmp_path):
    chrome = shutil.which('google-chrome') or shutil.which('chromium') or shutil.which('chromium-browser')
    if not chrome:
        pytest.skip('Chrome / Chromium is needed for this browser test')
    document = (STATIC_DIR / 'index.html').read_text()
    document = re.sub(r'<link[^>]+https://[^>]+>', '', document)
    document = re.sub(r'<script src="https://[^>]+></script>', '', document)
    document = re.sub(r'<link rel="stylesheet" href="/static/([^"/]+)" />',
                      lambda m: '<style>' + (STATIC_DIR / m[1]).read_text() + '</style>', document)
    mock = r'''<script>
window.importCalls = [];
window.messageCalls = [];
const projects = {
  p: {id:'p', name:'Case registration', state:'VERIFIED', runs:[], artifacts:{eflint:null,petri_net:null,bpmn:null}},
  other: {id:'other', name:'Another project', state:'DESCRIPTION_DRAFTED', runs:[], artifacts:{}},
};
window.fetch = async (path, options) => {
  if (path === '/coordinator/message') { messageCalls.push(options); throw new Error('Import must not send chat'); }
  if (path.includes('/artifacts?')) return new Promise(resolve => importCalls.push({resolve, path, body:JSON.parse(options.body)}));
  const match = path.match(/\/projects\/([^?]+)\?/);
  return {ok:true, json:async () => match ? structuredClone(projects[match[1]]) : {projects:Object.values(projects)}};
};
function finishImport(index, success = true) {
  const call = importCalls[index];
  const pid = call.path.match(/\/projects\/([^/]+)/)[1];
  if (success) {
    projects[pid].artifacts[call.body.kind] = {eflint:'spec.eflint',petri_net:'model.pn',bpmn:'model.bpmn'}[call.body.kind];
    projects[pid].state = 'MODEL_IN_PROGRESS';
  }
  call.resolve({ok:success, json:async () => success ? {
    project:{id:pid,name:projects[pid].name},state:'MODEL_IN_PROGRESS',reply:'Model saved.',allowed_actions:[],intent:'import_artifact',
  } : {detail:'The model is not well-formed XML.'}});
}
</script>'''
    document = document.replace('<script src="/static/counterexamples.js"></script>',
        mock + '<script>' + (STATIC_DIR / 'counterexamples.js').read_text() + '</script>')
    document = document.replace('<script src="/static/project-models.js"></script>',
        '<script>' + (STATIC_DIR / 'project-models.js').read_text() + '</script>')
    checks = r'''
const ensure = (value, message) => { if (!value) throw new Error(message); };
const tick = () => new Promise(resolve => setTimeout(resolve, 30));
const button = kind => document.querySelector(`[data-import-model="${kind}"]`);
const source = document.getElementById('model-import-source');
const form = document.getElementById('model-import-form');
const dialog = document.getElementById('model-import-dialog');
const save = document.getElementById('model-import-save');
const paste = text => {source.value = text; source.dispatchEvent(new Event('input'));};
(async () => {
  ensure(button('eflint').disabled && button('bpmn').disabled, 'imports need a project');
  await selectProject('p'); await tick();
  const logSize = document.querySelectorAll('#log .msg').length;
  button('eflint').click();
  ensure(dialog.open && save.disabled, 'popup must open with empty source');
  ensure(document.activeElement === source, 'paste field receives focus');
  paste('Event register Holds when True.');
  form.requestSubmit(); form.requestSubmit();
  ensure(importCalls.length === 1 && save.disabled, 'one direct request while saving');
  ensure(importCalls[0].body.kind === 'eflint' && importCalls[0].body.source === source.value, 'raw source sent');
  ensure(importCalls[0].path.endsWith('user_id=you%40example.com'), 'owner attached');
  finishImport(0); await tick();
  ensure(!dialog.open && button('eflint').textContent === 'Replace eFLINT', 'saved status updates');
  ensure(document.querySelector('[data-model-status="eflint"]').textContent === 'spec.eflint', 'saved filename visible');
  ensure(document.querySelectorAll('#log .msg').length === logSize && messageCalls.length === 0, 'import never adds chat');

  button('bpmn').click(); paste('<broken>'); form.requestSubmit();
  finishImport(1, false); await tick();
  ensure(dialog.open && source.value === '<broken>', 'error preserves pasted content');
  ensure(!document.getElementById('model-import-error').hidden && !save.disabled, 'error visible and retry enabled');
  document.getElementById('model-import-cancel').click(); await tick();
  ensure(!dialog.open, 'cancel closes form');

  button('petri_net').click();
  const upload = document.getElementById('model-import-file');
  ensure(upload.accept.includes('.pnml') && upload.accept.includes('.pn'), 'both net formats offered');
  const net = 'place ready = 1\nplace done\ntransition finish: ready -> done\n';
  const transfer = new DataTransfer();
  transfer.items.add(new File([net], 'case.pn', {type:'text/plain'}));
  const readText = File.prototype.text;
  let fileRead;
  File.prototype.text = function() { fileRead = readText.call(this); return fileRead; };
  upload.files = transfer.files; upload.dispatchEvent(new Event('change'));
  await fileRead; await tick();
  File.prototype.text = readText;
  ensure(source.value === net && !save.disabled, 'uploaded file can be reviewed and saved');
  form.requestSubmit();
  ensure(importCalls[2].body.source === net && importCalls[2].body.kind === 'petri_net', 'file contents posted');
  finishImport(2); await tick();
  ensure(button('petri_net').textContent === 'Replace Petri net', 'uploaded net saved');

  button('eflint').click(); paste('Event updated Holds when True.'); form.requestSubmit();
  await selectProject('other'); await tick();
  ensure(!dialog.open, 'switching project closes the import form');
  finishImport(3); await tick();
  ensure(activeProjectId === 'other' && button('eflint').textContent === 'Add eFLINT', 'late save cannot change selected project');
  ensure(messageCalls.length === 0, 'no conversation request');

  await selectProject('p'); await tick(); button('bpmn').click();
  ensure(source.value === '', 'new form has no previous content');
  paste('<?xml version="1.0"?>\n<definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL">\n  <process id="case-registration">\n    <startEvent id="start" />\n    <task id="register" name="Register case" />\n    <endEvent id="end" />\n  </process>\n</definitions>');
  ensure(document.getElementById('model-import-note').textContent.includes('clears the current Petri net'), 'BPMN dependency explained');
  const result = document.createElement('pre'); result.id = 'browser-result'; result.textContent = 'PASS'; document.body.appendChild(result);
})().catch(error => {
  const result = document.createElement('pre'); result.id = 'browser-result'; result.textContent = 'FAIL: ' + error.stack; document.body.appendChild(result);
});
'''
    document = document.replace('</body>', '<script>' + checks + '</script></body>')
    path = tmp_path / 'project-models.html'
    path.write_text(document)
    proc = subprocess.run([chrome, '--headless', '--no-sandbox', '--disable-dev-shm-usage',
        '--disable-gpu', '--disable-background-networking', '--no-proxy-server',
        f'--user-data-dir={tmp_path / "chrome"}', '--window-size=1280,1100',
        '--virtual-time-budget=2500', f'--screenshot={tmp_path / "project-models.png"}',
        '--dump-dom', path.as_uri()], text=True, capture_output=True, timeout=30)
    assert proc.returncode == 0, proc.stderr[-2000:]
    marker = re.search(r'<pre id="browser-result">(.*?)</pre>', proc.stdout, re.S)
    assert marker and marker[1] == 'PASS', marker[1] if marker else proc.stdout[-3000:]
