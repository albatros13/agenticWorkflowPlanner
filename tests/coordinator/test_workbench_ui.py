"""Exercise the actual workbench modules in Chrome with controlled API responses."""
import json
import re
import shutil

import pytest

from agents.coordinator.service import STATIC_DIR
from tests.coordinator._chrome import run_page
from tests.eflint_property_author.test_properties import coordinator
from tests.eflint_verifier.test_counterexamples import detailed_result
from agents.eflint_verifier.traces import property_result
from tests.eflint_verifier._fake_service import NORMS


@pytest.mark.parametrize('viewport', ['1280,720', '1366,768', '1920,1080', '390,844'])
def test_three_tab_workbench_in_chrome(tmp_path, viewport):
    chrome = shutil.which('google-chrome') or shutil.which('chromium')
    if not chrome:
        pytest.skip('Chrome is required')
    c, *_ = coordinator(tmp_path)
    initial = c.workbench('u', 'p')
    initial['drafts']['bpmn'] = {'source': '<definitions id="preserved"/>', 'base_revision': 'absent'}
    trace = property_result(detailed_result()['results'][0], {'normative': {'language': 'eflint', 'source': NORMS}}).model_dump(mode='json')
    doc = (STATIC_DIR/'workbench/index.html').read_text()
    doc = re.sub(r'<link[^>]+https://[^>]+>', '', doc)
    doc = re.sub(r'<script src="https://[^>]+></script>', '', doc)
    doc = re.sub(r'<link rel="stylesheet" href="/static/([^\"]+)"[^>]*>', lambda m: '<style>'+(STATIC_DIR/m[1]).read_text()+'</style>', doc)
    modules = ['api', 'state', 'editors', 'normative', 'viewers', 'physical', 'questions', 'qualification', 'verification', 'app']
    script = '\n'.join(re.sub(r'^import .*?;\n', '', (STATIC_DIR/f'workbench/{m}.js').read_text(), flags=re.M).replace('export ', '') for m in modules)
    mock = r'''
if(!sessionStorage.getItem('workbench-reload')) { localStorage.clear(); localStorage.setItem('workbench-user','u'); localStorage.setItem('workbench-project','p'); }
window.calls=[]; window.pendingGeneration=null; window.netPreviews=0; window.bpmnImports=0; window.resizes=0;
window.pendingNet=null; window.pendingPreparation=null; window.delayPreparation=false;
const projects=JSON.parse(sessionStorage.getItem('workbench-backend')||'null')||{p:INITIAL,q:structuredClone(INITIAL)};
projects.q.project.id='q'; projects.q.project.name='Second project'; projects.q.project.legal_text='Second legal text';
const refs=()=>Object.values(projects).map(d=>({id:d.project.id,name:d.project.name,state:d.project.state}));
const reply=data=>({ok:true,json:async()=>structuredClone(data)});
const runs=[];let seq=0;
function saveArtifact(d,kind,source){d.artifacts[kind].source=source;d.artifacts[kind].revision='r'+(++seq);d.revisions[kind]=d.artifacts[kind].revision;}
function proposal(body,manual=false){return{id:'proposal'+(++seq),source_kind:manual?'manual':'generated',ltl:manual?body.source:'Property always Where (Globally (Holds flag("set"))).\n',inputs:{requirements:body.requirements,options:body.options},validation:{valid:true,error:null},draft:{properties:[],questions:[]},outdated:false};}
const structured=JSON.stringify({reply:'**Review** the `mapping`.\n\n- First point\n- Second *point*\n\n```qr\na -> b\n```\n<img src=x onerror="window.injected=true">',question:'Which step is intended?',review:'The proposed interpretation.',draft:{private:'NOT CONVERSATION CONTENT'}});
function conversation(d){
 d.project.qualification_conversation={status:'active',revision_id:'c'+(++seq),proposal_id:null};d.revisions.conversation=d.project.qualification_conversation.revision_id;
 d.conversation={phase:'questioning',outdated:false,transcript:Array.from({length:75},(_,i)=>({role:i%2?'user':'assistant',content:i===0?structured:'Legacy paragraph '+i+'\n\nMore **context**.'})),proposal:null};
}
window.fetch=async(url,options={})=>{
 const path=url.split('?')[0],body=options.body?JSON.parse(options.body):{};calls.push({path,body,method:options.method||'GET'});
 if(path==='/coordinator/projects')return reply({projects:refs()});
 const pid=path.split('/')[3],d=projects[pid];
 if(path.endsWith('/workbench')){
  if(options.method==='PATCH'){if(body.drafts)d.drafts=body.drafts;for(const k of ['legal_text','description'])if(body[k]!==undefined){d.project[k]=body[k];d.revisions[k]='r'+(++seq);}d.draft_revision='d'+(++seq);}
  return reply(d);
 }
 if(path.endsWith('/artifacts')){saveArtifact(d,body.kind,body.source);if(body.kind==='petri_net'){d.readiness.physical_model=true;d.readiness.qualification=true;}return reply({reply:'Saved.'});}
 if(path.endsWith('/verification'))return reply({runs:runs.map(r=>({run_id:r.run_id,mode:r.mode,verdict:'failed',outdated:r.outdated}))});
 if(path.includes('/verification/'))return reply({agent_result:{status:'succeeded',output:runs.find(r=>r.run_id===path.split('/').pop())}});
 if(path.endsWith('/petri-net-preview')){
  netPreviews++;if(body.source.includes('delayed'))return new Promise(resolve=>{pendingNet=()=>resolve(reply({dot:'digraph delayed {}',summary:{places:9,transitions:9}}));});
  if(body.source.includes('broken'))return{ok:false,status:503,json:async()=>({detail:'Preview service unavailable.'})};
  return reply({dot:'digraph {}',summary:{places:2,transitions:1}});
 }
 if(path.endsWith('/advice'))return reply({status:'unavailable',message:'Advice unavailable.'});
 if(path.endsWith('/actions')){
  if(body.action==='generate_bpmn'){saveArtifact(d,'bpmn','<definitions id="generated"/>');return reply({agent_result:{status:'succeeded',output:{activated:true,bpmn_xml:d.artifacts.bpmn.source}}});}
  if(body.action==='translate_bpmn'){saveArtifact(d,'petri_net','<pnml translated/>');return reply({agent_result:{status:'succeeded',output:{activated:true,pnml:d.artifacts.petri_net.source}}});}
  if(body.action==='generate_eflint')return new Promise(resolve=>{pendingGeneration=()=>{saveArtifact(d,'eflint','Fact generated.');resolve(reply({reply:'A VERY LONG AGENT REPLY',agent_result:{status:'succeeded',output:{activated:true,files:{'spec.eflint':'Fact generated.'}}}}));};});
  if(body.action==='generate_properties'||body.action==='prepare_properties'){
   const p=proposal(body,body.action==='prepare_properties');d.proposals.property=p;d.project.latest_property_proposal=p.id;
   if(delayPreparation)return new Promise(resolve=>{pendingPreparation=()=>resolve(reply({agent_result:{status:'succeeded',output:p}}));});
   return reply({reply:'Review the draft.',agent_result:{status:'succeeded',output:p}});
  }
  if(body.action==='activate_properties'){const p=d.proposals.property;saveArtifact(d,'ltl',p.ltl);d.proposals.active_property=p;d.readiness.normative_verification=true;d.readiness.properties_current=true;return reply({reply:'Saved.',agent_result:{status:'succeeded',output:p}});}
  if(['check_properties','check_compliance'].includes(body.action)){
   const out={run_id:'run'+(++seq),mode:body.action==='check_properties'?'normative':'compliance',verdict:'failed',properties:[TRACE],advice_available:true,summary:'Long result\n'.repeat(500)};runs.push(out);
   return reply({reply:'Counterexample found.',agent_result:{status:'succeeded',output:out}});
  }
  if(body.action==='validate_eflint')return{ok:false,status:503,json:async()=>({detail:'Verifier service unavailable.'})};
  if(body.action==='qualification'){
   if(['start','restart'].includes(body.command))conversation(d);
   const ref=d.project.qualification_conversation;
   if(body.command==='pause')ref.status='paused';if(body.command==='resume')ref.status='active';if(body.command==='cancel')ref.status='cancelled';
   if(body.command==='answer'){
    d.conversation.transcript.push({role:'user',content:body.message},{role:'assistant',content:structured});
    d.conversation.phase='review';ref.proposal_id='qr1';
    d.conversation.proposal={id:'qr1',rules_qr:'rule -> norm\n'.repeat(150),validation:{valid:true},draft:{rules:[],coverage:[]},renamed:{}};
   }
   if(body.command==='accept'){ref.status='completed';saveArtifact(d,'qualification',d.conversation.proposal.rules_qr);d.readiness.qualification_current=true;d.readiness.compliance_verification=true;}
   return reply({reply:structured,needs_input:true,agent_result:{status:'succeeded',output:d.conversation}});
  }
  return reply({reply:'Done.'});
 }
 throw new Error('Unexpected request: '+url);
};
window.BpmnJS=class{
 constructor(options){this.container=options.container;this.canvas={zoom(value){window.zoomValue=value;},resized(){resizes++;}};}
 async importXML(source){bpmnImports++;if(source.includes('invalid'))throw new Error('Invalid BPMN');this.container.innerHTML='<svg role="img" aria-label="BPMN preview"></svg>';window.previewedBpmn=source;}
 get(){return this.canvas;}destroy(){}
};
window.Viz={instance:async()=>({renderSVGElement(){const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');svg.setAttribute('viewBox','0 0 800 600');return svg;}})};
'''.replace('INITIAL', json.dumps(initial)).replace('TRACE', json.dumps(trace))
    doc = doc.replace('<script src="/static/counterexamples.js"></script>', '<script>'+mock+'\n'+(STATIC_DIR/'counterexamples.js').read_text()+'</script>')
    doc = doc.replace('<script type="module" src="/static/workbench/app.js"></script>', '<script>'+script+'</script>')
    checks = r'''
const ensure=(value,msg)=>{if(!value)throw new Error(msg);};
const tick=()=>new Promise(resolve=>setTimeout(resolve,30));
const pressKey=key=>new Promise(resolve=>{window.keyRequest=key;window.keyResolve=resolve;});
const capture=name=>new Promise(resolve=>{window.captureRequest=name;window.captureResolve=resolve;});
const el=id=>document.getElementById(id);
const input=(id,value)=>{el(id).value=value;el(id).dispatchEvent(new Event('input'));};
const click=async selector=>{document.querySelector(selector).click();await tick();await tick();};
const fits=label=>{ensure(document.documentElement.scrollHeight<=innerHeight,label+' document height');ensure(document.documentElement.scrollWidth<=innerWidth,label+' document width');for(const dialog of document.querySelectorAll('dialog[open]'))ensure(dialog.scrollHeight<=dialog.clientHeight+1,label+' dialog overflow');};
const upload=async(kind,source,name)=>{const transfer=new DataTransfer();transfer.items.add(new File([source],name,{type:'text/plain'}));w.editors[kind].file.files=transfer.files;await w.editors[kind].file.onchange();await tick();};
const switchProject=async id=>{el('projects').value=id;el('projects').dispatchEvent(new Event('change'));await tick();await tick();};
(async()=>{
 await tick();await tick();
 if(sessionStorage.getItem('workbench-reload')){
  ensure(w.editors.eflint.value==='Fact edited-after-refresh.'&&w.editors.eflint.stale,'edited outdated draft survives actual reload');
  ensure(w.editors.bpmn.value==='<definitions reload-draft/>'&&w.editors.bpmn.dirty,'physical data buffer survives actual reload');
  ensure(el('answer').value==='Unsent correction','answer survives reload');ensure(el('property-bound').value==='2','bound survives reload');
  const marker=document.createElement('pre');marker.id='browser-result';marker.hidden=true;marker.textContent='PASS';document.body.append(marker);return;
 }
 ensure(w.data.project.name==='Test','existing project opens');ensure(document.querySelectorAll('[role=tab]').length===3,'three tabs');
 ensure(!el('notice')&&!el('tab-verification')&&!el('preview-bpmn')&&!el('preview-net')&&!el('add-property')&&!el('go-verification')&&!document.querySelector('[name=mode]')&&!document.querySelector('[data-action=prepare_properties]'),'redundant controls removed');
 ensure(!el('source-bpmn')&&!el('source-petri_net'),'physical source editors absent');
 fits('normative');await capture('normative');
 input('source-legal_text','A saved legal requirement.');ensure(!document.querySelector('[data-save=legal_text]').hidden,'save appears for changes');
 await click('[data-save=legal_text]');ensure(projects.p.project.legal_text==='A saved legal requirement.','source text saved');ensure(document.querySelector('[data-save=legal_text]').hidden,'save hides when clean');ensure(!calls.some(c=>c.path.endsWith('/actions')),'save invokes no agent');
 if(innerWidth<=760){await click('[data-panes=normative-panes] [data-pane="1"]');ensure(getComputedStyle(el('legal-editor').closest('.panel')).display==='none','narrow normative panes switch');}
 input('source-eflint','Fact my-draft.');await click('#tab-physical');
 ensure(window.previewedBpmn==='<definitions id="preserved"/>','legacy BPMN draft auto previews');ensure(!el('save-model').hidden,'legacy draft activation visible');
 const imports=bpmnImports;window.zoomValue=2;await click('#tab-normative');await click('#tab-physical');ensure(bpmnImports===imports&&zoomValue===2,'unchanged model keeps zoom');
 const oldResize=resizes;el('bpmn-view').style.width='80%';await new Promise(requestAnimationFrame);await new Promise(requestAnimationFrame);ensure(resizes>oldResize,'viewer resizes with container');el('bpmn-view').style.width='';
 await click('#discard-model');ensure(el('save-model').hidden,'discard returns to saved model');
 await upload('bpmn','<invalid/>','invalid.bpmn');ensure(el('bpmn-view').textContent.includes('Invalid BPMN'),'BPMN failure preserves buffer');await click('#discard-model');
 await upload('bpmn','<definitions id="imported"/>','case.bpmn');ensure(previewedBpmn.includes('imported'),'BPMN import automatically previews');await click('#save-model');ensure(projects.p.artifacts.bpmn.source.includes('imported'),'BPMN activates only on save');
 await click('#tab-normative');ensure(w.editors.eflint.value==='Fact my-draft.','tabs preserve draft');
 el('tab-normative').dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowRight',bubbles:true}));ensure(document.activeElement.id==='tab-physical'&&!el('physical').hidden,'keyboard tab navigation');await click('#tab-normative');
 await click('[data-action=generate_eflint]');ensure(!pendingGeneration&&el('legal-status').textContent.includes('Save or discard'),'dirty editor blocks generation locally');
 await click('#refresh');ensure(w.editors.eflint.value==='Fact my-draft.','refresh preserves draft');await click('[data-save=eflint]');
 await click('#open-properties');ensure(el('properties-drawer').open,'properties drawer opens');await pressKey('Tab');ensure(el('properties-drawer').contains(document.activeElement),'modal focus stays inside');
 input('source-requirements','The flag should always hold.');input('property-bound','0');await click('[data-action=generate_properties]');ensure(w.editors.ltl.value.startsWith('Property'),'generation loads LTL');ensure(!calls.some(c=>c.body.action==='check_properties'),'generation does not check');
 if(innerWidth<=760){await click('[data-panes=property-panes] [data-pane="1"]');ensure(getComputedStyle(el('requirements-editor').closest('.panel')).display==='none','narrow property panes switch');}
 input('source-ltl','// manual revision\nProperty edited Where True.\n');await click('#save-properties');
 ensure(calls.some(c=>c.body.action==='prepare_properties'&&c.body.options.max_states===0),'save validates with bound zero');ensure(projects.p.artifacts.ltl.source===w.editors.ltl.value,'reviewed LTL activates');ensure(!calls.some(c=>c.body.action==='check_properties'),'save does not check');ensure(el('save-properties').hidden,'saved properties hide Save');
 input('source-requirements','Different interpretation.');await click('[data-action=generate_properties]');await click('#discard-properties');ensure(!w.editors.requirements.dirty&&el('discard-properties').hidden&&el('save-properties').hidden,'discard returns to active requirements and properties');
 await click('[data-check=normative]');ensure(!el('property-results').hidden,'check switches to Results');ensure(el('property-results').textContent.includes('Counterexample'),'counterexample result');ensure(el('property-results').querySelector('svg'),'sequence diagram');
 const state=el('property-results').querySelector('.ce-state');state.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true}));ensure(el('property-results').querySelector('.ce-details').open,'keyboard state inspection');
 await click('#property-results [data-verification-result]>button');ensure(el('property-results').textContent.includes('Advice unavailable'),'optional advice remains available');
 ensure(el('property-results').querySelector('select')&&[...el('property-results').querySelectorAll('button')].some(b=>b.textContent==='Download eFLINT scenario'),'counterexample selector and download retained');
 fits('long properties result');await capture('properties');ensure(el('property-results').scrollHeight>el('property-results').clientHeight,'results scroll internally');
 await click('[data-property-view=history]');ensure(el('property-history').querySelectorAll('.run').length===1,'normative history');await click('#property-history .run');ensure(!el('property-results').hidden,'history opens result');
 await pressKey('Escape');ensure(!el('properties-drawer').open,'Escape closes drawer');ensure(document.activeElement.id==='open-properties','drawer restores focus');
 await click('#tab-physical');await click('[data-model=petri_net]');
 await upload('petri_net','<pnml><net id="n"/></pnml>','case.pnml');ensure(netPreviews===1&&el('net-view').querySelector('svg'),'automatic PNML preview');ensure(!projects.p.artifacts.petri_net.source,'import stays draft');
 const svg=el('net-view').querySelector('svg');svg.parentElement.dispatchEvent(new KeyboardEvent('keydown',{key:'+',bubbles:true}));const box=svg.getAttribute('viewBox');
 await click('[data-model=bpmn]');await click('[data-model=petri_net]');ensure(netPreviews===1&&el('net-view').querySelector('svg').getAttribute('viewBox')===box,'net switch preserves pan and zoom');
 await click('#save-model');ensure(projects.p.artifacts.petri_net.source.includes('pnml'),'PNML saves');
 await upload('petri_net','place p\ntransition t','case.pn');ensure(el('net-view').textContent.includes('Preview unavailable'),'textual PN fallback');ensure(!el('net-view').textContent.includes('place p'),'no source in diagram');await click('#discard-model');ensure(el('net-view').querySelector('svg'),'discard restores preview');
 await upload('petri_net','<pnml broken/>','broken.pnml');ensure(el('net-view').textContent.includes('unavailable'),'viewer failure local');await click('#discard-model');
 await upload('petri_net','<pnml delayed/>','delayed.pnml');await upload('petri_net','<pnml current/>','current.pnml');pendingNet();await tick();
 ensure(el('net-view').querySelector('svg').getAttribute('aria-label').includes('2 places'),'late diagram ignored');await click('#discard-model');
 await click('#open-description');input('source-description','Draft process description');await click('[data-close=description-drawer]');await click('#open-description');ensure(w.editors.description.value==='Draft process description','drawer preserves description');await click('[data-discard=description]');input('source-description','Saved process');await click('[data-save=description]');await click('[data-action=generate_bpmn]');await click('[data-close=description-drawer]');
 ensure(w.model==='bpmn'&&previewedBpmn.includes('generated'),'generation automatically displays changed BPMN');await click('[data-action=translate_bpmn]');ensure(w.model==='petri_net'&&el('net-view').querySelector('svg'),'translation displays generated net');
 await upload('petri_net','place p\ntransition t','case.pn');await click('#save-model');ensure(projects.p.artifacts.petri_net.source.startsWith('place p'),'textual model can activate for qualification');
 await click('#tab-qualification');ensure(!document.querySelector('[data-dialog=start]').hidden,'start before dialog');await click('[data-dialog=start]');
 ensure(document.querySelector('[data-dialog=start]').hidden&&!document.querySelector('[data-dialog=pause]').hidden,'active conversation controls');
 ensure(el('transcript').querySelector('strong')&&el('transcript').querySelector('ul')&&el('transcript').querySelector('code')&&el('transcript').querySelector('em'),'safe formatting');ensure(!el('transcript').querySelector('img')&&!window.injected,'HTML remains text');ensure(el('transcript').textContent.includes('Which step')&&!el('transcript').textContent.includes('NOT CONVERSATION CONTENT'),'structured fields only');ensure(el('transcript').textContent.includes('Legacy paragraph'),'legacy messages');
 ensure(!el('qualification-status').textContent.includes('Which step'),'reply only in conversation');
 const transcript=el('transcript');transcript.scrollTop=0;transcript.dispatchEvent(new Event('scroll'));await click('#refresh');ensure(transcript.scrollTop===0,'refresh preserves transcript position');
 fits('long conversation');ensure(transcript.scrollHeight>transcript.clientHeight,'conversation scrolls internally');
 await click('[data-dialog=pause]');ensure(!document.querySelector('[data-dialog=resume]').hidden&&document.querySelector('[data-dialog=pause]').hidden,'paused controls');await click('[data-dialog=resume]');
 transcript.scrollTop=transcript.scrollHeight;transcript.dispatchEvent(new Event('scroll'));input('answer','Map the approval.');el('answer-form').dispatchEvent(new Event('submit',{cancelable:true}));await tick();await tick();
 ensure(transcript.scrollHeight-transcript.scrollTop-transcript.clientHeight<70,'new messages follow near bottom');ensure(!el('accept-rules').hidden,'reviewable proposal acceptance');ensure(el('open-compliance').hidden,'compliance waits for acceptance');fits('long rules');await capture('qualification');
 await click('#accept-rules');ensure(el('accept-rules').hidden&&!el('open-compliance').hidden,'accepted rules expose compliance');
 await click('#open-compliance');input('compliance-bound','0');await click('[data-check=compliance]');ensure(calls.some(c=>c.body.action==='check_compliance'&&c.body.max_states===0),'compliance bound zero');ensure(el('compliance-results').textContent.includes('Counterexample'),'integrated compliance result');fits('compliance result');await capture('compliance');
 await click('[data-compliance-view=history]');ensure(el('compliance-history').querySelectorAll('.run').length===1,'compliance history filtered');
 runs.find(r=>r.mode==='compliance').outdated=true;await click('[data-compliance-view=history]');await click('#compliance-history .run');ensure(el('compliance-results').textContent.includes('Outdated'),'historical result freshness retained');await click('[data-close=compliance-dialog]');
 if(innerWidth<=760){
  ensure(getComputedStyle(el('qualification-review').closest('.panel')).display==='none','narrow rules pane starts hidden');await click('[data-panes=qualification-panes] [data-pane="1"]');ensure(getComputedStyle(el('qualification-review').closest('.panel')).display!=='none','narrow pane switches');ensure(getComputedStyle(el('transcript').closest('.panel')).display==='none','narrow conversation pane hides');fits('narrow rules');
 }
 await click('#tab-normative');await click('[data-action=validate_eflint]');ensure(el('eflint-status').textContent.includes('unavailable'),'validation errors local');
 await click('#open-properties');await click('[data-property-view=author]');input('source-ltl','Property later Where True.');window.delayPreparation=true;
 el('save-properties').click();await tick();ensure(pendingPreparation,'save is validating');ensure(!document.querySelector('[data-close=properties-drawer]').disabled,'close remains available while busy');
 const activations=calls.filter(c=>c.body.action==='activate_properties').length;input('property-bound','1');await click('[data-close=properties-drawer]');pendingPreparation();await tick();await tick();delayPreparation=false;
 ensure(calls.filter(c=>c.body.action==='activate_properties').length===activations,'changed bound prevents late activation');await click('#open-properties');ensure(el('properties-status').textContent.includes('changed during validation'),'late validation error retained in drawer');await click('#discard-properties');await click('[data-close=properties-drawer]');
 await click('[data-action=generate_eflint]');document.querySelector('[data-action=generate_eflint]').click();ensure(calls.filter(c=>c.body.action==='generate_eflint').length===1,'duplicate generation prevented');input('source-eflint','Fact edited-during-generation.');
 await switchProject('q');pendingGeneration();await tick();await tick();ensure(w.data.project.name==='Second project','late response cannot switch project');await switchProject('p');ensure(w.editors.eflint.value==='Fact edited-during-generation.','draft restores across project switching');ensure(w.editors.eflint.stale,'outdated draft marked');
 const restored=JSON.parse(localStorage.getItem('workbench:u:p')).drafts.eflint;ensure(restored.source==='Fact edited-during-generation.','draft persists for reload');
 const freshBuffer=new DraftBuffer('eflint','.eflint',()=>{},()=>{});freshBuffer.bind(w.key,projects.p.artifacts.eflint.source,projects.p.revisions.eflint,restored);ensure(freshBuffer.value===restored.source&&freshBuffer.stale,'new buffer restores persisted draft');
 ensure(!calls.some(c=>c.path==='/coordinator/message'),'typed actions bypass chat routing');ensure(![...document.querySelectorAll('.local-status')].some(e=>e.textContent.includes('A VERY LONG AGENT REPLY')),'no full agent reply notification');
 input('source-eflint','Fact edited-after-refresh.');input('answer','Unsent correction');input('property-bound','2');w.editors.bpmn.set('<definitions reload-draft/>');
 sessionStorage.setItem('workbench-backend',JSON.stringify(projects));sessionStorage.setItem('workbench-reload','1');location.reload();
})().catch(error=>{const marker=document.createElement('pre');marker.id='browser-result';marker.hidden=true;marker.textContent='FAIL: '+error.stack;document.body.append(marker);});
'''
    doc = doc.replace('</body>', '<script>'+checks+'</script></body>')
    path = tmp_path/'workbench.html'
    path.write_text(doc)
    result = run_page(chrome, path, tmp_path, viewport)
    assert result == 'PASS', result or (tmp_path/'browser-output.html').read_text()[-3500:]
