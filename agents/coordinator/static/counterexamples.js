/* Counterexample presentation only: solver state indices and product pairs remain authoritative. */
window.Counterexamples = (() => {
  const NS = 'http://www.w3.org/2000/svg';
  const prefixes = {trigger: '', create: '+', terminate: '-', obfuscate: '~'};
  let sequence = 0;
  const label = input => (prefixes[input.operation] || '') + input.target;
  const violated = state => (state.observations || []).some(o =>
    o.kind === 'state_violation' || o.kind === 'transition_violation');
  const element = (tag, text, cls) => {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    if (cls) node.className = cls;
    return node;
  };
  function svgElement(parent, tag, attrs, text) {
    const node = document.createElementNS(NS, tag);
    Object.entries(attrs || {}).forEach(([key, value]) => node.setAttribute(key, value));
    if (text != null) node.textContent = text;
    parent.appendChild(node);
    return node;
  }
  function observation(o) {
    const t = o.target || '';
    switch (o.kind) {
      case 'holds': return t;
      case 'numeric': return `${o.name} = ${o.value}`;
      case 'became_true': return `+ ${t}`;
      case 'became_false': return `− ${t}`;
      case 'state_violation': return `State violation (${o.violation_kind}): ${t}`;
      case 'transition_violation': return `Outgoing violation (${o.violation_kind}): ${t}`;
      case 'query': return `Query ${o.index}: ${JSON.stringify(o.result)}`;
      case 'event': return `${o.operation} ${t}`;
      default: return `${o.kind} ${t}`;
    }
  }
  function showState(details, model, state) {
    details.replaceChildren(element('summary', `${model} · state ${state.state}`));
    const inputs = state.labels || [];
    if (inputs.length) {
      details.appendChild(element('p', 'Outgoing inputs' + (inputs.length > 1 ? ' (together)' : '')));
      details.appendChild(element('pre', inputs.map(label).join('\n')));
    }
    const groups = [
      ['Facts / marking', ['holds', 'numeric']],
      ['Changes', ['became_true', 'became_false']],
      ['Violations', ['state_violation', 'transition_violation']],
      ['Other observations', ['enabled', 'fired', 'event', 'query']]
    ];
    for (const [title, kinds] of groups) {
      const observations = (state.observations || []).filter(o => kinds.includes(o.kind));
      if (!observations.length) continue;
      details.appendChild(element('strong', title));
      details.appendChild(element('pre', observations.map(observation).join('\n')));
    }
    if (!inputs.length && !(state.observations || []).length) details.appendChild(element('p', 'No observations.'));
    details.open = true;
  }

  function diagram(trace, container, details) {
    const composed = trace.normative != null;
    const svg = document.createElementNS(NS, 'svg');
    svg.setAttribute('class', 'ce-diagram');
    svg.setAttribute('role', 'group');
    svg.setAttribute('aria-label', composed ? 'Linked Petri-net and eFLINT sequence diagram' : 'eFLINT sequence diagram');
    container.appendChild(svg);
    const arrowId = 'ce-arrow-' + (++sequence);
    const defs = svgElement(svg, 'defs');
    const marker = svgElement(defs, 'marker', {id: arrowId, viewBox: '0 0 10 10', refX: 9,
      refY: 5, markerWidth: 6, markerHeight: 6, orient: 'auto-start-reverse'});
    svgElement(marker, 'path', {d: 'M 0 0 L 10 5 L 0 10 z', fill: '#475569'});
    const line = (x1, y1, x2, y2, cls, arrow = false) => svgElement(svg, 'line', {
      x1, y1, x2, y2, class: cls,
      ...(arrow ? {'marker-end': `url(#${arrowId})`} : {})
    });
    const text = (x, y, content, cls) => svgElement(svg, 'text', {x, y, class: cls}, content);
    const selectable = (group, model, state) => {
      group.setAttribute('role', 'button'); group.setAttribute('tabindex', '0');
      group.setAttribute('aria-label', `${model} state ${state.state}${violated(state) ? ', violation' : ''}`);
      const select = () => {
        svg.querySelectorAll('.ce-selected').forEach(n => n.classList.remove('ce-selected'));
        group.classList.add('ce-selected'); showState(details, model, state);
      };
      group.addEventListener('click', select);
      group.addEventListener('keydown', event => {
        if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); select(); }
      });
    };
    const stateNode = (x, y, model, state) => {
      const group = svgElement(svg, 'g', {class: 'ce-state' + (violated(state) ? ' ce-violation' : '')});
      svgElement(group, 'circle', {cx: x, cy: y, r: 8});
      svgElement(group, 'text', {x: x - 18, y: y + 5, 'text-anchor': 'end'},
        `${model === 'Petri net' ? 'P' : 'N'}${state.state}${violated(state) ? ' !' : ''}`);
      selectable(group, model, state);
    };
    const inputLines = state => {
      const labels = (state.labels || []).map(label);
      const rows = labels.slice(0, 3).map(t => t.length > 29 ? t.slice(0, 28) + '…' : t);
      if (labels.length > 3) rows.push(`+ ${labels.length - 3} inputs`);
      if (labels.length > 1) rows.unshift('Together:');
      return rows;
    };
    const height = state => Math.max(85, 30 + inputLines(state).length * 18);
    const transition = (x, start, end, model, state) => {
      line(x, start + 9, x, end - 11, 'ce-transition', true);
      const group = svgElement(svg, 'g', {class: 'ce-input' + (violated(state) ? ' ce-violation' : '')});
      svgElement(group, 'title', {}, state.labels.map(label).join('\n'));
      const rows = inputLines(state);
      rows.forEach((row, i) => svgElement(group, 'text', {x: x + 18,
        y: (start + end) / 2 - (rows.length - 1) * 9 + i * 18}, row));
      // A transparent hit area makes short and multiline input labels equally selectable.
      svgElement(group, 'rect', {x: x + 10, y: (start + end) / 2 - rows.length * 9 - 8,
        width: 245, height: Math.max(28, rows.length * 18 + 10), fill: 'transparent'});
      selectable(group, model, state);
    };
    const px = 110, nx = 550;
    text(px, 30, composed ? 'Petri net' : 'eFLINT', 'ce-heading');
    if (composed) text(nx, 30, 'eFLINT', 'ce-heading');
    let y = 70;
    if (!composed) {
      const states = trace.physical.states;
      states.forEach((state, index) => {
        stateNode(px, y, 'eFLINT', state);
        if (index < states.length - 1) {
          const nextY = y + height(state); transition(px, y, nextY, 'eFLINT', state); y = nextY;
        }
      });
    } else {
      const physical = trace.physical.states, normative = trace.normative.states;
      const boundary = (p, n) => {
        line(px + 9, y, nx - 9, y, 'ce-pair');
        text(330, y - 10, `(${p}, ${n})`, 'ce-pair-label');
        stateNode(px, y, 'Petri net', physical[p]);
        stateNode(nx, y, 'eFLINT', normative[n]);
      };
      boundary(...trace.product[0]);
      for (let i = 0; i < trace.product.length - 1; i++) {
        const [p, n] = trace.product[i], [nextP, nextN] = trace.product[i + 1];
        const nativeStates = normative.slice(n, nextN);
        const total = nativeStates.reduce((sum, s) => sum + height(s), 0);
        const span = Math.max(height(physical[p]), total);
        const endY = y + span;
        transition(px, y, endY, 'Petri net', physical[p]);
        if (!nativeStates.length) {
          line(nx, y + 9, nx, endY - 9, 'ce-stutter');
          text(nx + 18, (y + endY) / 2, 'No eFLINT step', 'ce-muted');
        } else {
          let nativeY = y;
          for (let j = n; j < nextN; j++) {
            const toY = nativeY + height(normative[j]) * span / total;
            transition(nx, nativeY, toY, 'eFLINT', normative[j]);
            if (j + 1 < nextN) stateNode(nx, toY, 'eFLINT', normative[j + 1]);
            nativeY = toY;
          }
        }
        y = endY; boundary(nextP, nextN);
      }
      const finalN = trace.product[trace.product.length - 1][1];
      if (finalN < normative.length - 1) text(px, y + 45, 'eFLINT tail (unpaired)', 'ce-muted');
      for (let n = finalN; n < normative.length - 1; n++) {
        const nextY = y + height(normative[n]);
        transition(nx, y, nextY, 'eFLINT', normative[n]);
        y = nextY; stateNode(nx, y, 'eFLINT', normative[n + 1]);
      }
    }
    svg.setAttribute('viewBox', `0 0 ${composed ? 830 : 430} ${y + 40}`);
    svg.style.minWidth = composed ? '740px' : '370px';
    svg.style.height = `${y + 40}px`;
  }

  function render(bubble, out, context = {}) {
    const properties = (out.properties || []).map((p, i) => ({...p, index: i}))
      .filter(p => p.outcome === 'counterexample');
    if (!properties.length) return;
    bubble.classList.add('ce-message');
    const wrap = element('section', null, 'diagram-wrap ce-panel');
    const bar = element('div', null, 'bar');
    bar.appendChild(element('strong', 'Counterexample'));
    const propertySelect = element('select'); propertySelect.setAttribute('aria-label', 'Counterexample property');
    properties.forEach(p => {
      const option = element('option', p.id); option.value = p.index; propertySelect.appendChild(option);
    });
    bar.appendChild(propertySelect);
    const traceSelect = element('select'); traceSelect.setAttribute('aria-label', 'Counterexample trace'); bar.appendChild(traceSelect);
    const download = element('button', 'Download eFLINT scenario'); download.type = 'button'; bar.appendChild(download);
    const stale = element('p', out.outdated ? 'Earlier inputs.' : '', 'ce-status');
    const canvas = element('div', null, 'ce-scroll');
    const details = element('details', null, 'ce-details');
    const advice = element('div', null, 'ce-advice'); advice.setAttribute('aria-live', 'polite');
    wrap.append(bar, stale, canvas, details, advice); bubble.appendChild(wrap);
    let generation = 0;
    const requests = new Map();
    async function loadAdvice(propertyIndex, traceIndex, token) {
      advice.replaceChildren();
      if (!context.projectId || !out.advice_available) return;
      advice.appendChild(element('p', 'Preparing advice…', 'ce-muted'));
      const key = `${propertyIndex}:${traceIndex}`;
      if (!requests.has(key)) {
        const path = `/coordinator/projects/${encodeURIComponent(context.projectId)}/verification/${encodeURIComponent(out.run_id)}/advice?user_id=${encodeURIComponent(context.userId)}`;
        requests.set(key, fetch(path, {method: 'POST', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({property_index: propertyIndex, trace_index: traceIndex})}).then(async response => {
            if (!response.ok) throw new Error('Advice unavailable.');
            return response.json();
          }));
      }
      try {
        const response = await requests.get(key);
        if (token !== generation || !wrap.isConnected) return;
        advice.replaceChildren();
        if (response.outdated) stale.textContent = 'Earlier inputs.';
        if (response.status !== 'available') {
          advice.appendChild(element('p', response.message || 'Advice unavailable.', 'ce-muted')); return;
        }
        advice.appendChild(element('p', response.explanation));
        if ((response.suggestions || []).length) {
          advice.appendChild(element('strong', 'Suggestions · not verified'));
          const list = element('ul');
          response.suggestions.forEach(s => {
            const item = element('li', s.change);
            item.appendChild(element('small', ` ${s.target}, line ${s.source_line} · P${s.physical_state}`));
            item.title = s.source_excerpt; list.appendChild(item);
          });
          advice.appendChild(list);
        }
      } catch (_) {
        if (token === generation && wrap.isConnected) advice.replaceChildren(element('p', 'Advice unavailable.', 'ce-muted'));
      }
    }
    function showTrace() {
      const token = ++generation;
      const property = properties.find(p => p.index === Number(propertySelect.value));
      const index = Number(traceSelect.value || 0), trace = (property.traces || [])[index];
      canvas.replaceChildren(); details.replaceChildren(element('summary', 'Select a state or input for details.'));
      details.open = false; advice.replaceChildren();
      download.disabled = !trace || trace.replay_eflint == null;
      download.title = trace?.replay_unavailable || (trace ? '' : 'Detailed trace unavailable; verify again.');
      download.onclick = () => {
        if (!trace || trace.replay_eflint == null) return;
        const url = URL.createObjectURL(new Blob([trace.replay_eflint], {type: 'text/plain;charset=utf-8'}));
        const a = element('a'); a.href = url;
        a.download = `counterexample-${out.run_id}-${property.index + 1}-${index + 1}.eflint`;
        a.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
      };
      if (!trace) {
        canvas.appendChild(element('p', property.trace_error || 'Detailed trace unavailable; verify again.', 'ce-status'));
        if (property.witness?.length) canvas.appendChild(element('p', property.witness.map(s => s.join(', ') || '∅').join(' → '), 'ce-status'));
        return;
      }
      diagram(trace, canvas, details);
      if (trace.replay_unavailable) canvas.appendChild(element('p', trace.replay_unavailable, 'ce-status'));
      // The diagram and download are ready before the independent LLM request starts.
      loadAdvice(property.index, index, token);
    }
    function showProperty() {
      const property = properties.find(p => p.index === Number(propertySelect.value));
      traceSelect.replaceChildren();
      (property.traces || []).forEach((_, i) => {
        const option = element('option', `Trace ${i + 1}`); option.value = i; traceSelect.appendChild(option);
      });
      traceSelect.hidden = (property.traces || []).length < 2;
      showTrace();
    }
    propertySelect.onchange = showProperty; traceSelect.onchange = showTrace; showProperty();
  }
  return {render};
})();
