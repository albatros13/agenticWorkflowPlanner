import {request, projectPath} from './api.js';
export class Workbench {
  constructor() { this.id = ''; this.user = 'default'; this.key = ''; this.epoch = 0; this.data = null; this.editors = {}; this.pending = new Set(); this.queue = Promise.resolve(); this.onRender = () => {}; this.tab = 'normative'; this.model = 'bpmn'; }
  notice(message, kind = '', destination = 'app-status') {
    const el = document.getElementById(destination); if (!el) return;
    el.textContent = message; el.className = 'local-status ' + kind; el.hidden = !message;
    if (destination === 'app-status' && kind === 'error') el.closest('details').open = true;
  }
  error(error, destination = 'app-status') { this.notice(error.message || String(error), 'error', destination); }
  local() { try { return JSON.parse(localStorage.getItem(this.key) || '{}'); } catch (_) { return {}; } }
  changed() {
    if (!this.id || !this.data) return;
    const drafts = Object.fromEntries(Object.entries(this.editors).map(([kind, editor]) => [kind, editor.draft()]));
    const saved = {...this.local(), drafts, bound:document.getElementById('property-bound').value, complianceBound:document.getElementById('compliance-bound').value, answer:document.getElementById('answer').value,
      answerRevision:this.data.project.qualification_conversation?.revision_id || null, questionDrafts:this.questionDrafts || {}};
    try { localStorage.setItem(this.key, JSON.stringify(saved)); } catch (_) { this.error(new Error('Browser draft storage is full. Save or download your edits.')); }
    clearTimeout(this.timer);
    const epoch = this.epoch;
    this.timer = setTimeout(() => this.persistDrafts().catch(e => { if (epoch === this.epoch) this.error(e); }), 700);
  }
  async persistDrafts() {
    if (!this.data) return;
    const id = this.id, user = this.user, key = this.key, epoch = this.epoch;
    const drafts = Object.fromEntries(Object.entries(this.editors).map(([kind, editor]) => [kind, editor.draft()]));
    const work = async () => {
      if (epoch !== this.epoch || key !== this.key) return;
      const result = await request(user, projectPath(id) + '/workbench', 'PATCH', {drafts, expected_draft_revision:this.data.draft_revision});
      if (epoch === this.epoch) this.data.draft_revision = result.draft_revision;
    };
    this.queue = this.queue.catch(() => {}).then(work); return this.queue;
  }
  async select(id, user = this.user) {
    clearTimeout(this.timer);
    this.id = id; this.user = user; this.key = `workbench:${user}:${id}`; this.data = null; this.questionSession = null; this.questionDrafts = {};
    document.getElementById('answer').readOnly = false;
    const epoch = ++this.epoch; document.getElementById('workspace').inert = true;
    if (!id) return;
    this.notice('Loading…', 'pending');
    const data = await request(user, projectPath(id) + '/workbench');
    if (epoch !== this.epoch) return;
    const local = this.local(), prop = data.proposals.property || data.proposals.active_property;
    this.questionDrafts = local.questionDrafts || {};
    document.getElementById('property-bound').value = local.bound ?? prop?.inputs.options.max_states ?? data.default_bound;
    document.getElementById('compliance-bound').value = local.complianceBound ?? data.default_bound;
    document.getElementById('answer').value = local.answer || '';
    this.apply(data);
    document.getElementById('workspace').inert = false;
    this.notice(data.errors.join('\n'), data.errors.length ? 'error' : ''); this.paintBusy();
  }
  apply(data) {
    this.data = data; const local = this.local();
    for (const [kind, editor] of Object.entries(this.editors)) {
      const saved = kind === 'requirements' ? ((data.proposals.active_property || data.proposals.property)?.inputs.requirements || '') : data.artifacts[kind]?.source ?? data.project[kind] ?? '';
      const revision = kind === 'requirements' ? data.proposals.active_property?.id || data.project.latest_property_proposal || 'absent' : data.revisions[kind];
      const draft = local.drafts && Object.hasOwn(local.drafts, kind) ? local.drafts[kind] : data.drafts[kind];
      editor.bind(this.key, saved, revision, draft);
    }
    document.title = data.project.name + ' · Workbench'; this.onRender();
  }
  async refresh() {
    if (!this.id) return;
    const epoch = this.epoch;
    const data = await request(this.user, projectPath(this.id) + '/workbench');
    if (epoch === this.epoch) this.apply(data);
  }
  requireSaved(kinds) {
    if (!this.data) throw new Error('Select a project first.');
    const dirty = kinds.filter(kind => this.editors[kind]?.dirty);
    if (dirty.length) throw new Error('Save or discard edits before continuing: ' + dirty.map(k => k.replaceAll('_', ' ')).join(', ') + '.');
  }
  expected(kinds) { return Object.fromEntries(kinds.map(k => [k,this.data.revisions[k]]).filter(([,v]) => v !== undefined)); }
  async apiAction(action, fields = {}, revisions = []) {
    return request(this.user, projectPath(this.id) + '/actions', 'POST', {action, ...fields, expected_revisions:this.expected(revisions)});
  }
  paintBusy() {
    const busy = this.pending.has(this.key);
    document.querySelectorAll('[data-mutation]').forEach(button => { button.disabled = busy || button.dataset.unavailable === 'true'; });
    document.getElementById('workspace').setAttribute('aria-busy', String(busy));
  }
  async task(label, fn, done, destination = 'app-status') {
    const key = this.key, epoch = this.epoch;
    if (this.pending.has(key)) return;
    this.pending.add(key); this.paintBusy(); this.notice(label + '…', 'pending', destination);
    try {
      const response = await fn();
      if (epoch !== this.epoch) return response;
      await this.refresh();
      if (epoch !== this.epoch) return response;
      if (done) await done(response);
      if (epoch !== this.epoch) return response;
      this.onRender();
      const failed = response?.agent_result?.status === 'failed' || (response?.needs_input && !response?.agent_result);
      this.notice(failed ? response.agent_result?.error || response.reply || 'Operation failed.' : label + ' complete.', failed ? 'error' : '', destination);
      return response;
    } catch (error) { if (epoch === this.epoch) this.error(error, destination); }
    finally { this.pending.delete(key); this.paintBusy(); }
  }
  async save(kind) {
    const editor = this.editors[kind], source = editor.value;
    if (kind === 'bpmn') this.requireSaved(['petri_net']);
    const destination = {legal_text:'legal-status',description:'description-status',eflint:'eflint-status'}[kind] || 'physical-status';
    return this.task('Saving', async () => {
      if (['description', 'legal_text'].includes(kind)) return request(this.user, projectPath(this.id) + '/workbench', 'PATCH', {[kind]:source, expected_revisions:this.expected([kind])});
      return request(this.user, projectPath(this.id) + '/artifacts', 'POST', {kind, source, expected_revision:editor.revision});
    }, async () => { this.changed(); await this.persistDrafts(); }, destination);
  }
}
