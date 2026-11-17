import {details, download, node, status} from './api.js';
import {questionSession, guidedQuestions, captureQuestionAnswer, restoreQuestionAnswer, combinedAnswers} from './questions.js';
// A small, text-only Markdown renderer. No message is passed to innerHTML.
function inlineText(parent, text) {
  const pattern = /(`[^`\n]+`|\*\*[^*\n]+\*\*|__[^_\n]+__|\*[^*\n]+\*|_[^_\n]+_)/g;
  let offset = 0;
  for (const match of text.matchAll(pattern)) {
    parent.append(document.createTextNode(text.slice(offset,match.index)));
    const token = match[0], code = token.startsWith('`'), strong = token.startsWith('**') || token.startsWith('__'), width = strong ? 2 : 1;
    parent.append(node(code ? 'code' : strong ? 'strong' : 'em', token.slice(width,-width))); offset = match.index + token.length;
  }
  parent.append(document.createTextNode(text.slice(offset)));
}
export function conversationContent(text) {
  const host = node('div',null,'message-content'), lines = String(text).replace(/\r\n/g,'\n').split('\n');
  let paragraph = [], list = null, code = null;
  const flush = () => { if (paragraph.length) { const p = node('p'); inlineText(p,paragraph.join('\n')); host.append(p); paragraph = []; } list = null; };
  for (const line of lines) {
    if (/^\s*```/.test(line)) { flush(); if (code !== null) { const pre = node('pre'); pre.append(node('code',code.join('\n'))); host.append(pre); code = null; } else code = []; continue; }
    if (code !== null) { code.push(line); continue; }
    const item = line.match(/^\s*(?:([-*+])|\d+[.)])\s+(.*)$/);
    if (item) {
      if (paragraph.length) flush();
      const tag = item[1] ? 'ul' : 'ol'; if (!list || list.tagName.toLowerCase() !== tag) { list = node(tag); host.append(list); }
      const li = node('li'); inlineText(li,item[2]); list.append(li);
    } else if (!line.trim()) flush();
    else { list = null; paragraph.push(line); }
  }
  flush(); if (code !== null) { const pre = node('pre'); pre.append(node('code',code.join('\n'))); host.append(pre); }
  return host;
}
function turnContent(turn) {
  if (turn.role === 'assistant') {
    try {
      const value = typeof turn.content === 'string' ? JSON.parse(turn.content) : turn.content;
      const fields = ['reply','question','review'].map(key => value?.[key]).filter(field => typeof field === 'string' && field.trim());
      if (fields.length) return fields;
    } catch (_) { /* Legacy assistant text remains readable. */ }
  }
  return [typeof turn.content === 'string' ? turn.content : JSON.stringify(turn.content)];
}
export function renderTranscript(w) {
  const host = document.getElementById('transcript'), turns = w.data.conversation?.transcript || [];
  const session = questionSession(w), guided = guidedQuestions(session);
  const signature = JSON.stringify([turns,session.key,guided,session.draft.index]), fresh = host.dataset.project !== String(w.epoch);
  if (!fresh && host.dataset.signature === signature) {
    if (host.follow && host.clientHeight) host.scrollTop = host.scrollHeight;
    return;
  }
  const top = host.scrollTop, follow = fresh || host.follow !== false;
  host.replaceChildren(); host.dataset.project = String(w.epoch); host.dataset.signature = signature;
  const lastAssistant = turns.map(turn => turn.role).lastIndexOf('assistant');
  for (const [index,turn] of turns.entries()) {
    const el = node('div',null,'turn ' + (turn.role === 'user' ? 'user' : 'assistant'));
    el.append(node('strong',turn.role === 'user' ? 'You' : 'Qualification author','speaker'));
    if (guided && index === lastAssistant) {
      const progress = node('p',session.questions.length > 1 ? `Question ${session.draft.index+1} of ${session.questions.length}` : 'Question','question-progress');
      progress.id = 'question-progress'; progress.setAttribute('role','status');
      const prompt = conversationContent(session.questions[session.draft.index]); prompt.id = 'question-prompt';
      el.append(progress);
      if (session.context) el.append(conversationContent(session.context));
      el.append(prompt);
      const original = node('details',null,'question-original'); original.append(node('summary','Context & original message'));
      for (const content of turnContent(turn)) original.append(conversationContent(content));
      el.append(original);
    } else for (const content of turnContent(turn)) el.append(conversationContent(content));
    host.append(el);
  }
  if (!turns.length) host.append(node('p','Start a conversation to discuss the mappings.','empty'));
  host.follow = follow; host.scrollTop = follow ? host.scrollHeight : top;
  host.onscroll = () => { if (host.clientHeight) host.follow = host.scrollHeight-host.scrollTop-host.clientHeight < 64; };
}
export function navigateQuestions(w, direction) {
  if (!w.data || w.pending.has(w.key)) return;
  const ref = w.data.project.qualification_conversation;
  if (ref?.status !== 'active' || w.data.conversation?.outdated) return;
  captureQuestionAnswer(w);
  const session = questionSession(w), draft = session.draft;
  if (direction === 'mode') draft.freeform = !draft.freeform;
  else {
    if (direction > 0 && !draft.answers[draft.index]?.trim()) return;
    draft.index = Math.max(0,Math.min(session.questions.length-1,draft.index+direction));
  }
  restoreQuestionAnswer(session); w.changed();
  document.getElementById('transcript').follow = true;
  renderQualification(w); w.paintBusy(); document.getElementById('answer').focus();
}
function renderAnswerControls(w) {
  const session = questionSession(w), guided = guidedQuestions(session), multiple = session.questions.length > 1;
  const inactive = w.data.project.qualification_conversation?.status !== 'active' || w.data.conversation?.outdated;
  const last = session.draft.index === session.questions.length-1;
  const input = document.getElementById('answer'), back = document.getElementById('answer-back'), next = document.getElementById('answer-next'), send = document.getElementById('answer-send');
  back.hidden = !guided || !multiple || session.draft.index === 0;
  next.hidden = !guided || !multiple || last; send.hidden = guided && multiple && !last;
  back.dataset.unavailable = String(inactive);
  next.dataset.unavailable = String(inactive || !input.value.trim());
  send.dataset.unavailable = String(inactive || !input.value.trim() || (guided && multiple && session.draft.answers.some(answer => !answer.trim())));
  send.textContent = guided && multiple ? 'Send answers' : 'Send';
  document.getElementById('answer-guide').hidden = !multiple;
  document.querySelector('#answer-guide .hint').textContent = guided ? 'Answers stay on this device until you choose Send answers.' : 'Your individual answers are kept while you write a free reply.';
  const mode = document.getElementById('answer-mode'); mode.textContent = guided ? 'Reply freely' : 'Answer individually'; mode.dataset.unavailable = String(inactive);
  input.placeholder = w.data.project.qualification_conversation?.status === 'paused' ? 'Resume the conversation to answer…' : guided ? 'Your answer…' : 'Answer or correct a mapping…';
  if (guided) input.setAttribute('aria-describedby','question-progress question-prompt'); else input.removeAttribute('aria-describedby');
}
export function renderQualification(w) {
  if (!w.data) return;
  const ready = w.data.readiness, conversation = w.data.conversation, ref = w.data.project.qualification_conversation;
  const panel = document.getElementById('qualification-prerequisites'); panel.replaceChildren();
  for (const [isReady,label,missing,tab] of [
    [ready.normative_model,'eFLINT saved','Save eFLINT →','normative'],
    [ready.physical_model,'Petri net saved',ready.bpmn_only ? 'Translate BPMN →' : 'Import a Petri net →','physical'],
    [ready.qualification_current,'Rules active','Rules pending',null]
  ]) {
    if (isReady || !tab) panel.append(status(isReady ? '✓ ' + label : missing,isReady ? 'good' : 'warn'));
    else { const action = node('button',missing); action.onclick = () => { document.getElementById('tab-' + tab).click(); if (tab === 'physical' && !ready.bpmn_only) document.querySelector('[data-model=petri_net]').click(); }; panel.append(action); }
  }
  const unfinished = ['active','paused'].includes(ref?.status), outdated = conversation?.outdated;
  document.getElementById('dialog-status').textContent = outdated ? 'Inputs changed · restart to continue' : ref?.status || '';
  for (const button of document.querySelectorAll('[data-dialog]')) {
    const command = button.dataset.dialog;
    button.hidden = !({start:!ref,resume:ref?.status === 'paused',pause:ref?.status === 'active',restart:!!ref,cancel:unfinished}[command]);
    button.dataset.unavailable = String(['start','restart','resume'].includes(command) && (!ready.qualification || (command === 'resume' && outdated)));
  }
  renderAnswerControls(w);
  renderTranscript(w);
  const host = document.getElementById('qualification-review'), proposal = conversation?.proposal, active = w.data.artifacts.qualification.source;
  const signature = JSON.stringify([w.epoch,proposal,active,outdated,ready.qualification_current]);
  if (host.dataset.signature !== signature) {
    host.dataset.signature = signature; host.replaceChildren();
    if (proposal) {
      host.append(status(proposal.validation.valid ? 'Composition valid' : 'Validation failed', proposal.validation.valid ? 'good' : 'bad'),node('pre',proposal.rules_qr));
      host.append(details('Rules, rationales and transition coverage',proposal.draft), details('Normalized names',proposal.renamed), details('Validation findings',proposal.validation));
      if (active && active !== proposal.rules_qr) host.append(details('Currently active rules',active));
    } else if (active) host.append(node('pre',active));
    else host.append(node('p','Rules will appear here for review.','empty'));
  }
  const canAccept = conversation?.phase === 'review' && proposal?.validation.valid && proposal.rules_qr?.trim() && !outdated && unfinished;
  document.getElementById('accept-rules').hidden = !canAccept;
  document.getElementById('open-compliance').hidden = !ready.compliance_verification;
  document.getElementById('rules-state').textContent = canAccept ? 'For review' : ready.qualification_current ? 'Active' : outdated ? 'Outdated' : '';
  const downloadButton = document.getElementById('download-rules'); downloadButton.disabled = !proposal && !active;
  downloadButton.onclick = () => download('rules.qr',proposal?.rules_qr || active);
}
export async function qualificationAction(w, command) {
  if (w.pending.has(w.key)) return;
  if (!['pause','cancel'].includes(command)) w.requireSaved(['eflint','petri_net','description','legal_text']);
  captureQuestionAnswer(w);
  const session = questionSession(w), input = document.getElementById('answer'), message = command === 'answer' ? combinedAnswers(session) : '';
  if (command === 'answer' && !message.trim()) throw new Error('Enter an answer or correction.');
  if (command === 'answer' && guidedQuestions(session) && session.questions.length > 1 &&
      (session.draft.index !== session.questions.length-1 || session.draft.answers.some(answer => !answer.trim()))) throw new Error('Answer each question before sending, or choose Reply freely.');
  if (message.length > 100000) throw new Error('These answers are too long to send. Shorten them and try again.');
  const ref = w.data.project.qualification_conversation;
  const epoch = w.epoch, snapshot = JSON.stringify(session.draft);
  if (command === 'answer') input.readOnly = true;
  try { await w.task({start:'Starting',answer:'Sending',pause:'Pausing',resume:'Resuming',restart:'Restarting',cancel:'Cancelling',accept:'Activating rules'}[command],
    () => w.apiAction('qualification', {command, message, proposal_id:command === 'accept' ? ref?.proposal_id : null}, ['eflint','petri_net','description','legal_text','conversation']), response => {
      if (command === 'answer' && response.agent_result?.status === 'succeeded' && JSON.stringify(session.draft) === snapshot) {
        session.draft.answers.fill(''); session.draft.freeText = '';
        if (w.questionSession?.key === session.key) restoreQuestionAnswer(session);
        w.changed();
      }
    }, 'qualification-status');
  } finally { if (epoch === w.epoch) input.readOnly = false; }
}
