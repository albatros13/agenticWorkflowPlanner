import {request, projectPath, node} from './api.js';
const views = new Map();
function dispose(view) {
  if (view.disposed) return;
  view.disposed = true; view.observer?.disconnect(); view.viewer?.destroy(); view.cleanup?.();
}
export function netNavigation(container, svg, view) {
  const initial = (svg.getAttribute('viewBox') || '0 0 800 600').split(/[ ,]+/).map(Number);
  let box = [...initial], pointer;
  const paint = () => svg.setAttribute('viewBox',box.join(' '));
  const zoom = factor => { const width = Math.min(initial[2]*20,Math.max(initial[2]/30,box[2]*factor)), height = width*box[3]/box[2]; box = [box[0]+(box[2]-width)/2,box[1]+(box[3]-height)/2,width,height]; paint(); };
  const wheel = event => { event.preventDefault(); zoom(event.deltaY > 0 ? 1.12 : 1/1.12); };
  const down = event => { if (event.button !== 0) return; pointer = {x:event.clientX,y:event.clientY,box:[...box]}; container.setPointerCapture(event.pointerId); };
  const move = event => { if (!pointer) return; const scale = Math.max(box[2]/container.clientWidth,box[3]/container.clientHeight); box[0] = pointer.box[0]-(event.clientX-pointer.x)*scale; box[1] = pointer.box[1]-(event.clientY-pointer.y)*scale; paint(); };
  const up = () => { pointer = null; };
  const key = event => {
    if (!['+','=','-','0','ArrowLeft','ArrowRight','ArrowUp','ArrowDown'].includes(event.key)) return;
    event.preventDefault();
    if (event.key === '0') view.fit(); else if (['+','='].includes(event.key)) zoom(1/1.2); else if (event.key === '-') zoom(1.2);
    else { box[0] += (event.key === 'ArrowRight' ? 1 : event.key === 'ArrowLeft' ? -1 : 0)*box[2]/10; box[1] += (event.key === 'ArrowDown' ? 1 : event.key === 'ArrowUp' ? -1 : 0)*box[3]/10; paint(); }
  };
  const handlers = {wheel,pointerdown:down,pointermove:move,pointerup:up,pointercancel:up,keydown:key};
  Object.entries(handlers).forEach(([type,fn]) => container.addEventListener(type,fn,{passive:false}));
  view.fit = () => { box = [...initial]; paint(); };
  view.cleanup = () => Object.entries(handlers).forEach(([type,fn]) => container.removeEventListener(type,fn));
}
export async function renderModel(w, force = false) {
  const kind = w.model, source = w.editors[kind].value, epoch = w.epoch;
  const container = document.getElementById(kind === 'bpmn' ? 'bpmn-view' : 'net-view');
  const previous = views.get(kind);
  if (!force && previous?.epoch === epoch && previous.source === source) { previous.viewer?.get('canvas').resized?.(); return; }
  if (previous) dispose(previous);
  const view = {source,epoch}; views.set(kind,view);
  const current = () => views.get(kind) === view && w.epoch === epoch && w.editors[kind].value === source;
  container.replaceChildren(node('p',source.trim() ? 'Rendering…' : 'Import a model or generate one from Description.','empty'));
  if (!source.trim()) return;
  if (kind === 'petri_net' && !source.trim().startsWith('<')) {
    container.replaceChildren(node('p','Preview unavailable for textual .pn models. Save this model to use it for qualification and checking.','empty')); return;
  }
  try {
    if (kind === 'bpmn') {
      if (!window.BpmnJS) throw new Error('BPMN viewer could not load.');
      container.replaceChildren();
      view.viewer = new window.BpmnJS({container,height:'100%',width:'100%'});
      await view.viewer.importXML(source);
      if (!current()) { dispose(view); return; }
      view.fit = () => { const canvas = view.viewer.get('canvas'); canvas.resized(); canvas.zoom('fit-viewport','auto'); }; view.fit();
      view.observer = new ResizeObserver(() => { if (current() && container.clientWidth && container.clientHeight) view.viewer.get('canvas').resized?.(); });
      view.observer.observe(container);
    } else {
      const result = await request(w.user, projectPath(w.id) + '/petri-net-preview', 'POST', {source});
      if (!current()) return;
      if (!window.Viz?.instance) throw new Error('Petri net viewer could not load.');
      const viz = await window.Viz.instance();
      if (!current()) return;
      const svg = viz.renderSVGElement(result.dot);
      svg.setAttribute('role','img'); svg.setAttribute('aria-label',`Petri net: ${result.summary.places} places and ${result.summary.transitions} transitions`);
      container.replaceChildren(svg); netNavigation(container,svg,view);
    }
  } catch (error) {
    if (!current()) return;
    dispose(view); view.viewer = null;
    container.replaceChildren(node('p',`${error.message} Your model is preserved. Use the model menu to download it or reload the diagram.`, 'empty'));
  }
}
export function fitModel(w) { views.get(w.model)?.fit?.(); }
export function resetViewers() {
  views.forEach(dispose); views.clear();
  document.getElementById('bpmn-view').replaceChildren(); document.getElementById('net-view').replaceChildren();
}
