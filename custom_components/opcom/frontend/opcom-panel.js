// opcom-panel.js - OPCOM sidebar panel (standalone custom element, no build step,
// no external cards). Reproduces Opcom_Generic_Dashboard.yaml in three tabs:
//   Control | Price chart | Status
// Pure logic lives in ./opcom-lib.js (unit-tested under Node); this file only
// builds the DOM and wires it to `hass`. All text is set with textContent
// (never innerHTML) so entity values cannot inject markup.

import {
  DASH, COLORS, fmt, fmtState, isOn, isUnknown, toNumber, clampToRange, stepDecimals,
  fmtTimestamp, gaugeModel, formatSchedule, formatHealth, formatPriceSummary,
  buildChartModel, findPoint, formatTooltip, parsePrices,
} from './opcom-lib.js';

// ------------------------------------------------------------------ entity ids
// The ONLY place that names entities. (Ids follow the integration's real slugs.)
const E = {
  prices: 'sensor.opcom_prices',
  schedule: 'sensor.opcom_schedule',
  fetchStatus: 'sensor.opcom_fetch_status',
  currentPrice: 'sensor.opcom_current_price',
  currentPriceKwh: 'sensor.opcom_current_price_kwh',
  todayMin: 'sensor.opcom_today_min',
  todayMax: 'sensor.opcom_today_max',
  todayAvg: 'sensor.opcom_today_average',
  tomorrowMin: 'sensor.opcom_tomorrow_min',
  tomorrowMax: 'sensor.opcom_tomorrow_max',
  windowQueue: 'sensor.opcom_window_queue',
  dischargedSlot: 'sensor.opcom_discharged_slot',
  chargedSlot: 'sensor.opcom_charged_slot',
  tomorrowAvailable: 'binary_sensor.opcom_tomorrow_available',
  isDischarging: 'binary_sensor.opcom_is_discharging',
  isCharging: 'binary_sensor.opcom_is_charging',
  isFetching: 'binary_sensor.opcom_is_fetching',
  autoDischarge: 'switch.opcom_auto_discharge',
  autoCharge: 'switch.opcom_auto_charge',
  notifications: 'switch.opcom_notifications',
  btnRecalc: 'button.opcom_recalculate_now',
  btnFetch: 'button.opcom_fetch_now',
  fetchInterval: 'number.opcom_fetch_interval_min',
  recalcInterval: 'number.opcom_recalc_interval_min',
  cycleStart: 'time.opcom_cycle_start_time',
  chargeTarget: 'number.opcom_charge_target_soc',
  today: [ // Control tab "today" rows
    ['Energy Exported Today', 'sensor.opcom_battery_export_today'],
    ['Energy Imported Today', 'sensor.opcom_battery_import_today'],
    ['Revenue Today', 'sensor.opcom_battery_revenue_today'],
    ['Cost Today', 'sensor.opcom_battery_cost_today'],
    ['Profit Today', 'sensor.opcom_battery_profit_today'],
  ],
  gross: {
    prev: 'button.opcom_gross_money_previous_day',
    next: 'button.opcom_gross_money_next_day',
    today: 'button.opcom_gross_money_today',
    date: 'date.opcom_gross_money_day',
    dayStr: 'sensor.opcom_gross_money_day',
    monthStr: 'sensor.opcom_gross_money_month', // attr days_counted
    dayRows: [
      ['Export', 'sensor.opcom_gross_money_export_kwh'],
      ['Import', 'sensor.opcom_gross_money_import_kwh'],
      ['Revenue', 'sensor.opcom_gross_money_revenue'],
      ['Cost', 'sensor.opcom_gross_money_cost'],
      ['NET', 'sensor.opcom_gross_money_net'],
    ],
    monthRows: [
      ['Export', 'sensor.opcom_gross_money_month_export_kwh'],
      ['Import', 'sensor.opcom_gross_money_month_import_kwh'],
      ['Revenue', 'sensor.opcom_gross_money_month_revenue'],
      ['Cost', 'sensor.opcom_gross_money_month_cost'],
      ['NET', 'sensor.opcom_gross_money_month_net'],
    ],
  },
  // Configuration card: [section title, [[entity_id, label], ...]]
  config: [
    ['Battery', [['number.opcom_battery_capacity_ah', 'Battery Capacity (Ah)']]],
    ['Discharge', [
      ['number.opcom_battery_min_soc', 'Min SoC (%)'],
      ['number.opcom_battery_max_discharge_a', 'Max Discharge (A)'],
      ['number.opcom_min_price_threshold', 'Min Price to Discharge (lei/MWh)'],
      ['number.opcom_discharge_extra_taxes', 'Discharge Extra Taxes (RON/kWh)'],
      ['number.opcom_discharge_tva', 'Discharge TVA (%)'],
    ]],
    ['Charge', [
      ['number.opcom_charge_target_soc', 'Target SoC (%)'],
      ['number.opcom_max_charge_current_a', 'Max Charge Current (A)'],
      ['number.opcom_max_charge_price', 'Max Price to Charge (lei/MWh)'],
      ['number.opcom_charge_extra_taxes', 'Charge Extra Taxes (RON/kWh)'],
      ['number.opcom_charge_tva', 'Charge TVA (%)'],
    ]],
    ['Common', [
      ['time.opcom_cycle_start_time', 'Cycle Start Time'],
      ['number.opcom_recalc_interval_min', 'Recalc Interval (min)'],
      ['number.opcom_fetch_interval_min', 'OPCOM Fetch Interval (min)'],
    ]],
  ],
  // Status tab: key entities list
  statusList: [
    ['Fetch status', 'sensor.opcom_fetch_status'],
    ['Prices (data date)', 'sensor.opcom_prices'],
    ['Current price', 'sensor.opcom_current_price'],
    ['Current price (kWh)', 'sensor.opcom_current_price_kwh'],
    ['Today min', 'sensor.opcom_today_min'],
    ['Today max', 'sensor.opcom_today_max'],
    ['Today average', 'sensor.opcom_today_average'],
    ['Tomorrow min', 'sensor.opcom_tomorrow_min'],
    ['Tomorrow max', 'sensor.opcom_tomorrow_max'],
    ['Tomorrow available', 'binary_sensor.opcom_tomorrow_available'],
    ['Is fetching', 'binary_sensor.opcom_is_fetching'],
    ['Schedule (timestamp)', 'sensor.opcom_schedule'],
    ['Window queue', 'sensor.opcom_window_queue'],
    ['Is discharging', 'binary_sensor.opcom_is_discharging'],
    ['Is charging', 'binary_sensor.opcom_is_charging'],
    ['Discharged slot', 'sensor.opcom_discharged_slot'],
    ['Charged slot', 'sensor.opcom_charged_slot'],
    ['Auto discharge', 'switch.opcom_auto_discharge'],
    ['Auto charge', 'switch.opcom_auto_charge'],
    ['Notifications', 'switch.opcom_notifications'],
    ['Cycle start time', 'time.opcom_cycle_start_time'],
  ],
};

const SVGNS = 'http://www.w3.org/2000/svg';
const TABS = [['control', 'Control'], ['chart', 'Price chart'], ['status', 'Status']];
const LEVEL_COLOR = { ok: COLORS.ok, info: COLORS.info, warn: COLORS.warn, error: COLORS.error, muted: COLORS.muted };

// ------------------------------------------------------------------ DOM helpers
function h(tag, props = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v === null || v === undefined || v === false) continue;
    if (k === 'class') el.className = v;
    else if (k === 'text') el.textContent = v;
    else if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? '' : String(v));
  }
  for (const c of kids.flat()) if (c !== null && c !== undefined) el.append(c);
  return el;
}

function s(tag, attrs = {}, ...kids) {
  const el = document.createElementNS(SVGNS, tag);
  for (const [k, v] of Object.entries(attrs)) if (v !== null && v !== undefined) el.setAttribute(k, String(v));
  for (const c of kids.flat()) if (c !== null && c !== undefined) el.append(c);
  return el;
}

// ------------------------------------------------------------------ styles
const STYLE = `
:host { display:block; background:var(--primary-background-color); color:var(--primary-text-color);
  font-family:var(--paper-font-body1_-_font-family, Roboto, sans-serif); min-height:100%; }
* { box-sizing:border-box; }
[hidden] { display:none !important; }
header { display:flex; align-items:center; gap:16px; padding:8px 16px; flex-wrap:wrap;
  background:var(--app-header-background-color, var(--primary-color)); color:var(--app-header-text-color, #fff); }
header h1 { font-size:20px; margin:0; font-weight:500; }
.tabs { display:flex; gap:4px; }
.tab { background:none; border:0; border-bottom:3px solid transparent; color:inherit; opacity:.75;
  padding:10px 14px; font:inherit; cursor:pointer; }
.tab.active { opacity:1; border-bottom-color:currentColor; }
main { padding:16px; max-width:1800px; margin:0 auto; }
.grid { display:grid; gap:16px; grid-template-columns:1fr; align-items:start; }
@media (min-width:760px)  { :host(:not(.narrow)) .grid { grid-template-columns:repeat(2,1fr); } }
@media (min-width:1100px) { :host(:not(.narrow)) .grid { grid-template-columns:repeat(3,1fr); } }
@media (min-width:1500px) { :host(:not(.narrow)) .grid { grid-template-columns:repeat(4,1fr); } }
.card { background:var(--card-background-color, #fff); border-radius:var(--ha-card-border-radius, 12px);
  box-shadow:var(--ha-card-box-shadow, 0 2px 1px -1px rgba(0,0,0,.2), 0 1px 1px 0 rgba(0,0,0,.14), 0 1px 3px 0 rgba(0,0,0,.12));
  padding:12px 16px; overflow:hidden; }
.card.wide { grid-column:1 / -1; }
.card h2 { font-size:16px; margin:0 0 8px; font-weight:500; }
.card h3 { font-size:13px; margin:12px 0 4px; text-transform:uppercase; letter-spacing:.04em;
  color:var(--secondary-text-color); font-weight:500; }
.muted { color:var(--secondary-text-color); }
.small { font-size:12px; }
.row { display:flex; align-items:center; justify-content:space-between; gap:8px; padding:5px 0;
  border-bottom:1px solid var(--divider-color, rgba(127,127,127,.2)); min-height:32px; }
.row:last-child { border-bottom:0; }
.row .label { flex:1 1 auto; min-width:0; }
.row .value { font-variant-numeric:tabular-nums; text-align:right; }
.row .eid { display:block; font-size:11px; color:var(--secondary-text-color); }
.line { line-height:1.5; }
.badge { display:inline-block; padding:1px 8px; border-radius:10px; color:#fff; font-size:12px; font-weight:600; margin-right:6px; }
.side { margin-top:8px; padding-top:8px; border-top:1px solid var(--divider-color, rgba(127,127,127,.3)); }
.side .title { font-weight:700; }
.btns { display:flex; gap:8px; flex-wrap:wrap; margin:8px 0; }
button.btn { background:var(--primary-color); color:var(--text-primary-color, #fff); border:0; border-radius:18px;
  padding:7px 14px; font:inherit; font-size:13px; cursor:pointer; display:inline-flex; align-items:center; gap:6px; }
button.btn.secondary { background:transparent; color:var(--primary-color); border:1px solid var(--primary-color); }
button.btn:disabled { opacity:.45; cursor:default; }
button.sw { width:42px; height:22px; border-radius:11px; border:0; padding:0; position:relative; cursor:pointer;
  background:var(--disabled-text-color, #bdbdbd); flex:0 0 auto; }
button.sw::after { content:''; position:absolute; top:2px; left:2px; width:18px; height:18px; border-radius:50%;
  background:#fff; transition:left .15s; }
button.sw.on { background:var(--primary-color); }
button.sw.on::after { left:22px; }
button.sw:disabled { opacity:.45; cursor:default; }
input { font:inherit; color:var(--primary-text-color); background:var(--secondary-background-color, transparent);
  border:1px solid var(--divider-color, #888); border-radius:6px; padding:4px 6px; }
input[type=number] { width:96px; text-align:right; }
input:invalid { border-color:var(--error-color, #db4437); }
.ind { display:inline-block; width:14px; text-align:center; font-size:13px; }
.ind.ok { color:${COLORS.ok}; } .ind.err { color:${COLORS.error}; }
.gaugebox { text-align:center; }
.gaugebox svg { width:100%; max-width:260px; }
.stat { font-size:13px; }
.chartwrap { position:relative; }
.chartwrap svg { width:100%; height:auto; display:block; touch-action:pan-y; }
.tip { position:absolute; pointer-events:none; background:var(--card-background-color, #fff); color:var(--primary-text-color);
  border:1px solid var(--divider-color, #888); border-radius:6px; padding:4px 8px; font-size:12px; white-space:nowrap;
  box-shadow:0 2px 6px rgba(0,0,0,.3); transform:translate(-50%,-110%); }
.legend { display:flex; gap:14px; flex-wrap:wrap; font-size:12px; margin:6px 0; }
.legend i { display:inline-block; width:12px; height:12px; border-radius:2px; margin-right:4px; vertical-align:-1px; }
.summary .big { font-size:1.8em; font-weight:700; }
.summary span.g { margin-left:14px; }
svg text { fill:var(--secondary-text-color); font-size:11px; }
svg .gridline { stroke:var(--divider-color, rgba(127,127,127,.35)); stroke-width:1; }
`;

// ------------------------------------------------------------------ the element
class OpcomPanel extends HTMLElement {
  constructor() {
    super();
    this._hass = null;
    this._narrow = false;
    this._tab = 'control';
    this._upd = [];        // updaters run on every hass update (cheap, in place)
    this._lists = {};      // dynamic-list signatures
    this._chartSig = '';
    this._timer = null;
    this._built = false;
    this.attachShadow({ mode: 'open' });
  }

  // ---- HA panel contract
  set hass(v) { this._hass = v; if (!this._built) this._build(); this._update(); }
  get hass() { return this._hass; }
  set narrow(v) {
    this._narrow = !!v;
    if (this.classList) this.classList.toggle('narrow', this._narrow);
    if (this._built) { this._chartSig = ''; this._update(); }
  }
  get narrow() { return this._narrow; }
  set route(v) { this._route = v; }
  set panel(v) { this._panel = v; }

  connectedCallback() {
    if (!this._built && this._hass) this._build();
    // keep the "Now" line moving without hass updates
    this._timer = setInterval(() => this._updateNow(), 60000);
    if (this._timer && this._timer.unref) this._timer.unref();
  }
  disconnectedCallback() { clearInterval(this._timer); this._timer = null; }

  // ---- state access (all tolerate missing entities)
  _st(id) { return this._hass && this._hass.states ? this._hass.states[id] : undefined; }
  _val(id) { const o = this._st(id); return o ? o.state : undefined; }
  _attrs(id) { const o = this._st(id); return (o && o.attributes) || {}; }
  _tz() { return (this._hass && this._hass.config && this._hass.config.time_zone) || undefined; }

  _call(domain, service, data) {
    try { return Promise.resolve(this._hass.callService(domain, service, data)); }
    catch (e) { return Promise.reject(e); }
  }

  // ---- tiny bindings: element + function evaluated on each update
  _bindText(el, fn) {
    this._upd.push(() => {
      let v; try { v = fn(); } catch (e) { v = DASH; }
      if (el._v !== v) { el._v = v; el.textContent = v; }
    });
    return el;
  }
  _bindShow(el, fn) {
    this._upd.push(() => { let v = false; try { v = !!fn(); } catch (e) { /* hidden */ } if (el.hidden === v) el.hidden = !v; });
    return el;
  }
  /** Re-render `host` only when sigFn() changes. */
  _bindList(key, host, sigFn, renderFn) {
    this._upd.push(() => {
      let sig; try { sig = JSON.stringify(sigFn()); } catch (e) { sig = 'err'; }
      if (this._lists[key] === sig) return;
      this._lists[key] = sig;
      host.replaceChildren();
      try { renderFn(host); } catch (e) { host.textContent = DASH; }
    });
    return host;
  }

  _icon(name) {
    const reg = typeof customElements !== 'undefined' && customElements.get && customElements.get('ha-icon');
    if (reg && name) return h('ha-icon', { icon: name });
    return null; // graceful fallback: no icon
  }

  _flash(ind, ok) {
    ind.textContent = ok ? '\u2713' : '\u2717';
    ind.className = `ind ${ok ? 'ok' : 'err'}`;
    const t = setTimeout(() => { ind.textContent = ''; ind.className = 'ind'; }, 2500);
    if (t && t.unref) t.unref();
  }

  // ---- reusable widgets
  _button(label, id, onClick, secondary = false) {
    const ind = h('span', { class: 'ind' });
    const b = h('button', { class: `btn${secondary ? ' secondary' : ''}`, 'data-id': id, type: 'button' },
      this._icon(null), label, ind);
    b.addEventListener('click', () => onClick().then(() => this._flash(ind, true), () => this._flash(ind, false)));
    return b;
  }

  _pressButton(label, entityId, id) {
    const b = this._button(label, id, () => this._call('button', 'press', { entity_id: entityId }));
    this._upd.push(() => { b.disabled = !this._st(entityId) || this._val(entityId) === 'unavailable'; });
    return b;
  }

  _toggle(label, entityId, id) {
    const ind = h('span', { class: 'ind' });
    const sw = h('button', { class: 'sw', role: 'switch', type: 'button', 'data-id': id, 'aria-checked': 'false' });
    sw.addEventListener('click', () => {
      const on = isOn(this._st(entityId));
      this._call('switch', on ? 'turn_off' : 'turn_on', { entity_id: entityId })
        .then(() => this._flash(ind, true), () => this._flash(ind, false));
    });
    this._upd.push(() => {
      const o = this._st(entityId);
      const on = isOn(o);
      sw.classList.toggle('on', on);
      sw.setAttribute('aria-checked', on ? 'true' : 'false');
      sw.disabled = !o || o.state === 'unavailable';
    });
    return h('div', { class: 'row' }, h('span', { class: 'label', text: label }), ind, sw);
  }

  _valueRow(label, entityId, id) {
    const v = h('span', { class: 'value', 'data-id': id });
    this._bindText(v, () => fmtState(this._st(entityId)));
    return h('div', { class: 'row' }, h('span', { class: 'label', text: label }), v);
  }

  /** Editable number row: min/max/step from the entity; commit on change/Enter. */
  _numberRow(entityId, label) {
    const input = h('input', { type: 'number', 'data-id': `num:${entityId}`, inputmode: 'decimal' });
    const ind = h('span', { class: 'ind' });
    input._dirty = false;
    input.addEventListener('input', () => { input._dirty = true; });
    const commit = () => {
      const o = this._st(entityId);
      const raw = toNumber(input.value);
      if (Number.isNaN(raw) || !o) { input._dirty = false; this._flash(ind, false); this._syncNumber(input, entityId, true); return; }
      const value = clampToRange(raw, o.attributes);
      input.value = String(value);
      this._call('number', 'set_value', { entity_id: entityId, value })
        .then(() => { input._dirty = false; this._flash(ind, true); }, () => { input._dirty = false; this._flash(ind, false); });
    };
    input.addEventListener('change', commit);
    input.addEventListener('keydown', (e) => { if (e.key === 'Enter') commit(); });
    this._upd.push(() => this._syncNumber(input, entityId, false));
    return h('div', { class: 'row' }, h('span', { class: 'label', text: label }), input, ind);
  }

  _syncNumber(input, entityId, force) {
    const o = this._st(entityId);
    input.disabled = !o || o.state === 'unavailable';
    if (!o) return;
    const a = o.attributes || {};
    for (const k of ['min', 'max', 'step']) {
      if (!isUnknown(a[k]) && input.getAttribute(k) !== String(a[k])) input.setAttribute(k, String(a[k]));
    }
    const focused = this.shadowRoot.activeElement === input;
    if (!force && (input._dirty || focused)) return; // never overwrite what the user is typing
    const n = toNumber(o.state);
    const text = Number.isNaN(n) ? '' : n.toFixed(Math.min(stepDecimals(a.step), 6)).replace(/(\.\d*?)0+$/, '$1').replace(/\.$/, '');
    if (input.value !== text) input.value = text;
  }

  /** Generic <input type=time|date> bound to a service. */
  _timeDateRow(entityId, label, kind) {
    const isTime = kind === 'time';
    const input = h('input', { type: kind, 'data-id': `${kind}:${entityId}` });
    const ind = h('span', { class: 'ind' });
    input._dirty = false;
    input.addEventListener('input', () => { input._dirty = true; });
    input.addEventListener('change', () => {
      if (!input.value) { input._dirty = false; return; }
      const data = isTime ? { entity_id: entityId, time: `${input.value.slice(0, 5)}:00` } : { entity_id: entityId, date: input.value };
      this._call(kind, 'set_value', data)
        .then(() => { input._dirty = false; this._flash(ind, true); }, () => { input._dirty = false; this._flash(ind, false); });
    });
    this._upd.push(() => {
      const o = this._st(entityId);
      input.disabled = !o || o.state === 'unavailable';
      if (input._dirty || this.shadowRoot.activeElement === input) return;
      const v = !o || isUnknown(o.state) ? '' : (isTime ? String(o.state).slice(0, 5) : String(o.state).slice(0, 10));
      if (input.value !== v) input.value = v;
    });
    return h('div', { class: 'row' }, h('span', { class: 'label', text: label }), input, ind);
  }

  // ------------------------------------------------------------------ build
  _build() {
    this._built = true;
    const root = this.shadowRoot;
    root.replaceChildren(h('style', { text: STYLE }));

    this._tabBtns = {};
    const tabs = h('div', { class: 'tabs', role: 'tablist' });
    for (const [id, label] of TABS) {
      const b = h('button', { class: 'tab', type: 'button', role: 'tab', 'data-id': `tab:${id}`, text: label });
      b.addEventListener('click', () => this._setTab(id));
      this._tabBtns[id] = b;
      tabs.append(b);
    }
    root.append(h('header', {}, h('h1', { text: 'OPCOM' }), tabs));

    this._views = {
      control: this._buildControl(),
      chart: this._buildChart(),
      status: this._buildStatus(),
    };
    root.append(h('main', {}, Object.values(this._views)));
    this._setTab(this._tab);
  }

  _setTab(id) {
    this._tab = id;
    for (const [k, b] of Object.entries(this._tabBtns)) {
      b.classList.toggle('active', k === id);
      b.setAttribute('aria-selected', k === id ? 'true' : 'false');
    }
    for (const [k, v] of Object.entries(this._views)) v.hidden = k !== id;
    this._update();
  }

  // ---- view 1: Control -------------------------------------------------------
  _buildControl() {
    const view = h('div', { class: 'grid', 'data-id': 'view:control' });

    // Battery gauge
    const gTrack = s('path', { fill: 'none', 'stroke-width': 14, 'stroke-linecap': 'round', stroke: 'var(--divider-color, #ccc)' });
    const gValue = s('path', { fill: 'none', 'stroke-width': 14, 'stroke-linecap': 'round', 'data-id': 'gauge-value' });
    const gNeedle = s('line', { 'stroke-width': 3, 'stroke-linecap': 'round', stroke: 'var(--primary-text-color)' });
    const gText = s('text', { x: 100, y: 92, 'text-anchor': 'middle', 'data-id': 'gauge-text', style: 'font-size:26px;font-weight:700;fill:var(--primary-text-color)' });
    const svg = s('svg', { viewBox: '0 0 200 120' }, gTrack, gValue, gNeedle, gText);
    this._upd.push(() => {
      const g = gaugeModel(this._attrs(E.schedule).current_soc);
      gTrack.setAttribute('d', g.track);
      gValue.setAttribute('d', g.value);
      gValue.setAttribute('stroke', g.color);
      gValue.setAttribute('data-color', g.color);
      gText.textContent = g.text;
      if (g.needle) {
        for (const [k, v] of Object.entries(g.needle)) gNeedle.setAttribute(k, String(v));
        gNeedle.removeAttribute('hidden');
      } else gNeedle.setAttribute('hidden', '');
    });
    view.append(h('div', { class: 'card gaugebox' },
      h('h2', { text: 'Battery' }), svg,
      this._bindText(h('div', { class: 'stat', 'data-id': 'gauge-voltage' }), () => `${fmt(this._attrs(E.schedule).battery_voltage)} V`)));

    // Schedule
    const health = h('div', { class: 'line', 'data-id': 'health-line' });
    this._upd.push(() => {
      const hl = this._health();
      const t = hl.text;
      if (health._v !== t) { health._v = t; health.textContent = t; }
      health.style.color = LEVEL_COLOR[hl.level] || '';
    });
    const batt = this._bindText(h('div', { class: 'line', 'data-id': 'battery-line' }), () => this._m.sched.battery);
    const bDis = this._bindShow(h('span', { class: 'badge', style: `background:${COLORS.error}`, text: 'DISCHARGING NOW', 'data-id': 'badge-discharging' }), () => this._m.sched.discharging);
    const bChg = this._bindShow(h('span', { class: 'badge', style: `background:${COLORS.charge}`, text: 'CHARGING NOW', 'data-id': 'badge-charging' }), () => this._m.sched.charging);
    const sides = h('div', { 'data-id': 'schedule-sides' });
    this._bindList('sides', sides, () => this._m.sched.sides, (host) => {
      for (const sd of this._m.sched.sides) {
        const box = h('div', { class: 'side', 'data-id': `side:${sd.kind}`, style: `color:${sd.color}` });
        box.append(h('div', {}, h('span', { class: 'title', text: sd.title }), ' ', h('span', { text: sd.titleExtra })));
        for (const l of sd.lines) box.append(h('div', { class: 'line', 'data-id': 'period', text: l }));
        if (sd.total) box.append(h('div', { class: 'line', style: 'font-weight:700', 'data-id': 'total', text: sd.total }));
        if (sd.note) box.append(h('div', { class: 'line', 'data-id': 'note', text: sd.note }));
        host.append(box);
      }
    });
    view.append(h('div', { class: 'card' }, h('h2', { text: 'OPCOM Battery Schedule' }), health, batt, h('div', {}, bDis, bChg), sides));

    // Controls: toggles, buttons, today rows
    view.append(h('div', { class: 'card' },
      h('h2', { text: 'Controls' }),
      this._toggle('Auto Discharge', E.autoDischarge, 'sw:auto_discharge'),
      this._toggle('Auto Charge', E.autoCharge, 'sw:auto_charge'),
      this._toggle('Notifications', E.notifications, 'sw:notifications'),
      h('div', { class: 'btns' },
        this._pressButton('Recalculate Now', E.btnRecalc, 'btn:recalculate'),
        this._pressButton('Fetch OPCOM Now', E.btnFetch, 'btn:fetch')),
      h('h3', { text: 'Today' }),
      E.today.map(([l, id]) => this._valueRow(l, id, `val:${id}`))));

    // Configuration
    const cfg = h('div', { class: 'card', 'data-id': 'card:config' }, h('h2', { text: 'OPCOM Battery Configuration' }));
    for (const [title, fields] of E.config) {
      cfg.append(h('h3', { text: title }));
      for (const [id, label] of fields) {
        cfg.append(id.startsWith('time.') ? this._timeDateRow(id, label, 'time') : this._numberRow(id, label));
      }
    }
    view.append(cfg);

    // Gross money
    const dayTitle = this._bindText(h('h3', { 'data-id': 'gm-day-title' }), () => `Day report \u2014 ${fmt(this._val(E.gross.dayStr))}`);
    const monthTitle = this._bindText(h('h3', { 'data-id': 'gm-month-title' }), () => {
      const n = this._attrs(E.gross.monthStr).days_counted;
      return `Month report \u2014 ${fmt(this._val(E.gross.monthStr))} (${fmt(n, '0')} day(s))`;
    });
    view.append(h('div', { class: 'card', 'data-id': 'card:gross' },
      h('h2', { text: 'OPCOM Gross Money' }),
      h('div', { class: 'btns' },
        this._pressButton('\u2039 Prev', E.gross.prev, 'btn:gm-prev'),
        this._pressButton('Today', E.gross.today, 'btn:gm-today'),
        this._pressButton('Next \u203A', E.gross.next, 'btn:gm-next')),
      this._timeDateRow(E.gross.date, 'Day', 'date'),
      dayTitle, E.gross.dayRows.map(([l, id]) => this._valueRow(l, id, `val:${id}`)),
      monthTitle, E.gross.monthRows.map(([l, id]) => this._valueRow(l, id, `val:${id}`))));
    return view;
  }

  // ---- view 2: Price chart ---------------------------------------------------
  _buildChart() {
    const view = h('div', { 'data-id': 'view:chart' });
    const sum = h('div', { class: 'summary', 'data-id': 'price-summary' });
    this._bindList('summary', sum, () => this._m.summary, (host) => {
      const m = this._m.summary;
      host.append(h('span', { class: 'big', text: m.current }), ' ', h('span', { text: m.unit }),
        h('span', { class: 'g', style: `color:${COLORS.today}`, text: `\u25BC ${m.today.min} \u25B2 ${m.today.max}  \u00D8 ${m.today.avg}` }));
      if (m.tomorrow) host.append(h('span', { class: 'g', style: `color:${COLORS.tomorrow}`, text: `\u25BC ${m.tomorrow.min} \u25B2 ${m.tomorrow.max}` }));
      if (m.revenue !== null) host.append(h('span', { class: 'g', style: `color:${COLORS.discharge}`, text: `\u26A1 ~${m.revenue} lei` }));
    });
    this._legend = h('div', { class: 'legend', 'data-id': 'chart-legend' });
    this._chartHost = h('div', { class: 'chartwrap', 'data-id': 'chart' });
    this._tip = h('div', { class: 'tip', hidden: true, 'data-id': 'chart-tip' });
    view.append(h('div', { class: 'card wide' },
      h('h2', { text: 'OPCOM Electricity Prices (PZU 15-min)' }), sum, this._legend, this._chartHost));
    return view;
  }

  _chartInput() {
    const pa = this._attrs(E.prices);
    const sa = this._attrs(E.schedule);
    return {
      tz: this._tz(),
      width: this._narrow ? 640 : 960,
      height: this._narrow ? 360 : 380,
      today: { date: pa.today_date, prices: pa.today_prices, apex: pa.apex_today },
      tomorrow: { date: pa.tomorrow_date, prices: pa.tomorrow_prices, apex: pa.apex_tomorrow },
      discharge: { on: isOn(this._st(E.autoDischarge)), block: sa.discharge },
      charge: { on: isOn(this._st(E.autoCharge)), block: sa.charge },
    };
  }

  _renderChartIfNeeded() {
    if (this._tab !== 'chart') return;
    const input = this._chartInput();
    const sig = JSON.stringify(input);
    if (sig === this._chartSig) return;
    this._chartSig = sig;
    input.nowMs = Date.now();
    const m = buildChartModel(input);
    this._chartModel = m;
    const { plot } = m;

    const svg = s('svg', { viewBox: `0 0 ${m.width} ${m.height}`, 'data-id': 'chart-svg', role: 'img', 'aria-label': 'OPCOM prices' });
    for (const t of m.yTicks) {
      svg.append(s('line', { class: 'gridline', x1: plot.x, x2: plot.x + plot.w, y1: t.y, y2: t.y }),
        s('text', { x: plot.x - 6, y: t.y + 4, 'text-anchor': 'end' }, document.createTextNode(String(t.value))));
    }
    svg.append(s('text', { x: 12, y: plot.y + 4, 'text-anchor': 'start' }, document.createTextNode('lei/MWh')));
    for (const t of m.xTicks) {
      svg.append(s('line', { class: 'gridline', x1: t.x, x2: t.x, y1: plot.y, y2: plot.y + plot.h, 'stroke-dasharray': t.dayLabel ? '' : '2 4' }),
        s('text', { x: t.x, y: plot.y + plot.h + 14, 'text-anchor': 'middle' }, document.createTextNode(t.label)));
      if (t.dayLabel) svg.append(s('text', { x: t.x + 3, y: plot.y + plot.h + 28, 'text-anchor': 'start' }, document.createTextNode(t.dayLabel)));
    }
    for (const w of m.windows) {
      svg.append(s('rect', { 'data-id': `win-${w.kind}`, 'data-day': w.day, x: w.x, y: w.y, width: w.w, height: w.h, fill: w.color, 'fill-opacity': 0.25, stroke: w.color, 'stroke-opacity': 0.6 }));
    }
    svg.append(s('line', { 'data-id': 'zero-line', x1: plot.x, x2: plot.x + plot.w, y1: m.zeroY, y2: m.zeroY, stroke: 'var(--secondary-text-color)', 'stroke-width': 1 }));
    for (const sr of m.series) {
      svg.append(s('path', { 'data-id': `area-${sr.id}`, d: sr.area, fill: sr.color, 'fill-opacity': 0.1, stroke: 'none' }),
        s('path', { 'data-id': `path-${sr.id}`, d: sr.path, fill: 'none', stroke: sr.color, 'stroke-width': 2, 'stroke-linejoin': 'round' }));
    }
    this._nowLine = s('line', { 'data-id': 'now-line', y1: plot.y, y2: plot.y + plot.h, stroke: COLORS.now, 'stroke-width': 1.5, 'stroke-dasharray': '5 3' });
    this._nowText = s('text', { 'data-id': 'now-label', y: plot.y + 10, style: `fill:${COLORS.now}` }, document.createTextNode('Now'));
    this._hoverLine = s('line', { 'data-id': 'hover-line', y1: plot.y, y2: plot.y + plot.h, stroke: 'var(--primary-text-color)', 'stroke-width': 1, hidden: '' });
    svg.append(this._nowLine, this._nowText, this._hoverLine);
    this._updateNow();

    const move = (ev) => {
      const r = svg.getBoundingClientRect();
      if (!r || !r.width) return;
      const x = ((ev.clientX - r.left) / r.width) * m.width;
      const hit = findPoint(m, x);
      if (!hit) return this._hideTip();
      this._tip.textContent = formatTooltip(m, hit);
      this._tip.hidden = false;
      this._tip.style.left = `${(((hit.point.x + hit.point.xEnd) / 2) / m.width) * 100}%`;
      this._tip.style.top = `${((hit.point.y === null ? plot.y + plot.h / 2 : hit.point.y) / m.height) * 100}%`;
      const hx = String((hit.point.x + hit.point.xEnd) / 2);
      this._hoverLine.setAttribute('x1', hx); this._hoverLine.setAttribute('x2', hx);
      this._hoverLine.removeAttribute('hidden');
    };
    svg.addEventListener('pointermove', move);
    svg.addEventListener('pointerdown', move);
    svg.addEventListener('pointerleave', () => this._hideTip());

    this._chartHost.replaceChildren(svg, this._tip);
    this._hideTip();
    this._legend.replaceChildren(
      ...m.series.map((sr) => h('span', {}, h('i', { style: `background:${sr.color}` }), `${sr.label} (${sr.date})`)),
      ...(m.windows.some((w) => w.kind === 'discharge') ? [h('span', {}, h('i', { style: `background:${COLORS.discharge}` }), 'Discharge')] : []),
      ...(m.windows.some((w) => w.kind === 'charge') ? [h('span', {}, h('i', { style: `background:${COLORS.charge}` }), 'Charge')] : []),
      h('span', {}, h('i', { style: `background:${COLORS.now}` }), 'Now'),
      ...(m.hasData ? [] : [h('span', { class: 'muted', text: 'No price data yet' })]));
  }

  _hideTip() {
    if (this._tip) this._tip.hidden = true;
    if (this._hoverLine) this._hoverLine.setAttribute('hidden', '');
  }

  _updateNow() {
    const m = this._chartModel;
    if (!m || !this._nowLine) return;
    const now = Date.now();
    const inside = now >= m.t0 && now <= m.t1;
    const x = m.plot.x + ((now - m.t0) / (m.t1 - m.t0)) * m.plot.w;
    for (const el of [this._nowLine, this._nowText]) {
      if (inside) el.removeAttribute('hidden'); else el.setAttribute('hidden', '');
    }
    this._nowLine.setAttribute('x1', String(x)); this._nowLine.setAttribute('x2', String(x));
    this._nowText.setAttribute('x', String(Math.min(x + 3, m.plot.x + m.plot.w - 24)));
  }

  // ---- view 3: Status --------------------------------------------------------
  _buildStatus() {
    const view = h('div', { class: 'grid', 'data-id': 'view:status' });

    // fetch health
    const health = h('div', { class: 'line', style: 'font-weight:700', 'data-id': 'status-health' });
    this._upd.push(() => {
      const hl = this._health();
      if (health._v !== hl.text) { health._v = hl.text; health.textContent = hl.text; }
      health.style.color = LEVEL_COLOR[hl.level] || '';
    });
    const fa = () => this._attrs(E.fetchStatus);
    const mins = (id) => (isUnknown(this._val(id)) ? DASH : `${this._val(id)} min`);
    const kv = (label, fn, id) => {
      const v = h('span', { class: 'value', 'data-id': id });
      this._bindText(v, fn);
      return h('div', { class: 'row' }, h('span', { class: 'label', text: label }), v);
    };
    view.append(h('div', { class: 'card' }, h('h2', { text: 'OPCOM Fetch Health' }), health,
      kv('Probe status', () => fmt(this._val(E.fetchStatus)), 'st:status'),
      kv('Last success', () => fmtTimestamp(fa().last_success, this._tz()), 'st:last_success'),
      kv('Last fetch', () => fmtTimestamp(fa().last_fetch, this._tz()), 'st:last_fetch'),
      kv('Feed date', () => fmt(fa().feed_date), 'st:feed_date'),
      kv('Fetching now', () => (fa().fetching === true || isOn(this._st(E.isFetching)) ? 'yes' : isUnknown(fa().fetching) && !this._st(E.isFetching) ? DASH : 'no'), 'st:fetching'),
      kv('Tomorrow available', () => (this._st(E.tomorrowAvailable) ? (isOn(this._st(E.tomorrowAvailable)) ? 'yes (latched)' : 'not yet') : DASH), 'st:tomorrow'),
      kv('OPCOM fetch every', () => mins(E.fetchInterval), 'st:fetch_interval'),
      kv('Battery recalc every', () => mins(E.recalcInterval), 'st:recalc_interval'),
      h('div', { class: 'btns' },
        this._pressButton('Recalculate Now', E.btnRecalc, 'status-btn:recalculate'),
        this._pressButton('Fetch OPCOM Now', E.btnFetch, 'status-btn:fetch'))));

    // inverter info (brand/device are not exposed as entities)
    const sa = () => this._attrs(E.schedule);
    const side = (k) => { const b = sa()[k]; return b ? `${fmt(b.status)}${b.windows_count !== undefined ? ` (${b.windows_count} windows)` : ''}` : DASH; };
    view.append(h('div', { class: 'card', 'data-id': 'card:inverter' }, h('h2', { text: 'Inverter / schedule' }),
      h('div', { class: 'muted small', text: 'Inverter brand and device are configured in the integration options and are not exposed as entities; showing what the schedule sensor reports.' }),
      kv('Battery SoC', () => `${fmt(sa().current_soc)} %`, 'inv:soc'),
      kv('Battery voltage', () => `${fmt(sa().battery_voltage)} V`, 'inv:voltage'),
      kv('Schedule time', () => fmt(sa().timestamp), 'inv:timestamp'),
      kv('Cycle', () => fmt(sa().cycle), 'inv:cycle'),
      kv('Discharge plan', () => side('discharge'), 'inv:discharge'),
      kv('Charge plan', () => side('charge'), 'inv:charge')));

    // key entities
    const list = h('div', { class: 'card wide', 'data-id': 'card:entities' }, h('h2', { text: 'OPCOM entities' }));
    for (const [label, id] of E.statusList) {
      const v = h('span', { class: 'value', 'data-id': `ent:${id}` });
      this._bindText(v, () => fmtState(this._st(id)));
      list.append(h('div', { class: 'row' }, h('span', { class: 'label' }, label, h('span', { class: 'eid', text: id })), v));
    }
    view.append(list);
    return view;
  }

  // ------------------------------------------------------------------ model + update
  _health() {
    const fa = this._attrs(E.fetchStatus);
    const ts = Date.parse(fa.last_success);
    return formatHealth({
      status: this._val(E.fetchStatus),
      fetching: fa.fetching === true || isOn(this._st(E.isFetching)),
      tomorrowAvailable: isOn(this._st(E.tomorrowAvailable)),
      lastSuccessMs: Number.isNaN(ts) ? NaN : ts,
      fetchIntervalMin: this._val(E.fetchInterval),
      nowMs: Date.now(),
    });
  }

  _computeModel() {
    const sa = this._attrs(E.schedule);
    const autoD = isOn(this._st(E.autoDischarge));
    const autoC = isOn(this._st(E.autoCharge));
    const disch = sa.discharge;
    return {
      sched: formatSchedule({
        attrs: { ...sa, timestamp: isUnknown(sa.timestamp) ? undefined : fmtTimestamp(sa.timestamp, this._tz()) },
        autoDischarge: autoD, autoCharge: autoC,
        isDischarging: isOn(this._st(E.isDischarging)), isCharging: isOn(this._st(E.isCharging)),
        targetSoc: this._val(E.chargeTarget),
      }),
      summary: formatPriceSummary({
        currentKwh: this._val(E.currentPriceKwh),
        todayMin: this._val(E.todayMin), todayMax: this._val(E.todayMax), todayAvg: this._val(E.todayAvg),
        tomorrowAvailable: isOn(this._st(E.tomorrowAvailable)),
        tomorrowMin: this._val(E.tomorrowMin), tomorrowMax: this._val(E.tomorrowMax),
        autoDischarge: autoD,
        dischargeRevenue: disch ? disch.total_revenue_lei : undefined,
      }),
    };
  }

  _update() {
    if (!this._built || !this._hass) return;
    try { this._m = this._computeModel(); } catch (e) { return; }
    for (const u of this._upd) {
      try { u(); } catch (e) { /* one broken widget must not stop the others */ }
    }
    try { this._renderChartIfNeeded(); } catch (e) { /* chart is optional */ }
  }
}

if (!customElements.get('opcom-panel')) customElements.define('opcom-panel', OpcomPanel);
export { OpcomPanel, E };
