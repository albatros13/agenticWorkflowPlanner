"""Question steps stay local until one explicit, contextualized submission."""
import json
import re
import shutil

import pytest

from agents.coordinator.service import STATIC_DIR
from tests.coordinator._chrome import run_page
from tests.eflint_property_author.test_properties import coordinator


@pytest.mark.parametrize('viewport', ['1280,720', '390,844'])
def test_qualification_question_steps(tmp_path, viewport):
    chrome = shutil.which('google-chrome') or shutil.which('chromium')
    if not chrome:
        pytest.skip('Chrome is required')
    c, *_ = coordinator(tmp_path)
    initial = c.workbench('u', 'p')
    doc = (STATIC_DIR/'workbench/index.html').read_text()
    doc = re.sub(r'<link[^>]+https://[^>]+>', '', doc)
    doc = re.sub(r'<script src="https://[^>]+></script>', '', doc)
    doc = re.sub(r'<link rel="stylesheet" href="/static/([^\"]+)"[^>]*>', lambda m: '<style>'+(STATIC_DIR/m[1]).read_text()+'</style>', doc)
    modules = ['api', 'state', 'editors', 'normative', 'viewers', 'physical', 'questions', 'qualification', 'verification', 'app']
    script = '\n'.join(re.sub(r'^import .*?;\n', '', (STATIC_DIR/f'workbench/{m}.js').read_text(), flags=re.M).replace('export ', '') for m in modules)
    mock = r'''
if(!sessionStorage.getItem('question-reload'))localStorage.clear();
localStorage.setItem('workbench-user','u');localStorage.setItem('workbench-project','p');
const projects={p:INITIAL,q:structuredClone(INITIAL)};projects.q.project.id='q';projects.q.project.name='Second';
const question='For the reimbursement process:\n1. Who **approves** the request?\n   - Manager\n   - Finance\n2. When does `pay("ready?")` happen?\n3. Should <img src=x onerror="window.injected=true"> be mapped?';
const intro='We need to resolve three mappings. '+('Context about the workflow. '.repeat(60));
function setConversation(d,id,prompt){
 d.project.qualification_conversation={status:'active',revision_id:id,proposal_id:null};d.revisions.conversation=id;
 d.conversation={id,phase:'questioning',question:prompt,reply:intro,outdated:false,transcript:[{role:'assistant',content:JSON.stringify({phase:'questioning',reply:intro,question:prompt})}],proposal:null};
 d.artifacts.petri_net.source='place p';d.readiness.physical_model=true;d.readiness.qualification=true;
}
setConversation(projects.p,'first',question);setConversation(projects.q,'second','Who submits? Who reviews?');
window.calls=[];window.failAnswer=true;window.finishAnswer=null;
const reply=data=>({ok:true,json:async()=>structuredClone(data)});
window.fetch=async(url,options={})=>{
 const path=url.split('?')[0],body=options.body?JSON.parse(options.body):{};calls.push({path,body});
 if(path==='/coordinator/projects')return reply({projects:[{id:'p',name:'Test'},{id:'q',name:'Second'}]});
 const d=projects[path.split('/')[3]];
 if(path.endsWith('/workbench')){if(options.method==='PATCH'){d.drafts=body.drafts||d.drafts;d.draft_revision='draft';}return reply(d);}
 if(path.endsWith('/verification'))return reply({runs:[]});
 if(path.endsWith('/actions')&&body.action==='qualification'){
  if(body.command==='pause')d.project.qualification_conversation.status='paused';
  if(body.command==='resume')d.project.qualification_conversation.status='active';
  if(body.command==='cancel')d.project.qualification_conversation.status='cancelled';
  if(body.command==='restart')setConversation(d,'restart',question);
  if(body.command==='answer'){
   if(failAnswer)return{ok:false,status:503,json:async()=>({detail:'Temporarily unavailable. Answers were not sent.'})};
   return new Promise(resolve=>{finishAnswer=()=>{
    const old=d.conversation.transcript;
    setConversation(d,'next','Does approval create the fact? Should cancellation terminate it?');
    d.conversation.transcript=[...old,{role:'user',content:body.message},...d.conversation.transcript];
    resolve(reply({agent_result:{status:'succeeded',output:d.conversation}}));
   };});
  }
  return reply({reply:'Updated.'});
 }
 throw new Error('Unexpected request: '+url);
};
'''.replace('INITIAL', json.dumps(initial))
    checks = r'''
const ensure=(value,label)=>{if(!value)throw new Error(label);};
const el=id=>document.getElementById(id),tick=()=>new Promise(resolve=>setTimeout(resolve,30));
const click=async selector=>{document.querySelector(selector).click();await tick();await tick();};
const answer=value=>{el('answer').value=value;el('answer').dispatchEvent(new Event('input'));};
const switchProject=async id=>{el('projects').value=id;el('projects').dispatchEvent(new Event('change'));await tick();await tick();};
const answerCalls=()=>calls.filter(call=>call.body.command==='answer');
const fits=()=>{ensure(document.documentElement.scrollWidth<=innerWidth&&document.documentElement.scrollHeight<=innerHeight,'page fits viewport');ensure(el('answer-form').getBoundingClientRect().bottom<=innerHeight,'composer stays visible');};
const capture=name=>new Promise(resolve=>{window.captureRequest=name;window.captureResolve=resolve;});
(async()=>{
 await tick();await tick();await click('#tab-qualification');
 if(!sessionStorage.getItem('question-reload')){
  const cases=[
   ['Who approves? When is payment made?',2],['1. Who approves?\n2. When is payment made?',2],
   ['- Who approves?\n- When is payment made?',2],['(1) Who approves?\n(2) When is payment made?',2],
   ['  1. Who approves?\n  2. When is payment made?',2],['**Who approves?**\n\n**When is payment made?**',2],
   ['Does `flag("ready?")` hold?',1],['Should [this](https://example.test/?x=1) hold? When?',2],
   ['Which actor?\n- Manager\n- Finance',1],['How should this example map?\n```\nQuestion? Not a prompt?\n```',1],
   ['Who should approve, the manager or finance?',1],['Please explain the mapping.',1]
  ];for(const [text,count] of cases)ensure(splitQuestions(text).questions.length===count,'question grouping: '+text);
  ensure(splitQuestions(question).questions.length===3,'nested choices retained');
  ensure(questionSource({phase:'review',question:'Why?'})==='','review is not a question round');
  ensure(questionSource({phase:'questioning',transcript:[{role:'assistant',content:'Who approves? When is payment made?'}]}).includes('Who'),'legacy multiple questions');
  ensure(questionSource({phase:'questioning',transcript:[{role:'assistant',content:'An acknowledgement.'}]})==='','legacy plain text fallback');
  ensure(el('question-progress').textContent==='Question 1 of 3','first step');
  ensure(el('question-prompt').textContent.includes('Manager')&&!el('question-prompt').textContent.includes('When'),'one question with choices');
  ensure(!document.querySelector('.question-original').open,'original message collapsed');
  ensure(el('answer-next').disabled&&el('answer-send').hidden,'empty step cannot advance or send');
  answer('The manager.');await click('#answer-next');ensure(el('question-progress').textContent==='Question 2 of 3','next step');
  ensure(el('answer').value===''&&document.activeElement===el('answer'),'empty focused answer');
  answer('After approval.\nOn the next business day.');await click('#answer-back');ensure(el('answer').value==='The manager.','back preserves answer');await click('#answer-next');
  ensure(el('answer').value.includes('next business day'),'forward restores answer');ensure(answerCalls().length===0,'navigation invokes no agent');
  await click('#answer-mode');ensure(el('answer-mode').textContent==='Answer individually'&&!el('answer-send').hidden,'free reply available');answer('Please explain first.');
  await click('#answer-mode');ensure(el('answer').value.includes('next business day'),'guided answers survive free reply');
  await click('#tab-normative');await click('#tab-qualification');await click('#refresh');ensure(el('question-progress').textContent==='Question 2 of 3','refresh retains step');
  await switchProject('q');ensure(el('answer').value===''&&el('question-progress').textContent==='Question 1 of 2','project isolation');
  await switchProject('p');ensure(el('answer').value.includes('next business day'),'project return restores draft');
  fits();await capture('question-two');sessionStorage.setItem('question-reload','1');location.reload();return;
 }
 ensure(el('question-progress').textContent==='Question 2 of 3'&&el('answer').value.includes('next business day'),'actual reload restores step and answer');
 await click('[data-dialog=pause]');ensure(el('answer-next').disabled&&el('answer-back').disabled,'paused round cannot advance');await click('[data-dialog=resume]');ensure(el('answer').value.includes('next business day'),'resume keeps draft');
 await click('#answer-back');answer('The manager, after checking the receipt.');await click('#answer-next');await click('#answer-next');
 ensure(el('question-progress').textContent==='Question 3 of 3'&&!el('answer-send').hidden&&el('answer-next').hidden,'explicit final send');
 ensure(!el('question-prompt').querySelector('img')&&!window.injected,'HTML remains text');answer('Leave it unmapped.');
 await click('#answer-send');ensure(answerCalls().length===1,'one batch request');const sent=answerCalls()[0].body.message;
 ensure(sent.includes('For the reimbursement process:')&&sent.includes('Question 1: Who **approves**')&&sent.includes('Answer: The manager, after checking the receipt.')&&sent.includes('Question 2: When')&&sent.includes('After approval.\nOn the next business day.')&&sent.includes('Question 3: Should')&&sent.endsWith('Answer: Leave it unmapped.'),'automatic question-answer pairing');
 ensure(el('qualification-status').textContent.includes('unavailable')&&el('answer').value==='Leave it unmapped.'&&!el('answer').readOnly,'failure keeps answers');
 await click('#refresh');ensure(el('answer').value==='Leave it unmapped.'&&answerCalls().length===1,'refresh does not retry');
 failAnswer=false;el('answer-send').click();await tick();ensure(el('answer').readOnly&&el('answer-back').disabled,'pending batch locked');el('answer-send').click();ensure(answerCalls().length===2,'no duplicate send');
 finishAnswer();await tick();await tick();ensure(el('question-progress').textContent==='Question 1 of 2'&&el('answer').value===''&&!el('answer').readOnly,'fresh revision has fresh answers');
 ensure(el('transcript').textContent.includes('The manager, after checking the receipt.'),'sent answers in transcript');
 answer('Yes.');await click('#answer-next');answer('Yes, undo the fact.');await click('#answer-mode');answer('Please explain cancellation before deciding.');
 el('answer-send').click();await tick();ensure(answerCalls()[2].body.message==='Please explain cancellation before deciding.','free-form sent unchanged');finishAnswer();await tick();await tick();
 await click('[data-dialog=cancel]');ensure(el('answer-next').disabled,'cancel blocks answering');await click('[data-dialog=restart]');ensure(el('question-progress').textContent==='Question 1 of 3'&&el('answer').value==='','restart does not reuse answers');
 answer('A new answer.');projects.p.conversation.outdated=true;await click('#refresh');ensure(el('answer-next').disabled&&el('answer').value==='A new answer.','outdated round keeps draft');
 fits();await capture('question-final');const marker=document.createElement('pre');marker.id='browser-result';marker.hidden=true;marker.textContent='PASS';document.body.append(marker);
})().catch(error=>{const marker=document.createElement('pre');marker.id='browser-result';marker.hidden=true;marker.textContent='FAIL: '+error.stack;document.body.append(marker);});
'''
    doc = doc.replace('<script src="/static/counterexamples.js"></script>', '<script>'+mock+'\n'+(STATIC_DIR/'counterexamples.js').read_text()+'</script>')
    doc = doc.replace('<script type="module" src="/static/workbench/app.js"></script>', '<script>'+script+'</script>')
    doc = doc.replace('</body>', '<script>'+checks+'</script></body>')
    path = tmp_path/'questions.html'
    path.write_text(doc)
    result = run_page(chrome, path, tmp_path, viewport)
    assert result == 'PASS', result or (tmp_path/'browser-output.html').read_text()[-3500:]
