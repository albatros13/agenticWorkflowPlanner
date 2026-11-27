"""T2.5: one browser journey through the real FastAPI app.

The real workbench page and its modules are served by the real coordinator app on a local
server, and Chrome calls its real HTTP endpoints. Only the agents behind the coordinator are
deterministic: a scripted LLM provider and a verifier double. No HTTP response is mocked.
"""
import re
import socket
import threading
import time

import pytest
import uvicorn
from fastapi import FastAPI
from fastapi.responses import HTMLResponse

from agents.coordinator import handoff as H
from agents.coordinator import service
from tests.coordinator._chrome import run_page
from tests.eflint_property_author.test_properties import coordinator as property_coordinator

JOURNEY = r'''
const el=id=>document.getElementById(id);
const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
const shown=()=>' | results: '+(el('property-results')?.textContent||'').slice(0,200)+' | status: '+(el('properties-status')?.textContent||'');
async function until(check,label){for(let i=0;i<400;i++){try{if(await check())return;}catch(_){}await sleep(25);}throw new Error('timed out: '+label+shown());}
const input=(id,value)=>{el(id).value=value;el(id).dispatchEvent(new Event('input'));};
const idle=label=>until(()=>el('workspace').getAttribute('aria-busy')==='false',label);  // buttons ignore clicks while busy
const server=async()=>(await fetch('/coordinator/projects/p/workbench?user_id=u')).json();
(async()=>{
  await until(()=>document.title.startsWith('Test'),'the project opens from the real API');
  el('open-properties').click();
  await until(()=>el('properties-drawer').open,'properties drawer');
  input('source-requirements','Flag stays set');input('property-bound','0');
  document.querySelector('[data-action=generate_properties]').click();
  await until(()=>el('source-ltl').value.startsWith('Property'),'LTL from the scripted provider');
  await idle('generation finished');
  el('save-properties').click();
  await until(async()=>(await server()).artifacts.ltl.source===el('source-ltl').value,'reviewed LTL active on the server');
  await idle('saving finished');
  document.querySelector('[data-check=normative]').click();
  await until(()=>el('property-results').textContent.includes('Passed within bound'),'the check result');
  if(!(await server()).readiness.properties_current)throw new Error('server readiness was not updated');
  return 'PASS';
})().then(result=>result,error=>'FAIL: '+error.message).then(text=>{
  const marker=document.createElement('pre');marker.id='browser-result';marker.hidden=true;marker.textContent=text;document.body.append(marker);});
'''


def _free_port():
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        return probe.getsockname()[1]


@pytest.fixture
def served_workbench(tmp_path, monkeypatch):
    c, _, verifier, provider_calls = property_coordinator(tmp_path)
    monkeypatch.setattr(service, '_coordinator', c)
    page = (service.STATIC_DIR / 'workbench' / 'index.html').read_text(encoding='utf-8')
    page = re.sub(r'<link[^>]+https://[^>]+>', '', page)  # diagram libraries are not needed offline
    page = re.sub(r'<script src="https://[^>]+></script>', '', page)
    page = page.replace('<script src="/static/counterexamples.js"></script>',
                        "<script>localStorage.clear();localStorage.setItem('workbench-user','u');"
                        "localStorage.setItem('workbench-project','p');</script>\n"
                        '<script src="/static/counterexamples.js"></script>')
    assert "workbench-project','p'" in page
    page = page.replace('</body>', '<script>' + JOURNEY + '</script></body>')
    app = FastAPI()
    app.get('/journey')(lambda: HTMLResponse(page))
    app.mount('/', service.app)  # everything else is the real coordinator app
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=port, log_level='warning'))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(250):
        if server.started:
            break
        time.sleep(0.02)
    assert server.started, 'the local server did not start'
    yield f'http://127.0.0.1:{port}/journey', c, verifier, provider_calls
    server.should_exit = True
    thread.join(5)


def test_property_journey_through_the_real_app(served_workbench, chrome, tmp_path):
    url, c, verifier, provider_calls = served_workbench
    result = run_page(chrome, url, tmp_path, '1280,900')
    assert result == 'PASS', result or (tmp_path / 'browser-output.html').read_text()[-3000:]
    assert len(provider_calls) == 1  # one drafting call; acceptance and checking draft nothing
    checks = [r.payload['operation'] for r in verifier.calls if r.intent == 'verify_eflint']
    assert checks[-1] == 'model-check' and 'validate' in checks
    assert c.handoff.load('p', H.PROPERTIES_RESULT)
