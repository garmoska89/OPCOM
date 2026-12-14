import { test, before } from 'node:test';
import assert from 'node:assert/strict';

import { installDom, createPanel } from './dom-stub.mjs';
import { makeStates, makeHass, st, slotsOfDay, DISCHARGE_OK, CHARGE_OK } from './fixtures.mjs';

installDom();
let mod;
before(async () => {
  mod = await import('../custom_components/opcom/frontend/opcom-panel.js');
});

const flush = () => new Promise((r) => setImmediate(r));

function mount(over = {}, { narrow = false } = {}) {
  const calls = [];
  const states = makeStates(over);
  const panel = createPanel();
  panel.narrow = narrow;
  panel.route = { path: '' };
  panel.panel = { config: {} };
  panel.hass = makeHass(states, calls);
  panel.connectedCallback();
  return { panel, calls, states, root: panel.shadowRoot };
}
const q = (root, id) => root.querySelector(`[data-id="${id}"]`);
const all = (root, id) => root.querySelectorAll(`[data-id="${id}"]`);
const tab = async (root, id) => { q(root, `tab:${id}`).click(); await flush(); };

test('element is registered and has the HA panel contract', () => {
  assert.ok(globalThis.customElements.get('opcom-panel'));
  const { panel } = mount();
  assert.ok(panel.shadowRoot);
  for (const k of ['hass', 'narrow']) assert.ok(k in panel);
  panel.disconnectedCallback();
});

test('renders three tabs; Control is the default view', () => {
  const { root, panel } = mount();
  const labels = ['control', 'chart', 'status'].map((id) => q(root, `tab:${id}`).textContent);
  assert.deepEqual(labels, ['Control', 'Price chart', 'Status']);
  assert.equal(q(root, 'view:control').hidden, false);
  assert.equal(q(root, 'view:chart').hidden, true);
  assert.equal(q(root, 'view:status').hidden, true);
  assert.equal(q(root, 'tab:control').classList.contains('active'), true);
  panel.disconnectedCallback();
});

test('tab switching shows exactly one view', async () => {
  const { root, panel } = mount();
  await tab(root, 'chart');
  assert.equal(q(root, 'view:chart').hidden, false);
  assert.equal(q(root, 'view:control').hidden, true);
  await tab(root, 'status');
  assert.equal(q(root, 'view:status').hidden, false);
  assert.equal(q(root, 'view:chart').hidden, true);
  panel.disconnectedCallback();
});

test('schedule card: battery line, windows and totals (YAML wording)', () => {
  const { root, panel } = mount();
  assert.equal(q(root, 'battery-line').textContent, 'Battery: 63% | 51.2V | Last: 14:05 | Cycle: 14:00 to 14:00 (+1d)');
  const periods = all(root, 'period').map((e) => e.textContent);
  assert.deepEqual(periods, [
    'P1 (today): 18:00 - 19:30 | 6 slots | 12.25 kWh | 10.78 lei',
    'P2 (today): 20:00 - 21:30 | 6 slots (+1 gap) | 12.25 kWh | 10.41 lei',
    'P1 (tomorrow): 03:00 - 05:00 | 8 slots | 15.2 kWh | 2.28 lei',
  ]);
  const totals = all(root, 'total').map((e) => e.textContent);
  assert.deepEqual(totals, [
    'Total: 24.5 kWh of 24.5 | 3.0h (12x15min) | Revenue: 21.19 lei',
    'Total: 15.2 kWh of 15.2 | 2.0h (8x15min) | Cost: 2.28 lei',
  ]);
  assert.match(q(root, 'side:charge').textContent, /Charge \(target 80%\)/);
  panel.disconnectedCallback();
});

test('side lists follow the auto switches', () => {
  const { root, panel, states } = mount({ 'switch.opcom_auto_discharge': st('off') });
  assert.equal(q(root, 'side:discharge'), null);
  assert.ok(q(root, 'side:charge'));
  states['switch.opcom_auto_charge'] = st('off');
  panel.hass = makeHass(states);
  assert.equal(q(root, 'side:charge'), null);
  panel.disconnectedCallback();
});

test('status/message shown when the side is not ok', () => {
  const { root, panel } = mount({
    'sensor.opcom_schedule': st('x', { discharge: { status: 'skip', message: 'SoC 10% <= min 20%', periods: [] }, charge: undefined, current_soc: 10 }),
  });
  assert.equal(q(root, 'side:discharge').querySelector('[data-id="note"]').textContent, 'skip: SoC 10% <= min 20%');
  assert.equal(q(root, 'side:charge').querySelector('[data-id="note"]').textContent, 'Not calculated');
  panel.disconnectedCallback();
});

test('DISCHARGING NOW / CHARGING NOW badges', () => {
  const { root, panel, states } = mount();
  assert.equal(q(root, 'badge-discharging').hidden, true);
  assert.equal(q(root, 'badge-charging').hidden, true);
  states['binary_sensor.opcom_is_discharging'] = st('on');
  states['binary_sensor.opcom_is_charging'] = st('on');
  panel.hass = makeHass(states);
  assert.equal(q(root, 'badge-discharging').hidden, false);
  assert.equal(q(root, 'badge-charging').hidden, false);
  assert.equal(q(root, 'badge-discharging').textContent, 'DISCHARGING NOW');
  panel.disconnectedCallback();
});

test('fetch health line', () => {
  const { root, panel } = mount();
  assert.match(q(root, 'health-line').textContent, /new-day data just arrived/);
  panel.disconnectedCallback();
  const e = mount({ 'sensor.opcom_fetch_status': st('NETWORK_DOWN', {}) });
  assert.match(q(e.root, 'health-line').textContent, /fetch error \(NETWORK_DOWN\)/);
  e.panel.disconnectedCallback();
});

test('gauge shows SoC, voltage and colour thresholds', () => {
  const mk = (soc) => mount({ 'sensor.opcom_schedule': st('x', { current_soc: soc, battery_voltage: 49.5 }) });
  const a = mk(75);
  assert.equal(q(a.root, 'gauge-text').textContent, '75%');
  assert.equal(q(a.root, 'gauge-value').getAttribute('data-color'), '#4CAF50');
  assert.equal(q(a.root, 'gauge-voltage').textContent, '49.5 V');
  const b = mk(30);
  assert.equal(q(b.root, 'gauge-value').getAttribute('data-color'), '#FFC107');
  const c = mk(10);
  assert.equal(q(c.root, 'gauge-value').getAttribute('data-color'), '#F44336');
  for (const x of [a, b, c]) x.panel.disconnectedCallback();
});

test('toggles call switch.turn_on / turn_off with entity_id', async () => {
  const { root, calls, panel } = mount(); // discharge on, notifications off
  q(root, 'sw:auto_discharge').click();
  q(root, 'sw:notifications').click();
  await flush();
  assert.deepEqual(calls, [
    { domain: 'switch', service: 'turn_off', data: { entity_id: 'switch.opcom_auto_discharge' } },
    { domain: 'switch', service: 'turn_on', data: { entity_id: 'switch.opcom_notifications' } },
  ]);
  assert.equal(q(root, 'sw:auto_discharge').classList.contains('on'), true);
  assert.equal(q(root, 'sw:notifications').classList.contains('on'), false);
  q(root, 'sw:auto_charge').click();
  assert.equal(calls.at(-1).data.entity_id, 'switch.opcom_auto_charge');
  panel.disconnectedCallback();
});

test('Recalculate / Fetch press the button entities (Control and Status tabs)', async () => {
  const { root, calls, panel } = mount();
  q(root, 'btn:recalculate').click();
  q(root, 'btn:fetch').click();
  q(root, 'status-btn:recalculate').click();
  q(root, 'status-btn:fetch').click();
  await flush();
  assert.deepEqual(calls.map((c) => [c.domain, c.service, c.data.entity_id]), [
    ['button', 'press', 'button.opcom_recalculate_now'],
    ['button', 'press', 'button.opcom_fetch_now'],
    ['button', 'press', 'button.opcom_recalculate_now'],
    ['button', 'press', 'button.opcom_fetch_now'],
  ]);
  panel.disconnectedCallback();
});

test('there is no telemetry button', () => {
  const { root, panel } = mount();
  assert.equal(/telemetry/i.test(root.textContent), false);
  panel.disconnectedCallback();
});

test('number change calls number.set_value with a NUMBER, clamped to attributes', async () => {
  const { root, calls, panel } = mount();
  const inp = q(root, 'num:number.opcom_discharge_extra_taxes');
  assert.equal(inp.getAttribute('min'), '0');
  assert.equal(inp.getAttribute('max'), '10');
  assert.equal(inp.getAttribute('step'), '0.01');
  inp.value = '0.75';
  inp.dispatch('change');
  await flush();
  assert.deepEqual(calls.at(-1), { domain: 'number', service: 'set_value', data: { entity_id: 'number.opcom_discharge_extra_taxes', value: 0.75 } });
  assert.equal(typeof calls.at(-1).data.value, 'number');

  const tva = q(root, 'num:number.opcom_charge_tva');
  tva.value = '250';
  tva.dispatch('change');
  await flush();
  assert.equal(calls.at(-1).data.value, 100); // clamped to max
  assert.equal(tva.value, '100');

  const soc = q(root, 'num:number.opcom_battery_min_soc');
  soc.value = '35';
  soc.dispatch('keydown', { key: 'Enter' });
  await flush();
  assert.equal(calls.at(-1).data.value, 35);
  panel.disconnectedCallback();
});

test('invalid number input is not sent and the field reverts', async () => {
  const { root, calls, panel } = mount();
  const inp = q(root, 'num:number.opcom_battery_capacity_ah');
  inp.value = '';
  inp.dispatch('change');
  await flush();
  assert.equal(calls.length, 0);
  assert.equal(inp.value, '1000');
  panel.disconnectedCallback();
});

test('saved / error indicator after a number commit', async () => {
  const states = makeStates();
  const panel = createPanel();
  let fail = false;
  panel.hass = { states, config: { time_zone: 'Europe/Bucharest' }, callService: () => (fail ? Promise.reject(new Error('x')) : Promise.resolve()) };
  panel.connectedCallback();
  const row = q(panel.shadowRoot, 'num:number.opcom_charge_tva').parentNode;
  const ind = row.querySelector('span.ind');
  const inp = q(panel.shadowRoot, 'num:number.opcom_charge_tva');
  inp.value = '19'; inp.dispatch('change'); await flush();
  assert.equal(ind.textContent, '\u2713');
  fail = true;
  inp.value = '21'; inp.dispatch('change'); await flush();
  assert.equal(ind.textContent, '\u2717');
  panel.disconnectedCallback();
});

test('an input being edited is NOT overwritten by a hass update', () => {
  const { root, panel, states } = mount();
  const inp = q(root, 'num:number.opcom_battery_min_soc');
  assert.equal(inp.value, '20');
  inp.value = '33';
  inp.dispatch('input'); // user is typing
  states['number.opcom_battery_min_soc'] = st(25, { unit_of_measurement: '%', min: 5, max: 80, step: 1 });
  panel.hass = makeHass(states);
  assert.equal(inp.value, '33');
  // an untouched sibling does follow its entity
  states['number.opcom_battery_max_discharge_a'] = st(150, { min: 1, max: 500, step: 1 });
  panel.hass = makeHass(states);
  assert.equal(q(root, 'num:number.opcom_battery_max_discharge_a').value, '150');
  // the same DOM node survives updates (no rebuild)
  assert.equal(q(root, 'num:number.opcom_battery_min_soc'), inp);
  panel.disconnectedCallback();
});

test('configuration card has all sections, labels and controls', () => {
  const { root, panel } = mount();
  const cfg = q(root, 'card:config').textContent;
  for (const t of ['Battery', 'Discharge', 'Charge', 'Common', 'Discharge Extra Taxes (RON/kWh)', 'Discharge TVA (%)',
    'Charge Extra Taxes (RON/kWh)', 'Charge TVA (%)', 'Min Price to Discharge (lei/MWh)', 'Max Price to Charge (lei/MWh)',
    'Cycle Start Time', 'Recalc Interval (min)', 'OPCOM Fetch Interval (min)', 'Battery Capacity (Ah)', 'Target SoC (%)']) {
    assert.ok(cfg.includes(t), `missing ${t}`);
  }
  assert.equal(root.querySelectorAll('input[type="number"]').length, 13);
  const time = q(root, 'time:time.opcom_cycle_start_time');
  assert.equal(time.getAttribute('type'), 'time');
  assert.equal(time.value, '14:00');
  panel.disconnectedCallback();
});

test('cycle start time and gross-money date call their services', async () => {
  const { root, calls, panel } = mount();
  const t = q(root, 'time:time.opcom_cycle_start_time');
  t.value = '15:30'; t.dispatch('change'); await flush();
  assert.deepEqual(calls.at(-1), { domain: 'time', service: 'set_value', data: { entity_id: 'time.opcom_cycle_start_time', time: '15:30:00' } });
  const d = q(root, 'date:date.opcom_gross_money_day');
  assert.equal(d.value, '2026-12-14');
  d.value = '2026-12-10'; d.dispatch('change'); await flush();
  assert.deepEqual(calls.at(-1), { domain: 'date', service: 'set_value', data: { entity_id: 'date.opcom_gross_money_day', date: '2026-12-10' } });
  panel.disconnectedCallback();
});

test('gross money: nav buttons and reports', async () => {
  const { root, calls, panel } = mount();
  q(root, 'btn:gm-prev').click(); q(root, 'btn:gm-today').click(); q(root, 'btn:gm-next').click();
  await flush();
  assert.deepEqual(calls.map((c) => c.data.entity_id), [
    'button.opcom_gross_money_previous_day', 'button.opcom_gross_money_today', 'button.opcom_gross_money_next_day',
  ]);
  assert.equal(q(root, 'gm-day-title').textContent, 'Day report \u2014 2026-12-14');
  assert.equal(q(root, 'gm-month-title').textContent, 'Month report \u2014 2026-12 (14 day(s))');
  assert.equal(q(root, 'val:sensor.opcom_gross_money_net').textContent, '3.8 RON');
  assert.equal(q(root, 'val:sensor.opcom_gross_money_month_net').textContent, '40 RON');
  panel.disconnectedCallback();
});

test('today rows', () => {
  const { root, panel } = mount();
  assert.equal(q(root, 'val:sensor.opcom_battery_export_today').textContent, '3.2 kWh');
  assert.equal(q(root, 'val:sensor.opcom_battery_profit_today').textContent, '3.8 lei');
  panel.disconnectedCallback();
});

test('missing / unavailable entities never throw and show a dash', async () => {
  const calls = [];
  const panel = createPanel();
  panel.hass = makeHass({}, calls); // nothing loaded at all
  panel.connectedCallback();
  const root = panel.shadowRoot;
  assert.equal(q(root, 'val:sensor.opcom_battery_export_today').textContent, '\u2014');
  assert.equal(q(root, 'gauge-text').textContent, '\u2014');
  assert.equal(q(root, 'btn:fetch').disabled, true);
  await tab(root, 'chart');
  await tab(root, 'status');
  assert.equal(q(root, 'st:last_success').textContent, '\u2014');
  assert.equal(q(root, 'ent:sensor.opcom_prices').textContent, '\u2014');
  // pressing a disabled-looking button path must not throw either
  q(root, 'btn:fetch').click();
  // unavailable states
  const states = makeStates();
  for (const k of Object.keys(states)) states[k] = st('unavailable');
  panel.hass = makeHass(states, calls);
  assert.equal(q(root, 'val:sensor.opcom_battery_export_today').textContent, '\u2014');
  // null hass-less updates / odd attributes
  panel.hass = { states: { 'sensor.opcom_schedule': { state: 'x', attributes: null }, 'sensor.opcom_prices': st('x', { today_prices: 'garbage' }) }, callService() { throw new Error('boom'); } };
  q(root, 'sw:notifications').click();
  await flush();
  panel.disconnectedCallback();
});

test('callService throwing synchronously is handled', async () => {
  const panel = createPanel();
  panel.hass = { states: makeStates(), callService() { throw new Error('sync boom'); } };
  panel.connectedCallback();
  const inp = q(panel.shadowRoot, 'num:number.opcom_charge_tva');
  inp.value = '5'; inp.dispatch('change');
  await flush();
  const ind = inp.parentNode.querySelector('span.ind');
  assert.equal(ind.textContent, '\u2717');
  panel.disconnectedCallback();
});

// ---------------------------------------------------------------- chart tab
test('chart tab: two series, now line, windows and summary', async () => {
  const { root, panel } = mount();
  await tab(root, 'chart');
  assert.ok(q(root, 'path-today').getAttribute('d').startsWith('M'));
  assert.ok(q(root, 'path-tomorrow').getAttribute('d').startsWith('M'));
  assert.notEqual(q(root, 'path-today').getAttribute('stroke'), q(root, 'path-tomorrow').getAttribute('stroke'));
  assert.ok(q(root, 'now-line'));
  assert.equal(all(root, 'win-discharge').length, 2);
  assert.equal(all(root, 'win-charge').length, 1);
  const sum = q(root, 'price-summary').textContent;
  assert.match(sum, /0\.2505/);
  assert.match(sum, /lei\/kWh/);
  assert.match(sum, /~21\.19 lei/);
  assert.match(sum, /\u25BC 0\.300 \u25B2 0\.395/); // tomorrow min/max
  panel.disconnectedCallback();
});

test('chart tab: 96-slot day path has 96 steps', async () => {
  const { root, panel } = mount();
  await tab(root, 'chart');
  const d = q(root, 'path-today').getAttribute('d');
  assert.equal((d.match(/V/g) || []).length, 95);
  assert.equal((d.match(/H/g) || []).length, 96);
  const rect = all(root, 'win-discharge')[0];
  assert.ok(Number(rect.getAttribute('width')) > 0);
  panel.disconnectedCallback();
});

test('chart tab: 92 and 100 slot days render', async () => {
  for (const n of [92, 100]) {
    const { root, panel } = mount({
      'sensor.opcom_prices': st('x', { today_date: '2026-12-14', tomorrow_date: '2026-12-15', today_prices: slotsOfDay(n), tomorrow_prices: [] }),
    });
    await tab(root, 'chart');
    const d = q(root, 'path-today').getAttribute('d');
    assert.equal((d.match(/H/g) || []).length, n);
    panel.disconnectedCallback();
  }
});

test('chart tab: negative prices -> zero line inside plot, ticks include 0', async () => {
  const prices = slotsOfDay(96, 100);
  prices[5] = -120;
  const { root, panel } = mount({
    'sensor.opcom_prices': st('x', { today_date: '2026-12-14', tomorrow_date: '2026-12-15', today_prices: prices, tomorrow_prices: [] }),
  });
  await tab(root, 'chart');
  const m = panel._chartModel;
  assert.ok(m.yMin <= -120);
  const zy = Number(q(root, 'zero-line').getAttribute('y1'));
  assert.ok(zy < m.plot.y + m.plot.h);
  panel.disconnectedCallback();
});

test('chart tab: tomorrow missing -> only today drawn, no tomorrow summary', async () => {
  const { root, panel } = mount({
    'sensor.opcom_prices': st('x', { today_date: '2026-12-14', tomorrow_date: '2026-12-15', today_prices: slotsOfDay(96), tomorrow_prices: [] }),
    'binary_sensor.opcom_tomorrow_available': st('off'),
  });
  await tab(root, 'chart');
  assert.ok(q(root, 'path-today'));
  assert.equal(q(root, 'path-tomorrow'), null);
  assert.equal(/\u25BC 0\.300/.test(q(root, 'price-summary').textContent), false);
  panel.disconnectedCallback();
});

test('chart tab: windows are drawn ONLY when the auto switch is on', async () => {
  const off = mount({ 'switch.opcom_auto_discharge': st('off'), 'switch.opcom_auto_charge': st('off') });
  await tab(off.root, 'chart');
  assert.equal(all(off.root, 'win-discharge').length, 0);
  assert.equal(all(off.root, 'win-charge').length, 0);
  assert.equal(/~21\.19/.test(q(off.root, 'price-summary').textContent), false);
  // switching on re-renders the chart with the windows
  off.states['switch.opcom_auto_discharge'] = st('on');
  off.panel.hass = makeHass(off.states);
  assert.equal(all(off.root, 'win-discharge').length, 2);
  assert.equal(all(off.root, 'win-charge').length, 0);
  off.panel.disconnectedCallback();
});

test('chart tab: JSON-string price arrays and apex are accepted', async () => {
  const t0 = Date.UTC(2026, 11, 13, 22, 0);
  const apex = slotsOfDay(96).map((p, i) => [t0 + i * 900000, p]);
  const { root, panel } = mount({
    'sensor.opcom_prices': st('x', {
      today_date: '2026-12-14', tomorrow_date: '2026-12-15',
      today_prices: JSON.stringify(slotsOfDay(96)), tomorrow_prices: '[]', apex_today: JSON.stringify(apex),
    }),
  });
  await tab(root, 'chart');
  assert.equal((q(root, 'path-today').getAttribute('d').match(/H/g) || []).length, 96);
  panel.disconnectedCallback();
});

test('chart tab: unchanged data does not rebuild the svg; changed data does', async () => {
  const { root, panel, states } = mount();
  await tab(root, 'chart');
  const svg1 = q(root, 'chart-svg');
  panel.hass = makeHass(states); // identical data
  assert.equal(q(root, 'chart-svg'), svg1);
  states['sensor.opcom_prices'] = st('x', { ...states['sensor.opcom_prices'].attributes, today_prices: slotsOfDay(96, 500) });
  panel.hass = makeHass(states);
  assert.notEqual(q(root, 'chart-svg'), svg1);
  panel.disconnectedCallback();
});

test('chart hover shows tooltip with time and price', async () => {
  const { root, panel } = mount();
  await tab(root, 'chart');
  const svg = q(root, 'chart-svg');
  svg.dispatch('pointermove', { clientX: 400 }); // rect is 800 wide in the stub -> middle of the viewBox
  const tip = q(root, 'chart-tip');
  assert.equal(tip.hidden, false);
  assert.match(tip.textContent, /^\d\d-\d\d \d\d:\d\d \u2013 [\d.]+ lei\/MWh/);
  svg.dispatch('pointerleave');
  assert.equal(tip.hidden, true);
  panel.disconnectedCallback();
});

// ---------------------------------------------------------------- status tab
test('status tab: health card, intervals, entity list', async () => {
  const { root, panel } = mount();
  await tab(root, 'status');
  assert.match(q(root, 'status-health').textContent, /new-day/);
  assert.equal(q(root, 'st:status').textContent, 'NEW_DAY');
  assert.equal(q(root, 'st:last_success').textContent, '2026-12-14 14:00'); // 12:00Z -> Bucharest
  assert.equal(q(root, 'st:feed_date').textContent, '2026-12-14');
  assert.equal(q(root, 'st:fetching').textContent, 'no');
  assert.equal(q(root, 'st:tomorrow').textContent, 'yes (latched)');
  assert.equal(q(root, 'st:fetch_interval').textContent, '30 min');
  assert.equal(q(root, 'st:recalc_interval').textContent, '30 min');
  assert.equal(q(root, 'inv:soc').textContent, '63 %');
  assert.equal(q(root, 'inv:discharge').textContent, 'ok (2 windows)'.replace('2', String(DISCHARGE_OK.windows_count)));
  assert.equal(q(root, 'ent:sensor.opcom_current_price').textContent, '250.5 lei/MWh');
  assert.equal(q(root, 'ent:switch.opcom_notifications').textContent, 'off');
  assert.ok(all(root, 'ent:sensor.opcom_prices').length === 1);
  assert.ok(CHARGE_OK.status);
  panel.disconnectedCallback();
});

test('narrow flag toggles the narrow class', () => {
  const { panel } = mount({}, { narrow: true });
  assert.equal(panel.classList.contains('narrow'), true);
  panel.narrow = false;
  assert.equal(panel.classList.contains('narrow'), false);
  panel.disconnectedCallback();
});

test('all entity ids live in one constants object', () => {
  const ids = JSON.stringify(mod.E);
  for (const id of ['sensor.opcom_schedule', 'switch.opcom_auto_charge', 'button.opcom_fetch_now', 'date.opcom_gross_money_day', 'time.opcom_cycle_start_time']) {
    assert.ok(ids.includes(id), id);
  }
});
