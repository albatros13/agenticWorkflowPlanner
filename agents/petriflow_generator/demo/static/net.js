// Draws and plays a Petriflow model with Netgrif's libraries (Apache-2.0): petriflow.js reads the XML
// and runs the token game, petri.svg draws the shapes. Ours are the colours, the wrapped labels and
// the choice of a branch: the library's simulation knows neither roles nor actions.
import * as Petri from "https://cdn.jsdelivr.net/npm/@netgrif/petriflow@2.2.5/dist/petriflow.esm.js";
import * as Draw from "https://cdn.jsdelivr.net/npm/@netgrif/petri.svg@1.1.1/petri.svg.esm.js";

const SVG = "http://www.w3.org/2000/svg";
const AUTO = "#e2e8f0";
const COLOURS = ["#bfdbfe", "#fde68a", "#bbf7d0", "#fbcfe8", "#ddd6fe", "#fed7aa", "#99f6e4", "#fecaca", "#d9f99d", "#e9d5ff"];
const STYLE = `
  text { font-family: Verdana, sans-serif; }
  .svg-invisible-fill { fill: none; } .svg-inactive-fill { fill: black; } .svg-inactive-stroke { stroke: black; }
  polyline.svg-inactive-stroke { fill: none; }
  .label { font-size: 11px; text-anchor: middle; paint-order: stroke; stroke: white; stroke-width: 3px; }
  .branch { font-size: 10px; font-style: italic; text-anchor: middle; paint-order: stroke; stroke: white; stroke-width: 3px; fill: #475569; }
  .step { cursor: pointer; } .step:hover rect { stroke-width: 3; }
  .fireable rect { stroke: #16a34a !important; stroke-width: 4; }
  .selected rect { stroke-dasharray: 4 2; stroke-width: 3; }
  .missing rect { fill: #fee2e2 !important; stroke: #dc2626 !important; stroke-width: 4; }
  .different rect { fill: #ffedd5 !important; stroke: #ea580c !important; stroke-width: 4; }
  .missing polyline { stroke: #dc2626 !important; stroke-width: 3; } .different polyline { stroke: #ea580c !important; stroke-width: 3; }
  .focus rect { stroke: #2563eb !important; stroke-width: 6; } .focus polyline { stroke: #2563eb !important; stroke-width: 5; }`;

export const roleColours = roles => Object.fromEntries(roles.map((r, i) => [r, COLOURS[i % COLOURS.length]]));

function wrap(text, width, lines) {
  const out = [""];
  for (const word of text.split(/\s+/)) {
    const last = out.length - 1;
    if (!out[last]) out[last] = word;
    else if ((out[last] + " " + word).length <= width) out[last] += " " + word;
    else out.push(word);
  }
  return out.length > lines ? [...out.slice(0, lines - 1), out.slice(lines - 1).join(" ").slice(0, width - 1) + "…"] : out;
}
function write(parent, text, x, y, cls, width, lines) {
  const el = parent.appendChild(document.createElementNS(SVG, "text"));
  el.setAttribute("class", cls);
  wrap(text, width, lines).forEach((line, i) => {
    const span = el.appendChild(document.createElementNS(SVG, "tspan"));
    span.setAttribute("x", x); span.setAttribute("y", y + i * 13);
    span.textContent = line;
  });
  return el;
}
function hint(parent, text) { parent.appendChild(document.createElementNS(SVG, "title")).textContent = text; }

let views = 0;
export class NetView {
  // info: the model's description from the server. marks: {transition or arc id: CSS class}.
  constructor(box, xml, info, {onStep = null, marks = null} = {}) {
    const read = new Petri.ImportService().parseFromXml(xml);
    if (!read.model || read.errors.length) throw new Error("Netgrif's library cannot read this model: " + read.errors.join("; "));
    this.model = read.model;
    this.steps = Object.fromEntries(info.transitions.map(t => [t.id, t]));
    this.colours = roleColours(info.roles);
    this.box = box;
    this.draw(Object.fromEntries(info.arcs.map(a => [a.id, a.label])), onStep, marks || {});
    this.weights = new Map(this.model.getDataSet().filter(d => d.type === "number").map(d => [d.id, Number(d.init?.value ?? 0)]));
    const sources = new Set(this.model.getArcs().map(a => a.source.id)), targets = new Set(this.model.getArcs().map(a => a.destination.id));
    this.ends = new Set(this.model.getPlaces().map(p => p.id).filter(p => !sources.has(p) && targets.has(p)));
    this.replay([]);
  }

  draw(branches, onStep, marks) {
    const svg = this.svg = document.createElementNS(SVG, "svg");
    this.box.replaceChildren(svg);
    svg.appendChild(document.createElementNS(SVG, "style")).textContent = STYLE;
    const canvas = new Draw.Canvas(svg), prefix = `net${++views}_`;
    for (const end of [new Draw.ArrowArcEnd(), new Draw.EmptyCircleArcEnd(), new Draw.DoubleArrowArcEnd(), new Draw.FullCircleArcEnd()])
      svg.querySelector("defs").append(end.arrow());
    this.places = {};
    const nodes = {};
    for (const p of this.model.getPlaces()) {
      const x = nodes[p.id] = this.places[p.id] = new Draw.Place(p.id, "", p.marking, new DOMPoint(p.x, p.y));
      canvas.addPlace(x); x.deactivate();
      if (p.label?.value) write(x.container, p.label.value, p.x, p.y + 34, "label", 18, 2);
    }
    this.boxes = {};
    for (const t of this.model.getTransitions()) {
      const x = nodes[t.id] = new Draw.Transition(t.id, "", new DOMPoint(t.x, t.y)), step = this.steps[t.id];
      canvas.addTransition(x); x.deactivate();
      x.element.style.fill = step.auto ? AUTO : this.colours[step.roles[0]] || "white";
      const label = step.label || t.id;
      write(x.container, label, t.x, t.y + 34, "label", 20, 3);
      hint(x.container, label);
      x.container.classList.add("step");
      if (marks[t.id]) x.container.classList.add(marks[t.id]);
      this.boxes[t.id] = x.container;
      if (onStep) x.container.addEventListener("click", () => onStep(t.id));
    }
    const shapes = [[Petri.InhibitorArc, Draw.InhibitorArc], [Petri.ReadArc, Draw.ReadArc], [Petri.ResetArc, Draw.ResetArc]];
    this.arcs = {};
    for (const a of this.model.getArcs()) {
      const Shape = a.destination instanceof Petri.Place ? Draw.RegularTransitionPlaceArc
        : (shapes.find(([kind]) => a instanceof kind) || [0, Draw.RegularPlaceTransitionArc])[1];
      const points = a.breakpoints.map(b => new DOMPoint(b.x, b.y));
      const weight = branches[a.id] !== undefined ? "" : a.reference ? a.reference : a.multiplicity > 1 ? String(a.multiplicity) : "";
      const x = new Shape(a.id, nodes[a.source.id], nodes[a.destination.id], points, weight);
      canvas.addArc(x); x.deactivate(); x.updateLine();
      if (marks[a.id]) x.container.classList.add(marks[a.id]);
      if (branches[a.id]) {
        // Above the place that only this branch fills; else on the arc.
        const own = this.model.getArcs().filter(b => b.destination === a.destination).length === 1, next = points[0] || a.destination;
        const [left, top] = own ? [a.destination.x, a.destination.y - 36] : [(a.source.x + next.x) / 2, (a.source.y + next.y) / 2 - 4];
        write(x.container, branches[a.id], left, top, "branch", 22, 2);
        hint(x.container, branches[a.id]);
      }
      this.arcs[a.id] = x.container;
    }
    // Several drawings in one page: ids that are referred to must not clash.
    for (const marker of svg.querySelectorAll("marker")) marker.id = prefix + marker.id;
    for (const el of svg.querySelectorAll("[marker-end]")) el.setAttribute("marker-end", el.getAttribute("marker-end").replace("#", "#" + prefix));
    const b = canvas.container.getBBox();
    svg.setAttribute("viewBox", `${b.x - 15} ${b.y - 15} ${b.width + 30} ${b.height + 30}`);
    svg.setAttribute("width", "100%"); svg.setAttribute("height", "100%");
    this.pz = window.svgPanZoom ? svgPanZoom(svg, {controlIconsEnabled: true, fit: true, center: true, minZoom: 0.1, maxZoom: 20, dblClickZoomEnabled: false}) : null;
    this.resized?.disconnect();
    if (this.pz) (this.resized = new ResizeObserver(() => { try { if (svg.isConnected && svg.clientWidth) this.pz.resize(); } catch { /* hidden */ } })).observe(this.box);
  }

  // Large enough to read, with the next step in view; "Fit" shows all of it.
  read() {
    if (!this.pz) return;
    this.fit();
    const zoom = this.pz.getSizes().realZoom;
    if (zoom >= 0.75) return;
    this.pz.zoom(this.pz.getZoom() * 0.75 / zoom);
    const {realZoom, width, height} = this.pz.getSizes(), nodes = [...this.model.getTransitions(), ...this.model.getPlaces()];
    const next = this.model.getTransition(this.enabled()[0] ?? "") || nodes[0];
    const left = next.x - width * 0.12 / realZoom;
    // Vertically: the middle of what is in view, but with the next step in it.
    const ys = nodes.filter(n => n.x >= left && n.x <= left + width / realZoom).map(n => n.y), room = (height / 2 - 70) / realZoom;
    const middle = Math.min(Math.max((Math.min(...ys) + Math.max(...ys)) / 2, next.y - room), next.y + room);
    this.pz.pan({x: -left * realZoom, y: height / 2 - middle * realZoom});
  }
  // Brings the next step into view.
  follow() {
    const next = this.model.getTransition(this.enabled()[0] ?? "");
    if (!next || !this.pz) return;
    const {realZoom, width, height} = this.pz.getSizes(), pan = this.pz.getPan();
    const x = next.x * realZoom + pan.x, y = next.y * realZoom + pan.y;
    if (x > 60 && x < width - 60 && y > 40 && y < height - 60) return;
    this.pz.pan({x: width * 0.3 - next.x * realZoom, y: height / 2 - next.y * realZoom});
  }

  fit() { if (this.pz) { this.pz.resize(); this.pz.fit(); this.pz.center(); } }

  // --- token game. A move is {id, key}: the transition, and the branch that is chosen there.
  replay(moves) {
    this.sim = new Petri.BasicSimulation(this.model, new Map(this.weights));
    this.moves = [];
    for (const m of moves) this.move(m);
    this.show();
  }
  move({id, key}) {
    const step = this.steps[id];
    if (step.options.length) {
      for (const o of step.options) this.weights.set(o.key, o.key === key ? 1 : 0);
      this.sim.updateData(new Map(this.weights));
    }
    this.sim.fire(id);
    this.moves.push({id, key});
  }
  fire(id, key) { this.move({id, key}); this.show(); }
  undo() { this.replay(this.moves.slice(0, -1)); }
  enabled() { return this.sim.enabled().map(t => t.id); }
  marking() { return this.sim.simulationModel.getPlaces().filter(p => p.marking).map(p => ({id: p.id, tokens: p.marking})); }
  status() {
    if (this.enabled().length) return "running";
    return this.marking().length && this.marking().every(p => this.ends.has(p.id)) ? "ended" : "stuck";
  }
  show() {
    for (const p of this.sim.simulationModel.getPlaces()) this.places[p.id].updateMarking(p.marking);
    const enabled = new Set(this.enabled());
    for (const [id, g] of Object.entries(this.boxes)) g.classList.toggle("fireable", enabled.has(id));
  }
  select(id) { for (const [other, g] of Object.entries(this.boxes)) g.classList.toggle("selected", other === id); }

  // The steps that fill a place and those that take from it.
  around(place) {
    const label = id => this.steps[id]?.label || id, arcs = this.model.getArcs();
    const before = arcs.filter(a => a.destination.id === place).map(a => label(a.source.id));
    const after = arcs.filter(a => a.source.id === place).map(a => label(a.destination.id));
    return `${[...new Set(before)].join(" or ") || "start"} → ${[...new Set(after)].join(" or ") || "end"}`;
  }

  // What the colours of the steps mean, in rows that fit the width if possible.
  legend(left, top, available) {
    const steps = Object.values(this.steps), keys = Object.entries(this.colours);
    if (steps.some(t => t.auto)) keys.push(["runs automatically", AUTO]);
    if (steps.some(t => !t.auto && !t.roles.length)) keys.push(["no role: anybody", "white"]);
    const add = (parent, tag, attributes) => {
      const el = parent.appendChild(document.createElementNS(SVG, tag));
      for (const [k, v] of Object.entries(attributes)) el.setAttribute(k, v);
      return el;
    };
    const element = document.createElementNS(SVG, "g");
    if (!keys.length) return {element, width: 0, height: 0};
    const pen = document.createElement("canvas").getContext("2d");
    pen.font = "12px Verdana, sans-serif";
    add(element, "text", {x: left, y: top + 12, "font-size": 12, "font-weight": "bold"}).textContent = "Roles";
    let x = 0, y = 22, width = 0;
    for (const [name, colour] of keys) {
      const wide = 22 + pen.measureText(name).width * 1.1;   // some room: the reader may have another font
      if (x && x + wide > available) { x = 0; y += 22; }
      add(element, "rect", {x: left + x, y: top + y, width: 14, height: 14, stroke: "black", fill: colour});
      add(element, "text", {x: left + x + 21, y: top + y + 11.5, "font-size": 12}).textContent = name;
      width = Math.max(width, x + wide);
      x += wide + 18;
    }
    return {element, width, height: y + 14};
  }

  text() {
    const copy = this.svg.cloneNode(true);
    copy.querySelector("#svg-pan-zoom-controls")?.remove();
    copy.querySelector(".svg-pan-zoom_viewport")?.removeAttribute("style");
    copy.querySelector(".svg-pan-zoom_viewport")?.removeAttribute("transform");
    const b = (this.svg.querySelector(".svg-pan-zoom_viewport") || this.svg).getBBox();
    // On white, with what the colours mean underneath.
    const x = b.x - 15, top = b.y + b.height + 25;
    const legend = this.legend(x + 15, top, b.width);
    const width = Math.max(b.width, legend.width) + 30, height = top + legend.height + 15 - (b.y - 15);
    const white = document.createElementNS(SVG, "rect");
    for (const [k, v] of Object.entries({x, y: b.y - 15, width, height, fill: "white"})) white.setAttribute(k, v);
    copy.querySelector("style").after(white);
    copy.append(legend.element);
    copy.setAttribute("viewBox", `${x} ${b.y - 15} ${width} ${height}`);
    copy.setAttribute("width", width); copy.setAttribute("height", height);
    return new XMLSerializer().serializeToString(copy);
  }
}
