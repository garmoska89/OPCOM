// Minimal, dependency-free DOM stub: just enough for opcom-panel.js
// (createElement/NS, shadow root, attributes, classList, events, textContent, queries).

class TextNode {
  constructor(t) { this.nodeType = 3; this.data = String(t); this.parentNode = null; }
  get textContent() { return this.data; }
  set textContent(v) { this.data = String(v); }
}

class ClassList {
  constructor(el) { this.el = el; }
  _set() { return new Set(String(this.el.getAttribute('class') || '').split(/\s+/).filter(Boolean)); }
  _write(s) { this.el.setAttribute('class', [...s].join(' ')); }
  add(c) { const s = this._set(); s.add(c); this._write(s); }
  remove(c) { const s = this._set(); s.delete(c); this._write(s); }
  contains(c) { return this._set().has(c); }
  toggle(c, force) {
    const has = this.contains(c);
    const want = force === undefined ? !has : !!force;
    if (want) this.add(c); else this.remove(c);
    return want;
  }
}

export class Node_ {
  constructor(tag, ns) {
    this.nodeType = 1;
    this.tagName = tag;
    this.namespaceURI = ns || null;
    this.attributes = new Map();
    this.childNodes = [];
    this.parentNode = null;
    this.listeners = new Map();
    this.style = {};
    this.classList = new ClassList(this);
    this.value = '';
    this.disabled = false;
    this._shadow = null;
  }
  get children() { return this.childNodes.filter((c) => c.nodeType === 1); }
  get className() { return this.getAttribute('class') || ''; }
  set className(v) { this.setAttribute('class', v); }
  get hidden() { return this.attributes.has('hidden'); }
  set hidden(v) { if (v) this.attributes.set('hidden', ''); else this.attributes.delete('hidden'); }
  setAttribute(k, v) { this.attributes.set(k, String(v)); }
  getAttribute(k) { return this.attributes.has(k) ? this.attributes.get(k) : null; }
  hasAttribute(k) { return this.attributes.has(k); }
  removeAttribute(k) { this.attributes.delete(k); }
  append(...kids) {
    for (const k of kids) {
      const n = typeof k === 'string' || typeof k === 'number' ? new TextNode(k) : k;
      if (n.parentNode) n.parentNode.childNodes = n.parentNode.childNodes.filter((c) => c !== n);
      n.parentNode = this;
      this.childNodes.push(n);
    }
  }
  replaceChildren(...kids) {
    for (const c of this.childNodes) c.parentNode = null;
    this.childNodes = [];
    this.append(...kids);
  }
  get textContent() { return this.childNodes.map((c) => c.textContent).join(''); }
  set textContent(v) { this.replaceChildren(String(v)); }
  addEventListener(t, fn) { if (!this.listeners.has(t)) this.listeners.set(t, []); this.listeners.get(t).push(fn); }
  removeEventListener(t, fn) { this.listeners.set(t, (this.listeners.get(t) || []).filter((f) => f !== fn)); }
  dispatch(type, extra = {}) {
    const ev = { type, target: this, ...extra };
    for (const fn of this.listeners.get(type) || []) fn(ev);
    return ev;
  }
  click() { return this.dispatch('click'); }
  getBoundingClientRect() { return { left: 0, top: 0, width: 800, height: 400 }; }
  attachShadow() {
    this._shadow = new Node_('#shadow-root');
    this._shadow.activeElement = null;
    this._shadow.host = this;
    return this._shadow;
  }
  get shadowRoot() { return this._shadow; }
  get isConnected() { return true; }

  // supports  tag  .class  [attr]  [attr="v"]  and compounds of them
  _matches(sel) {
    const re = /^([a-zA-Z][\w-]*)?((?:\.[\w-]+)*)((?:\[[^\]]+\])*)$/;
    const m = re.exec(sel);
    if (!m) throw new Error(`unsupported selector ${sel}`);
    if (m[1] && this.tagName.toLowerCase() !== m[1].toLowerCase()) return false;
    for (const c of (m[2] || '').split('.').filter(Boolean)) if (!this.classList.contains(c)) return false;
    for (const a of (m[3] || '').match(/\[[^\]]+\]/g) || []) {
      const mm = /^\[([\w-]+)(?:="?(.*?)"?)?\]$/.exec(a);
      if (!this.attributes.has(mm[1])) return false;
      if (mm[2] !== undefined && this.attributes.get(mm[1]) !== mm[2]) return false;
    }
    return true;
  }
  querySelectorAll(sel) {
    const out = [];
    const walk = (n) => {
      for (const c of n.childNodes) {
        if (c.nodeType !== 1) continue;
        if (c._matches(sel)) out.push(c);
        walk(c);
      }
    };
    walk(this);
    return out;
  }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
}

class HTMLElement_ extends Node_ {
  constructor() { super('opcom-panel'); }
}

const registry = new Map();

export function installDom() {
  globalThis.HTMLElement = HTMLElement_;
  globalThis.customElements = {
    define: (name, cls) => registry.set(name, cls),
    get: (name) => registry.get(name),
  };
  globalThis.document = {
    createElement: (t) => new Node_(t.toUpperCase()),
    createElementNS: (ns, t) => new Node_(t, ns),
    createTextNode: (t) => new TextNode(t),
  };
  return registry;
}

/** Instantiate the registered element the way the browser would. */
export function createPanel() {
  const Cls = registry.get('opcom-panel');
  const el = new Cls();
  return el;
}
