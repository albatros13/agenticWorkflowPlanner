import {download, node} from './api.js';
const normalize = text => (text || '').replace(/\r\n/g, '\n').trim();
// Physical models retain the same draft contract without mounting source editors.
export class DraftBuffer {
  constructor(kind, extension, onChange, onError) {
    this.kind = kind; this.extension = extension; this.revision = 'absent'; this.baseRevision = 'absent'; this.saved = ''; this.source = ''; this.version = 0; this.stale = false; this.onChange = onChange;
    this.file = node('input'); this.file.type = 'file'; this.file.accept = extension; this.file.hidden = true;
    this.file.onchange = async () => {
      const file = this.file.files[0], version = this.version, key = this.key; if (!file) return;
      try {
        if (file.size > 2000000) throw new Error('Choose a file smaller than 2 MB.');
        const source = new TextDecoder('utf-8', {fatal:true}).decode(await file.arrayBuffer());
        if (key === this.key && version === this.version) this.set(source);
      } catch (error) { if (key === this.key) onError(error); }
      this.file.value = '';
    };
  }
  get value() { return this.input ? this.input.value : this.source; }
  get dirty() { return this.kind === 'ltl' ? this.value !== this.saved : normalize(this.value) !== normalize(this.saved); }
  write(value) { this.source = value || ''; if (this.input) this.input.value = this.source; }
  set(value) { this.write(value); this.version++; this.paint(); this.onChange(); }
  discard() { this.stale = false; this.baseRevision = this.revision; this.set(this.saved); }
  download() { download(this.kind + (this.kind === 'petri_net' && !this.value.trim().startsWith('<') ? '.pn' : this.extension.split(',')[0]), this.value); }
  bind(key, saved, revision, draft) {
    if (this.key !== key) {
      this.key = key; this.saved = saved || ''; this.revision = revision; this.baseRevision = draft?.base_revision ?? revision; this.write(draft?.source ?? this.saved);
      this.stale = !!draft && draft.base_revision !== revision && this.dirty; this.version++; this.paint(); return;
    }
    const dirty = this.dirty;
    if (dirty && revision !== this.revision && normalize(this.value) !== normalize(saved)) this.stale = true;
    this.saved = saved || ''; this.revision = revision;
    if (!dirty && this.value !== this.saved) { this.write(this.saved); this.version++; }
    if (!this.dirty) { this.stale = false; this.baseRevision = revision; }
    this.paint();
  }
  paint() {
    if (!this.dirty) { this.stale = false; this.baseRevision = this.revision; }
    if (this.badge) {
      this.badge.textContent = this.stale ? 'Outdated base · draft kept' : this.dirty ? 'Unsaved' : 'Saved';
      this.badge.className = 'editor-status ' + (this.stale ? 'stale' : this.dirty ? 'dirty' : '');
    }
    document.querySelectorAll(`[data-save="${this.kind}"], [data-discard="${this.kind}"]`).forEach(button => { button.hidden = !this.dirty; });
  }
  draft() { return this.dirty ? {source:this.value, base_revision:this.baseRevision} : null; }
}
export class Editor extends DraftBuffer {
  constructor(host, kind, label, extension, onChange, onError, prose = false) {
    super(kind, extension, onChange, onError);
    this.host = document.getElementById(host);
    const top = node('div', null, 'editor-top'), lab = node('label', label); lab.htmlFor = 'source-' + kind;
    this.badge = node('span', 'Saved', 'editor-status');
    this.input = node('textarea'); this.input.id = lab.htmlFor; this.input.className = prose ? '' : 'source'; this.input.spellcheck = prose;
    const menu = node('details', null, 'menu'), summary = node('summary', '⋯'); summary.setAttribute('aria-label', label + ' menu');
    this.tools = node('div', null, 'menu-items');
    const upload = node('button', 'Import'), save = node('button', 'Download');
    upload.onclick = () => this.file.click(); save.onclick = () => this.download();
    this.tools.append(upload, save); menu.append(summary, this.tools); top.append(lab, this.badge, menu);
    this.input.oninput = () => { this.version++; this.paint(); onChange(); };
    this.host.append(top, this.input, this.file);
  }
}
