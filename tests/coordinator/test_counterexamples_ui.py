"""Browser exercise of the actual chat scripts with controlled advice responses."""
import copy
import json
from pathlib import Path
import re
import shutil
import subprocess

import pytest

from agents.coordinator.service import STATIC_DIR
from agents.eflint_verifier.traces import property_result
from tests.eflint_verifier._fake_service import NORMS
from tests.eflint_verifier.test_counterexamples import detailed_result, state


def test_counterexamples_in_chrome(tmp_path):
    chrome = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")
    if not chrome:
        pytest.skip("Chrome / Chromium is needed for this browser test")
    raw = detailed_result()["results"][0]
    native = raw["traces"][0]["normative"]["states"]
    native[0]["labels"].append({"operation": "trigger", "target": "also-register"})
    native[1]["labels"] = [{"operation": "trigger", "target": "clear"}]
    native.extend([state(2, [("trigger", "tail")]), state(3)])
    raw["traces"][0]["product"][-1] = [2, 2]
    prop = property_result(raw, {"normative": {"language": "eflint", "source": NORMS}}).model_dump(mode="json")
    prop["traces"][0]["physical"]["states"][0]["labels"][0]["target"] = '<img src=x onerror="window.pwned=true">'
    prop["traces"].append(copy.deepcopy(prop["traces"][0]))
    standalone = copy.deepcopy(prop)
    standalone.update(id="standalone", traces=[{
        "physical": {"states": [state(0)]}, "normative": None, "product": [],
        "replay_eflint": NORMS + '\n+recorded("standalone").\n'}])
    response = {"reply": "Counterexample found.", "intent": "verify_eflint",
        "project": {"id": "project-a", "name": "Counterexample example"}, "state": "VERIFICATION_FAILED",
        "agent_result": {"output": {"run_id": "run-a", "advice_available": True,
            "verdict": "failed", "properties": [prop, standalone]}}}
    document = (STATIC_DIR / "index.html").read_text()
    document = document.replace('<script src="/static/project-models.js"></script>',
        '<script>' + (STATIC_DIR / 'project-models.js').read_text() + '</script>')
    document = re.sub(r'<link[^>]+https://[^>]+>', '', document)
    document = re.sub(r'<script src="https://[^>]+></script>', '', document)
    document = document.replace('<link rel="stylesheet" href="/static/counterexamples.css" />',
                                '<style>' + (STATIC_DIR / 'counterexamples.css').read_text() + '</style>')
    mock = '''<script>
window.adviceCalls = [];
window.fetch = (path, options) => {
  if (path.includes('/advice?')) return new Promise(resolve => adviceCalls.push({resolve, selection: JSON.parse(options.body)}));
  return Promise.resolve({ok:true, json:async () => ({projects:[]})});
};
URL.createObjectURL = blob => {window.downloadBlob = blob; return 'blob:test';};
URL.revokeObjectURL = () => {};
HTMLAnchorElement.prototype.click = function() { window.downloadName = this.download; };
</script>'''
    document = document.replace('<script src="/static/counterexamples.js"></script>',
        mock + '<script>' + (STATIC_DIR / 'counterexamples.js').read_text() + '</script>')
    checks = r'''
const ensure = (value, message) => { if (!value) throw new Error(message); };
const tick = () => new Promise(resolve => setTimeout(resolve, 20));
const answer = (call, body) => call.resolve({ok:true, json:async () => body});
(async () => {
  handleResponse(RESPONSE, 'original-user');
  const panel = document.querySelector('.ce-panel');
  ensure(panel.querySelector('svg'), 'diagram must render before advice');
  ensure(panel.textContent.includes('No eFLINT step'), 'missing stutter');
  ensure(panel.textContent.includes('Together:'), 'missing simultaneous labels');
  ensure(panel.textContent.includes('eFLINT tail (unpaired)'), 'missing unpaired tail');
  ensure(panel.querySelectorAll('.ce-pair-label').length === 3, 'product boundaries');
  ensure(!panel.querySelector('details').open, 'details should start collapsed');
  ensure(!panel.querySelector('button').disabled, 'download must be ready before advice');
  ensure(adviceCalls.length === 1, 'advice must be automatic');
  ensure(!window.pwned && !panel.querySelector('img'), 'labels must be rendered as text');
  const violation = panel.querySelector('[aria-label="eFLINT state 1, violation"]');
  violation.dispatchEvent(new KeyboardEvent('keydown', {key:'Enter', bubbles:true}));
  ensure(panel.querySelector('details').open, 'keyboard state selection');
  ensure(panel.querySelector('details').textContent.includes('log("case")'), 'violation detail');
  const property = panel.querySelector('[aria-label="Counterexample property"]');
  const traces = panel.querySelector('[aria-label="Counterexample trace"]');
  ensure(traces.options.length === 2 && !traces.hidden, 'multiple traces selectable');
  property.value = '1'; property.dispatchEvent(new Event('change'));
  ensure(adviceCalls.length === 2, 'selected property gets its own advice');
  ensure(panel.querySelectorAll('.ce-state').length === 1, 'initial-state standalone diagram');
  answer(adviceCalls[1], {status:'available', explanation:'Standalone explanation.', suggestions:[], outdated:true});
  await tick();
  answer(adviceCalls[0], {status:'available', explanation:'Old advice.', suggestions:[]});
  await tick();
  ensure(panel.querySelector('.ce-advice').textContent.includes('Standalone explanation.'), 'late response must not replace selection');
  ensure(!panel.querySelector('.ce-advice').textContent.includes('Old advice.'), 'stale response race');
  ensure(panel.querySelector('.ce-status').textContent === 'Earlier inputs.', 'outdated badge');
  panel.querySelector('button').click();
  ensure(downloadName === 'counterexample-run-a-2-1.eflint', 'download identity');
  ensure(await downloadBlob.text() === RESPONSE.agent_result.output.properties[1].traces[0].replay_eflint, 'download content');
  property.value = '0'; property.dispatchEvent(new Event('change'));
  await tick();
  ensure(adviceCalls.length === 2, 'selection should reuse advice');
  traces.value = '1'; traces.dispatchEvent(new Event('change'));
  ensure(adviceCalls.length === 3 && adviceCalls[2].selection.trace_index === 1, 'trace selection');
  answer(adviceCalls[2], {status:'unavailable', message:'Advice unavailable.'});
  await tick();
  ensure(panel.querySelector('svg') && !panel.querySelector('button').disabled, 'advice failure must preserve evidence');
  const result = document.createElement('pre'); result.id = 'browser-result'; result.textContent = 'PASS'; document.body.appendChild(result);
})().catch(error => {
  const result = document.createElement('pre'); result.id = 'browser-result'; result.textContent = 'FAIL: ' + error.stack; document.body.appendChild(result);
});
'''
    checks = checks.replace('RESPONSE', json.dumps(response).replace('</', '<\\/'))
    document = document.replace('</body>', '<script>' + checks + '</script></body>')
    path = tmp_path / 'counterexamples.html'
    path.write_text(document)
    proc = subprocess.run([chrome, '--headless', '--no-sandbox', '--disable-dev-shm-usage',
        '--disable-gpu', '--disable-background-networking', '--no-proxy-server',
        f'--user-data-dir={tmp_path / "chrome"}', '--window-size=1280,1100',
        '--virtual-time-budget=1500', f'--screenshot={tmp_path / "counterexamples.png"}',
        '--dump-dom', path.as_uri()], text=True, capture_output=True, timeout=30)
    assert proc.returncode == 0, proc.stderr[-2000:]
    marker = re.search(r'<pre id="browser-result">(.*?)</pre>', proc.stdout, re.S)
    assert marker and marker.group(1) == 'PASS', marker.group(1) if marker else proc.stdout[-3000:]
