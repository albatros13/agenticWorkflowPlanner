// Split visible question groups without treating code, URLs, or answer choices as prompts.
function questionMask(text) {
  return text.replace(/```[\s\S]*?(?:```|$)|~~~[\s\S]*?(?:~~~|$)|`[^`\n]*`|\]\([^\n)]*\)/g, match => match.replace(/[^\n]/g, ' '));
}
export function splitQuestions(source) {
  const text = String(source || '').replace(/\r\n/g,'\n').replace(/^\s*\n/,'').trimEnd();
  if (!text.trim()) return {questions:[],context:''};
  const masked = questionMask(text), lines = masked.split('\n');
  let offset = 0;
  const markers = [];
  for (const line of lines) {
    const match = line.match(/^(\s*)(?:\d+[.)]|\(\d+\)|[-*+])\s+/);
    if (match) markers.push({offset, start:offset+match[0].length, indent:match[1].length});
    offset += line.length+1;
  }
  if (markers.length > 1) {
    const indent = Math.min(...markers.map(marker => marker.indent));
    const top = markers.filter(marker => marker.indent === indent);
    const groups = top.map((marker,i) => ({text:text.slice(marker.start,top[i+1]?.offset ?? text.length).trim(), mask:masked.slice(marker.start,top[i+1]?.offset ?? text.length)}));
    // Nested bullets and lists of possible answers stay with their parent question.
    if (groups.length > 1 && groups.every(group => group.mask.includes('?'))) {
      return {context:text.slice(0,top[0].offset).trim(),questions:groups.map(group => group.text)};
    }
  }
  // A prompt with a choice list or fenced example is kept whole unless clearly grouped above.
  if (markers.length || /```|~~~/.test(text)) return {questions:[text],context:''};
  const ends = [...masked.matchAll(/\?(?:\*{1,2}|_{1,2})?(?=\s|$)/g)].map(match => match.index+match[0].length);
  if (ends.length < 2) return {questions:[text],context:''};
  const questions = []; let start = 0;
  for (const end of ends) { questions.push(text.slice(start,end).trim()); start = end; }
  if (text.slice(start).trim()) questions[questions.length-1] += '\n\n' + text.slice(start).trim();
  return {questions,context:''};
}
export function structuredTurn(turn) {
  if (turn?.role !== 'assistant') return null;
  try {
    const value = typeof turn.content === 'string' ? JSON.parse(turn.content) : turn.content;
    return value && typeof value === 'object' ? value : null;
  } catch (_) { return null; }
}
export function questionSource(conversation) {
  if (conversation?.phase !== 'questioning') return '';
  const last = [...(conversation.transcript || [])].reverse().find(turn => turn.role === 'assistant');
  const structured = structuredTurn(last);
  if (typeof conversation.question === 'string' && conversation.question.trim()) return conversation.question;
  if (typeof structured?.question === 'string' && structured.question.trim()) return structured.question;
  // Older transcripts have no question field. Only use clear multiple-question messages.
  const legacy = typeof last?.content === 'string' && !structured ? last.content : '';
  return splitQuestions(legacy).questions.length > 1 ? legacy : '';
}
export function questionSession(w) {
  const conversation = w.data.conversation, ref = w.data.project.qualification_conversation;
  const source = questionSource(conversation), revision = ref?.revision_id || conversation?.id || null;
  const key = JSON.stringify([revision,source]);
  if (w.questionSession?.key === key && w.questionSession.project === w.key) return w.questionSession;
  const {questions,context} = splitQuestions(source), local = w.local();
  w.questionDrafts ||= {};
  let draft = w.questionDrafts[key];
  if (!draft || !Array.isArray(draft.answers) || draft.answers.length !== questions.length) {
    // Preserve older free-text drafts without assigning a batch answer to the first question.
    const legacy = !w.questionSession && !Object.keys(w.questionDrafts).length &&
      (local.answerRevision === undefined || local.answerRevision === revision) ? local.answer || '' : '';
    draft = {index:0,answers:questions.map((_,i) => i === 0 && questions.length === 1 ? legacy : ''),freeform:questions.length > 1 && !!legacy,freeText:legacy};
    w.questionDrafts[key] = draft;
  }
  draft.index = Math.max(0,Math.min(questions.length-1,Number.isInteger(draft.index) ? draft.index : 0));
  const session = {project:w.key,key,revision,questions,context,draft};
  w.questionSession = session;
  restoreQuestionAnswer(session);
  return session;
}
export const guidedQuestions = session => session.questions.length > 0 && !session.draft.freeform;
export function restoreQuestionAnswer(session) {
  document.getElementById('answer').value = guidedQuestions(session) ? session.draft.answers[session.draft.index] : session.draft.freeText;
}
export function captureQuestionAnswer(w) {
  if (!w.data) return;
  const session = questionSession(w), value = document.getElementById('answer').value;
  if (guidedQuestions(session)) session.draft.answers[session.draft.index] = value;
  else session.draft.freeText = value;
}
export function combinedAnswers(session) {
  if (!guidedQuestions(session)) return session.draft.freeText;
  if (session.questions.length === 1) return session.draft.answers[0];
  const context = session.context ? session.context + '\n\n' : '';
  return context + session.questions.map((question,i) => `Question ${i+1}: ${question}\nAnswer: ${session.draft.answers[i]}`).join('\n\n');
}
