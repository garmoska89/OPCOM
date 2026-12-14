import { test } from 'node:test';
import assert from 'node:assert/strict';

import {
  parsePrices, parseList, parseApex, buildChartModel, formatSchedule, formatPeriod, formatSide,
  gaugeColor, gaugeModel, wallToEpoch, addDays, dateOf, clockOf, niceScale, formatHealth,
  formatPriceSummary, findPoint, formatTooltip, clampToRange, stepDecimals, fmtTimestamp, fmtState,
  SLOT_MS, HOUR_MS, DASH,
} from '../custom_components/opcom/frontend/opcom-lib.js';
import { DISCHARGE_OK, CHARGE_OK, slotsOfDay, TZ } from './fixtures.mjs';

const near = (a, b, eps = 0.02) => assert.ok(Math.abs(a - b) <= eps, `${a} !~ ${b}`);

function model(over = {}) {
  return buildChartModel({
    tz: TZ, nowMs: wallToEpoch('2026-12-14', 12, 0, TZ), width: 900, height: 340,
    today: { date: '2026-12-14', prices: slotsOfDay(96, 200) },
    tomorrow: { date: '2026-12-15', prices: slotsOfDay(96, 300) },
    discharge: { on: true, block: DISCHARGE_OK },
    charge: { on: true, block: CHARGE_OK },
    ...over,
  });
}

// ---------------------------------------------------------------- parsing
test('parsePrices: array, JSON string, garbage', () => {
  assert.deepEqual(parsePrices([1, '2', null, 'x']), [1, 2, null, null]);
  assert.deepEqual(parsePrices('[1,2,3]'), [1, 2, 3]);
  assert.deepEqual(parsePrices('not json'), []);
  assert.deepEqual(parsePrices(undefined), []);
  assert.deepEqual(parsePrices({ a: 1 }), []);
  assert.deepEqual(parseList('[[1,2]]'), [[1, 2]]);
});

test('parseApex validates pairs', () => {
  assert.deepEqual(parseApex([[1000, 5], [2000, '6']]), [[1000, 5], [2000, 6]]);
  assert.equal(parseApex([]), null);
  assert.equal(parseApex([[1]]), null);
  assert.equal(parseApex('[[1,2]]').length, 1);
});

test('number helpers', () => {
  assert.equal(clampToRange(500, { min: 5, max: 100 }), 100);
  assert.equal(clampToRange(1, { min: 5, max: 100 }), 5);
  assert.equal(clampToRange(7, {}), 7);
  assert.equal(stepDecimals(0.01), 2);
  assert.equal(stepDecimals(5), 0);
  assert.equal(fmtState(undefined), DASH);
  assert.equal(fmtState({ state: 'unavailable', attributes: {} }), DASH);
  assert.equal(fmtState({ state: '3.2', attributes: { unit_of_measurement: 'kWh' } }), '3.2 kWh');
});

// ---------------------------------------------------------------- time zone maths
test('wallToEpoch / dateOf / clockOf are DST aware', () => {
  // winter +02:00, summer +03:00
  assert.equal(wallToEpoch('2026-12-14', 0, 0, TZ), Date.UTC(2026, 11, 13, 22, 0));
  assert.equal(wallToEpoch('2026-07-01', 0, 0, TZ), Date.UTC(2026, 5, 30, 21, 0));
  const t = wallToEpoch('2026-12-14', 18, 30, TZ);
  assert.equal(dateOf(t, TZ), '2026-12-14');
  assert.equal(clockOf(t, TZ), '18:30');
  assert.equal(addDays('2026-12-31', 1), '2027-01-01');
  // 2026-03-29 has 23h in Bucharest, 2026-10-25 has 25h
  assert.equal(wallToEpoch('2026-03-30', 0, 0, TZ) - wallToEpoch('2026-03-29', 0, 0, TZ), 23 * HOUR_MS);
  assert.equal(wallToEpoch('2026-10-26', 0, 0, TZ) - wallToEpoch('2026-10-25', 0, 0, TZ), 25 * HOUR_MS);
});

test('fmtTimestamp: ISO -> local, plain text passes through, empty -> dash', () => {
  assert.equal(fmtTimestamp('2026-12-14T12:00:00+00:00', TZ), '2026-12-14 14:00');
  assert.equal(fmtTimestamp('14:05', TZ), '14:05');
  assert.equal(fmtTimestamp(undefined, TZ), DASH);
});

// ---------------------------------------------------------------- gauge
test('gauge thresholds green>=60 yellow>=25 red', () => {
  assert.equal(gaugeColor(80), '#4CAF50');
  assert.equal(gaugeColor(60), '#4CAF50');
  assert.equal(gaugeColor(59.9), '#FFC107');
  assert.equal(gaugeColor(25), '#FFC107');
  assert.equal(gaugeColor(24), '#F44336');
  assert.equal(gaugeColor('x'), '#9E9E9E');
  const g = gaugeModel(50);
  assert.equal(g.text, '50%');
  assert.ok(g.value.startsWith('M20 100 A80 80'));
  near(g.needle.x2, 100, 0.01); // 50% -> straight up
  assert.equal(gaugeModel(undefined).valid, false);
  assert.equal(gaugeModel(0).value, '');
  assert.equal(gaugeModel(150).text, '150%'); // text keeps the reading, arc is clamped
  near(gaugeModel(150).needle.x2, 180 - 12, 0.01);
});

// ---------------------------------------------------------------- schedule text (YAML wording)
test('formatPeriod wording', () => {
  assert.equal(formatPeriod(DISCHARGE_OK.periods[0]), 'P1 (today): 18:00 - 19:30 | 6 slots | 12.25 kWh | 10.78 lei');
  assert.equal(formatPeriod(DISCHARGE_OK.periods[1]), 'P2 (today): 20:00 - 21:30 | 6 slots (+1 gap) | 12.25 kWh | 10.41 lei');
});

test('formatSchedule discharge + charge, disabled periods skipped', () => {
  const m = formatSchedule({
    attrs: { current_soc: 63, battery_voltage: 51.2, timestamp: '14:05', cycle: '14:00 to 14:00 (+1d)', discharge: DISCHARGE_OK, charge: CHARGE_OK },
    autoDischarge: true, autoCharge: true, isDischarging: true, isCharging: false, targetSoc: 90,
  });
  assert.equal(m.battery, 'Battery: 63% | 51.2V | Last: 14:05 | Cycle: 14:00 to 14:00 (+1d)');
  assert.equal(m.discharging, true);
  assert.equal(m.charging, false);
  const [d, c] = m.sides;
  assert.equal(d.title, 'Discharge');
  assert.equal(d.lines.length, 2); // 3rd period is enabled:false
  assert.equal(d.total, 'Total: 24.5 kWh of 24.5 | 3.0h (12x15min) | Revenue: 21.19 lei');
  assert.equal(c.title, 'Charge');
  assert.equal(c.titleExtra, '(target 80%)'); // block.target_soc wins over the setting
  assert.deepEqual(c.lines, ['P1 (tomorrow): 03:00 - 05:00 | 8 slots | 15.2 kWh | 2.28 lei']);
  assert.equal(c.total, 'Total: 15.2 kWh of 15.2 | 2.0h (8x15min) | Cost: 2.28 lei');
});

test('formatSchedule: only sides whose auto switch is on', () => {
  const a = { discharge: DISCHARGE_OK, charge: CHARGE_OK };
  assert.deepEqual(formatSchedule({ attrs: a, autoDischarge: false, autoCharge: false }).sides, []);
  assert.deepEqual(formatSchedule({ attrs: a, autoDischarge: true, autoCharge: false }).sides.map((s) => s.kind), ['discharge']);
  assert.deepEqual(formatSchedule({ attrs: a, autoDischarge: false, autoCharge: true }).sides.map((s) => s.kind), ['charge']);
});

test('formatSide: status/message, not calculated, target fallback', () => {
  const skip = formatSide('discharge', { status: 'skip', message: 'SoC 10% <= min 20%', periods: [] });
  assert.equal(skip.note, 'skip: SoC 10% <= min 20%');
  assert.equal(skip.total, null);
  assert.equal(formatSide('discharge', undefined).note, 'Not calculated');
  assert.equal(formatSide('discharge', { status: 'disabled' }).note, 'Not calculated');
  const c = formatSide('charge', { status: 'skip', message: 'm' }, 75);
  assert.equal(c.titleExtra, '(target 75%)');
});

test('formatSchedule with no data does not throw', () => {
  const m = formatSchedule({ attrs: undefined, autoDischarge: true, autoCharge: true });
  assert.equal(m.battery, `Battery: ${DASH}% | ${DASH}V | Last: ${DASH} | Cycle: ${DASH}`);
  assert.equal(m.sides[0].note, 'Not calculated');
});

// ---------------------------------------------------------------- health / summary
test('formatHealth levels', () => {
  assert.equal(formatHealth({ status: 'NEW_DAY' }).level, 'ok');
  assert.equal(formatHealth({ status: 'SKIPPED_HAVE_TOMORROW' }).level, 'ok');
  assert.equal(formatHealth({ status: 'NETWORK_DOWN' }).level, 'error');
  assert.match(formatHealth({ status: 'PARSE_ERROR' }).text, /fetch error \(PARSE_ERROR\)/);
  assert.equal(formatHealth({ status: 'SAME_DATA' }).level, 'info');
  assert.equal(formatHealth({ status: 'SAME_DATA', tomorrowAvailable: true }).level, 'ok');
  assert.equal(formatHealth({ status: 'x', fetching: true }).level, 'warn');
  assert.equal(formatHealth({ status: 'SAME_DATA', lastSuccessMs: 0, nowMs: 3 * 3600e3, fetchIntervalMin: 30 }).level, 'warn');
  assert.equal(formatHealth({ status: undefined }).level, 'muted');
});

test('formatPriceSummary mirrors the YAML', () => {
  const s = formatPriceSummary({
    currentKwh: 0.2505, todayMin: 200, todayMax: 295, todayAvg: 247.5,
    tomorrowAvailable: true, tomorrowMin: 300, tomorrowMax: 395, autoDischarge: true, dischargeRevenue: 21.19,
  });
  assert.equal(s.current, '0.2505');
  assert.deepEqual(s.today, { min: '0.200', max: '0.295', avg: '0.247' });
  assert.deepEqual(s.tomorrow, { min: '0.300', max: '0.395' });
  assert.equal(s.revenue, 21.19);
  const none = formatPriceSummary({ currentKwh: 'unknown', autoDischarge: false, tomorrowAvailable: false });
  assert.equal(none.current, DASH);
  assert.equal(none.tomorrow, null);
  assert.equal(none.revenue, null);
  assert.equal(none.today.min, DASH);
});

// ---------------------------------------------------------------- chart geometry
test('niceScale covers range and includes ticks', () => {
  const s = niceScale(-50, 987);
  assert.ok(s.lo <= -50 && s.hi >= 987);
  assert.ok(s.ticks.includes(0));
  assert.equal(niceScale(0, 0).hi > 0, true);
});

test('chart: 96-point day geometry', () => {
  const m = model();
  const today = m.series.find((s) => s.id === 'today');
  const tom = m.series.find((s) => s.id === 'tomorrow');
  assert.equal(today.count, 96);
  assert.equal(tom.count, 96);
  const slotW = m.plot.w / 192;
  near(today.points[0].x, m.plot.x);
  near(today.points[1].x - today.points[0].x, slotW);
  near(today.points[95].xEnd, m.plot.x + m.plot.w / 2); // today ends mid-axis
  near(tom.points[0].x, m.plot.x + m.plot.w / 2);
  near(tom.points[95].xEnd, m.plot.x + m.plot.w);
  // price 200 (min) is lower on screen (larger y) than price 295
  assert.ok(today.points[0].y > today.points[95].y);
  // path is a step line: starts with M, uses H/V, one run
  assert.match(today.path, /^M[\d.]+ [\d.]+(H[\d.]+V[\d.]+)+H[\d.]+$/);
  assert.equal((today.path.match(/M/g) || []).length, 1);
  assert.equal((today.path.match(/V/g) || []).length, 95);
  assert.ok(today.area.endsWith('Z'));
  // 'Now' at 12:00 local = quarter of the axis
  near(m.nowX, m.plot.x + m.plot.w * (12 / 48));
  assert.equal(m.hasData, true);
  assert.equal(m.t1 - m.t0, 48 * HOUR_MS);
});

test('chart: 92-slot (spring DST) day', () => {
  const day = '2026-03-29';
  const m = buildChartModel({
    tz: TZ, nowMs: wallToEpoch(day, 12, 0, TZ),
    today: { date: day, prices: slotsOfDay(92) },
    tomorrow: { date: '2026-03-30', prices: slotsOfDay(96) },
  });
  assert.equal(m.t1 - m.t0, 47 * HOUR_MS); // real elapsed time
  const today = m.series[0];
  assert.equal(today.count, 92);
  const slotW = m.plot.w / 188; // 47h * 4 slots
  near(today.points[0].x, m.plot.x);
  near(today.points[91].xEnd, m.plot.x + 92 * slotW);
  // tomorrow starts exactly where today's last slot ends
  near(m.series[1].points[0].x, today.points[91].xEnd);
});

test('chart: 100-slot (autumn DST) day', () => {
  const day = '2026-10-25';
  const m = buildChartModel({
    tz: TZ, nowMs: wallToEpoch(day, 12, 0, TZ),
    today: { date: day, prices: slotsOfDay(100) },
    tomorrow: { date: '2026-10-26', prices: slotsOfDay(96) },
  });
  assert.equal(m.t1 - m.t0, 49 * HOUR_MS);
  const today = m.series[0];
  assert.equal(today.count, 100);
  near(today.points[99].xEnd, m.plot.x + (100 / 196) * m.plot.w);
  near(m.series[1].points[0].x, today.points[99].xEnd);
});

test('chart: apex timestamps are authoritative for x', () => {
  const t0 = wallToEpoch('2026-12-14', 0, 0, TZ);
  // shifted by one hour on purpose: points must follow apex, not i*15min
  const apex = [0, 1, 2].map((i) => [t0 + HOUR_MS + i * SLOT_MS, 100 + i]);
  const m = buildChartModel({
    tz: TZ, nowMs: t0, today: { date: '2026-12-14', prices: [100, 101, 102], apex },
  });
  const slotW = m.plot.w / 192;
  near(m.series[0].points[0].x, m.plot.x + 4 * slotW);
  near(m.series[0].points[2].xEnd, m.plot.x + 7 * slotW);
  // apex as JSON string + apex alone (no price list) also work
  const m2 = buildChartModel({ tz: TZ, nowMs: t0, today: { date: '2026-12-14', apex: JSON.stringify(apex) } });
  assert.equal(m2.series[0].count, 3);
  assert.equal(m2.series[0].points[1].price, 101);
});

test('chart: prices arriving as JSON strings', () => {
  const m = model({ today: { date: '2026-12-14', prices: JSON.stringify(slotsOfDay(96)) } });
  assert.equal(m.series[0].count, 96);
});

test('chart: negative prices extend the axis below zero', () => {
  const prices = slotsOfDay(96, 100);
  prices[10] = -80.5;
  prices[11] = -20;
  const m = model({ today: { date: '2026-12-14', prices }, tomorrow: { date: '2026-12-15', prices: [] } });
  assert.ok(m.yMin <= -80.5);
  assert.ok(m.yMin < 0 && m.yMax > 0);
  assert.ok(m.zeroY > m.plot.y && m.zeroY < m.plot.y + m.plot.h);
  const p = m.series[0].points;
  assert.ok(p[10].y > m.zeroY, 'negative price is drawn below the zero line');
  assert.ok(p[0].y < m.zeroY, 'positive price above');
  assert.ok(m.yTicks.some((t) => t.value === 0));
  // area closes at the zero line
  assert.ok(m.series[0].area.includes(`V${m.zeroY}`));
});

test('chart: all prices positive still includes zero baseline', () => {
  const m = model();
  assert.equal(m.yMin, 0);
  assert.equal(m.zeroY, m.plot.y + m.plot.h);
});

test('chart: tomorrow missing -> single series, tomorrow windows skipped', () => {
  const m = model({ tomorrow: { date: '2026-12-15', prices: [] } });
  assert.deepEqual(m.series.map((s) => s.id), ['today']);
  // DISCHARGE p3 (tomorrow) is disabled anyway; CHARGE p1 is a tomorrow window -> dropped
  assert.equal(m.windows.filter((w) => w.day === 'tomorrow').length, 0);
  assert.equal(m.windows.filter((w) => w.kind === 'discharge').length, 2);
  const m2 = model({ tomorrow: undefined });
  assert.equal(m2.series.length, 1);
});

test('chart: no data at all does not throw', () => {
  const m = buildChartModel({ tz: TZ, nowMs: Date.now() });
  assert.equal(m.hasData, false);
  assert.equal(m.series.length, 0);
  assert.equal(m.windows.length, 0);
  assert.ok(m.yTicks.length >= 2);
});

test('chart: windows only when the matching auto switch is on', () => {
  const both = model();
  assert.equal(both.windows.filter((w) => w.kind === 'discharge').length, 2);
  assert.equal(both.windows.filter((w) => w.kind === 'charge').length, 1);
  const offD = model({ discharge: { on: false, block: DISCHARGE_OK } });
  assert.equal(offD.windows.filter((w) => w.kind === 'discharge').length, 0);
  assert.equal(offD.windows.filter((w) => w.kind === 'charge').length, 1);
  const offC = model({ charge: { on: false, block: CHARGE_OK } });
  assert.equal(offC.windows.filter((w) => w.kind === 'charge').length, 0);
  const notOk = model({ discharge: { on: true, block: { status: 'skip', periods: DISCHARGE_OK.periods } } });
  assert.equal(notOk.windows.filter((w) => w.kind === 'discharge').length, 0);
});

test('chart: window rect geometry (18:00-19:30 today, 03:00-05:00 tomorrow)', () => {
  const m = model();
  const slotW = m.plot.w / 192;
  const d1 = m.windows.find((w) => w.kind === 'discharge' && w.start === '18:00');
  near(d1.x, m.plot.x + 72 * slotW); // 18:00 = slot 72
  near(d1.w, 6 * slotW); // 1.5h = 6 slots
  assert.equal(d1.y, m.plot.y);
  assert.equal(d1.h, m.plot.h);
  assert.equal(d1.color, '#4CAF50');
  const c = m.windows.find((w) => w.kind === 'charge');
  near(c.x, m.plot.x + (96 + 12) * slotW); // tomorrow 03:00
  near(c.w, 8 * slotW);
  assert.equal(c.color, '#9C27B0');
  assert.equal(c.day, 'tomorrow');
});

test('chart: window ending 23:59 reaches midnight; window on DST day uses real time', () => {
  const block = { status: 'ok', periods: [{ slot: 1, start: '23:00', end: '23:59', day: 'today', enabled: true }] };
  const m = model({ discharge: { on: true, block }, charge: { on: false } });
  const w = m.windows[0];
  near(w.x + w.w, m.plot.x + m.plot.w / 2); // ends exactly at the day boundary
  // spring DST day: 04:00 is the 13th real hour (03:00 does not exist)
  const day = '2026-03-29';
  const dst = buildChartModel({
    tz: TZ, nowMs: wallToEpoch(day, 12, 0, TZ),
    today: { date: day, prices: slotsOfDay(92) },
    discharge: { on: true, block: { status: 'ok', periods: [{ start: '04:00', end: '05:00', day: 'today', enabled: true }] } },
  });
  const slotW = dst.plot.w / 188;
  near(dst.windows[0].x, dst.plot.x + 12 * slotW); // 04:00 EEST = 3h elapsed = 12 slots
  near(dst.windows[0].w, 4 * slotW);
});

test('chart: null price breaks the line', () => {
  const prices = slotsOfDay(96);
  prices[20] = 'n/a';
  const m = model({ today: { date: '2026-12-14', prices } });
  assert.equal((m.series[0].path.match(/M/g) || []).length, 2);
});

test('chart: now line hidden when outside the window', () => {
  const m = model({ nowMs: wallToEpoch('2026-12-20', 12, 0, TZ) });
  assert.equal(m.nowX, null);
});

test('hover: findPoint + tooltip text', () => {
  const m = model();
  const slotW = m.plot.w / 192;
  const hit = findPoint(m, m.plot.x + 72 * slotW + 1);
  assert.equal(hit.series.id, 'today');
  assert.equal(hit.point.i, 72);
  assert.equal(formatTooltip(m, hit), '12-14 18:00 \u2013 272.00 lei/MWh (0.2720 lei/kWh)');
  assert.equal(findPoint(m, 1), null);
  const hit2 = findPoint(m, m.plot.x + (96 + 4) * slotW + 1);
  assert.equal(hit2.series.id, 'tomorrow');
  assert.match(formatTooltip(m, hit2), /^12-15 01:00/);
});
