// opcom-lib.js - pure helpers for the OPCOM panel (no DOM, no HA imports).
//
// Everything here is deterministic and unit-tested under Node (tests_js/).
// Prices are lei/MWh. Time maths is done for an explicit IANA time zone (the HA
// zone) with Intl, so DST days (92 / 100 slots) are placed by real elapsed time
// and the result does not depend on the browser/OS zone.

export const SLOT_MS = 15 * 60 * 1000;
export const HOUR_MS = 60 * 60 * 1000;
export const DASH = '\u2014';

export const COLORS = {
  today: '#2196F3',
  tomorrow: '#FF9800',
  discharge: '#4CAF50',
  charge: '#9C27B0',
  now: '#F44336',
  ok: '#4CAF50',
  info: '#2196F3',
  warn: '#FF9800',
  error: '#F44336',
  muted: '#9E9E9E',
};

// ---------------------------------------------------------------- basic values
export function toNumber(v) {
  if (v === null || v === undefined || v === '') return NaN;
  const n = typeof v === 'number' ? v : Number(v);
  return Number.isFinite(n) ? n : NaN;
}

export function isUnknown(v) {
  return v === null || v === undefined || v === '' || v === 'unknown' || v === 'unavailable';
}

/** Display value: DASH for missing/unknown/unavailable, else String(v). */
export function fmt(v, fallback = DASH) {
  return isUnknown(v) ? fallback : String(v);
}

/** State object -> "value unit" text; DASH when the entity is missing/unknown/unavailable. */
export function fmtState(stateObj) {
  if (!stateObj || isUnknown(stateObj.state)) return DASH;
  const unit = stateObj.attributes && stateObj.attributes.unit_of_measurement;
  return unit ? `${stateObj.state} ${unit}` : String(stateObj.state);
}

export function isOn(stateObj) {
  return !!stateObj && stateObj.state === 'on';
}

export function clamp(v, lo, hi) {
  let x = v;
  if (Number.isFinite(lo)) x = Math.max(lo, x);
  if (Number.isFinite(hi)) x = Math.min(hi, x);
  return x;
}

/** Clamp a number-entity input to its min/max attributes (undefined attr = no bound). */
export function clampToRange(value, attrs) {
  const a = attrs || {};
  return clamp(value, toNumber(a.min), toNumber(a.max));
}

/** Decimal places implied by a step ("0.01" -> 2, "5" -> 0). */
export function stepDecimals(step) {
  const s = String(step ?? '');
  const i = s.indexOf('.');
  return i < 0 ? 0 : Math.min(6, s.length - i - 1);
}

// ---------------------------------------------------------------- price arrays
/** A list that may arrive as a real array or as a JSON string (like the YAML guards). */
export function parseList(v) {
  let x = v;
  if (typeof x === 'string') {
    try {
      x = JSON.parse(x);
    } catch (e) {
      return [];
    }
  }
  return Array.isArray(x) ? x : [];
}

/** Price array -> numbers (non-numeric entries become null so the line breaks there). */
export function parsePrices(v) {
  return parseList(v).map((p) => {
    const n = toNumber(p);
    return Number.isNaN(n) ? null : n;
  });
}

/** apex series [[epoch_ms, price], ...] -> validated list or null. */
export function parseApex(v) {
  const list = parseList(v);
  if (!list.length) return null;
  const out = [];
  for (const e of list) {
    if (!Array.isArray(e) || e.length < 2) return null;
    const t = toNumber(e[0]);
    if (Number.isNaN(t)) return null;
    const p = toNumber(e[1]);
    out.push([t, Number.isNaN(p) ? null : p]);
  }
  return out;
}

// ---------------------------------------------------------------- time zones
const dtfCache = new Map();

function dtf(tz) {
  const key = tz || '';
  let f = dtfCache.get(key);
  if (!f) {
    f = new Intl.DateTimeFormat('en-US', {
      timeZone: tz || undefined,
      hourCycle: 'h23',
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
    });
    dtfCache.set(key, f);
  }
  return f;
}

function zonedParts(ms, tz) {
  const o = {};
  for (const p of dtf(tz).formatToParts(new Date(ms))) o[p.type] = p.value;
  return { y: +o.year, mo: +o.month, d: +o.day, h: +o.hour % 24, mi: +o.minute, s: +o.second };
}

/** Offset (ms) of zone `tz` from UTC at instant `ms`. */
export function tzOffsetMs(ms, tz) {
  const p = zonedParts(ms, tz);
  return Date.UTC(p.y, p.mo - 1, p.d, p.h, p.mi, p.s) - Math.floor(ms / 1000) * 1000;
}

export const DATE_RE = /^\d{4}-\d{2}-\d{2}$/;

/** Epoch ms of wall-clock `dateStr` + hh:mm in zone `tz`. */
export function wallToEpoch(dateStr, hh, mm, tz) {
  const [y, m, d] = dateStr.split('-').map(Number);
  const utc = Date.UTC(y, m - 1, d, hh, mm);
  let t = utc - tzOffsetMs(utc, tz);
  t = utc - tzOffsetMs(t, tz);
  return t;
}

export function addDays(dateStr, n) {
  const [y, m, d] = dateStr.split('-').map(Number);
  return new Date(Date.UTC(y, m - 1, d + n)).toISOString().slice(0, 10);
}

export function dateOf(ms, tz) {
  const p = zonedParts(ms, tz);
  return `${p.y}-${String(p.mo).padStart(2, '0')}-${String(p.d).padStart(2, '0')}`;
}

const pad2 = (n) => String(n).padStart(2, '0');

export function clockOf(ms, tz) {
  const p = zonedParts(ms, tz);
  return `${pad2(p.h)}:${pad2(p.mi)}`;
}

/** 'YYYY-MM-DD HH:MM' in zone; DASH if not a valid timestamp. */
export function fmtTimestamp(iso, tz) {
  if (isUnknown(iso)) return DASH;
  const ms = Date.parse(iso);
  if (Number.isNaN(ms)) return String(iso);
  return `${dateOf(ms, tz)} ${clockOf(ms, tz)}`;
}

function hmToMinutes(s) {
  const m = /^(\d{1,2}):(\d{2})/.exec(String(s || ''));
  return m ? [Number(m[1]), Number(m[2])] : null;
}

// ---------------------------------------------------------------- gauge
export function gaugeColor(soc) {
  const n = toNumber(soc);
  if (Number.isNaN(n)) return COLORS.muted;
  if (n >= 60) return COLORS.ok; // green
  if (n >= 25) return '#FFC107'; // yellow
  return COLORS.error; // red
}

/** Semi-circular gauge geometry in a 200x120 box (centre 100,100, radius 80). */
export function gaugeModel(soc) {
  const cx = 100;
  const cy = 100;
  const r = 80;
  const n = toNumber(soc);
  const valid = !Number.isNaN(n);
  const f = valid ? Math.min(1, Math.max(0, n / 100)) : 0;
  const pt = (frac, rad) => [
    Math.round((cx - rad * Math.cos(Math.PI * frac)) * 100) / 100,
    Math.round((cy - rad * Math.sin(Math.PI * frac)) * 100) / 100,
  ];
  const [x0, y0] = pt(0, r);
  const [x1, y1] = pt(1, r);
  const [vx, vy] = pt(f, r);
  const [nx, ny] = pt(f, r - 12);
  return {
    valid,
    color: gaugeColor(soc),
    text: valid ? `${Math.round(n)}%` : DASH,
    track: `M${x0} ${y0} A${r} ${r} 0 0 1 ${x1} ${y1}`,
    value: valid && f > 0 ? `M${x0} ${y0} A${r} ${r} 0 0 1 ${vx} ${vy}` : '',
    needle: valid ? { x1: cx, y1: cy, x2: nx, y2: ny } : null,
  };
}

// ---------------------------------------------------------------- schedule text
/** One window line, wording as in the YAML markdown card. */
export function formatPeriod(p) {
  const gap = toNumber(p.gap_intervals) > 0 ? ` (+${p.gap_intervals} gap)` : '';
  return (
    `P${fmt(p.slot, '?')} (${fmt(p.day, '')}): ${fmt(p.start)} - ${fmt(p.end)}` +
    ` | ${fmt(p.real_intervals, 0)} slots${gap} | ${fmt(p.kwh, 0)} kWh | ${fmt(p.money_lei, 0)} lei`
  );
}

function hoursText(slots) {
  const n = toNumber(slots);
  return `${((Number.isNaN(n) ? 0 : n) * 15 / 60).toFixed(1)}h (${Number.isNaN(n) ? 0 : n}x15min)`;
}

/**
 * Text model of one side (discharge / charge) of the schedule.
 * Mirrors the YAML: windows + totals when status == ok, "<status>: <message>"
 * for other states, "Not calculated" when there is no block at all.
 */
export function formatSide(kind, block, targetSocFallback) {
  const isDis = kind === 'discharge';
  const out = {
    kind,
    title: isDis ? 'Discharge' : 'Charge',
    titleExtra: '',
    color: isDis ? COLORS.discharge : COLORS.charge,
    lines: [],
    total: null,
    note: null,
  };
  if (!isDis) {
    const t = block && !isUnknown(block.target_soc) ? block.target_soc : targetSocFallback;
    out.titleExtra = `(target ${fmt(t)}%)`;
  }
  if (block && block.status === 'ok') {
    for (const p of block.periods || []) if (p.enabled) out.lines.push(formatPeriod(p));
    out.total = isDis
      ? `Total: ${fmt(block.total_kwh, 0)} kWh of ${fmt(block.usable_kwh, 0)} | ${hoursText(block.slots_scheduled)} | Revenue: ${fmt(block.total_revenue_lei, 0)} lei`
      : `Total: ${fmt(block.total_kwh, 0)} kWh of ${fmt(block.needed_kwh, 0)} | ${hoursText(block.slots_scheduled)} | Cost: ${fmt(block.total_cost_lei, 0)} lei`;
  } else if (block && block.status !== 'disabled') {
    out.note = `${fmt(block.status)}: ${block.message ?? ''}`;
  } else {
    out.note = 'Not calculated';
  }
  return out;
}

/**
 * Whole schedule card text model.
 * input: {attrs (sensor.opcom_schedule attributes), autoDischarge, autoCharge,
 *         isDischarging, isCharging, targetSoc}
 */
export function formatSchedule(input) {
  const a = input.attrs || {};
  const sides = [];
  if (input.autoDischarge) sides.push(formatSide('discharge', a.discharge, null));
  if (input.autoCharge) sides.push(formatSide('charge', a.charge, input.targetSoc));
  return {
    battery:
      `Battery: ${fmt(a.current_soc)}% | ${fmt(a.battery_voltage)}V` +
      ` | Last: ${fmt(a.timestamp)} | Cycle: ${fmt(a.cycle)}`,
    discharging: !!input.isDischarging,
    charging: !!input.isCharging,
    sides,
  };
}

// ---------------------------------------------------------------- fetch health
/**
 * Fetch health line derived from sensor.opcom_fetch_status (+ attributes).
 * input: {status, fetching, tomorrowAvailable, lastSuccessMs, fetchIntervalMin, nowMs}
 * -> {level: ok|info|warn|error|muted, text}
 */
export function formatHealth(input) {
  const st = isUnknown(input.status) ? '' : String(input.status);
  if (input.fetching) return { level: 'warn', text: '\u{1F504} READING FROM OPCOM\u2026' };
  if (st === 'NEW_DAY') return { level: 'ok', text: '\u2713 OPCOM: new-day data just arrived' };
  if (st === 'SKIPPED_HAVE_TOMORROW')
    return { level: 'ok', text: '\u2713 OPCOM: have tomorrow (polling paused)' };
  if (st === 'NETWORK_DOWN' || st === 'OPCOM_UNREACHABLE' || st === 'PARSE_ERROR')
    return { level: 'error', text: `\u2717 OPCOM: fetch error (${st})` };
  if (st === 'SAME_DATA' || st === 'INIT' || st === '') {
    if (input.tomorrowAvailable)
      return { level: 'ok', text: '\u2713 OPCOM: have tomorrow (polling paused)' };
    const interval = toNumber(input.fetchIntervalMin);
    if (
      Number.isFinite(input.lastSuccessMs) &&
      Number.isFinite(input.nowMs) &&
      interval > 0 &&
      input.nowMs - input.lastSuccessMs > 2 * interval * 60000
    )
      return { level: 'warn', text: '\u26A0 OPCOM: STALE (no fetch in > 2\u00D7interval)' };
    if (st === 'SAME_DATA')
      return { level: 'info', text: "\u231B OPCOM: waiting for tomorrow's prices" };
    return { level: 'muted', text: st ? `OPCOM: ${st}` : `OPCOM: ${DASH}` };
  }
  return { level: 'muted', text: `OPCOM: ${st}` };
}

// ---------------------------------------------------------------- price summary
const kwhText = (mwh) => {
  const n = toNumber(mwh);
  return Number.isNaN(n) ? DASH : (n / 1000).toFixed(3);
};

/**
 * Price summary as in the YAML header: current lei/kWh, today min/max,
 * tomorrow min/max when available, expected discharge revenue when auto-discharge is on.
 */
export function formatPriceSummary(i) {
  const cur = toNumber(i.currentKwh);
  const rev = toNumber(i.dischargeRevenue);
  return {
    current: Number.isNaN(cur) ? DASH : String(i.currentKwh),
    unit: 'lei/kWh',
    today: { min: kwhText(i.todayMin), max: kwhText(i.todayMax), avg: kwhText(i.todayAvg) },
    tomorrow: i.tomorrowAvailable
      ? { min: kwhText(i.tomorrowMin), max: kwhText(i.tomorrowMax) }
      : null,
    revenue: i.autoDischarge && !Number.isNaN(rev) ? rev : null,
  };
}

// ---------------------------------------------------------------- chart model
function niceNum(x, round) {
  const exp = Math.floor(Math.log10(x));
  const f = x / Math.pow(10, exp);
  let nf;
  if (round) nf = f < 1.5 ? 1 : f < 3 ? 2 : f < 7 ? 5 : 10;
  else nf = f <= 1 ? 1 : f <= 2 ? 2 : f <= 5 ? 5 : 10;
  return nf * Math.pow(10, exp);
}

/** Nice axis [lo, hi] + ticks covering [min, max]. */
export function niceScale(min, max, count = 5) {
  let lo = min;
  let hi = max;
  if (!(hi > lo)) hi = lo + 1;
  const step = niceNum(niceNum(hi - lo, false) / (count - 1), true);
  lo = Math.floor(lo / step) * step;
  hi = Math.ceil(hi / step) * step;
  const ticks = [];
  for (let v = lo; v <= hi + step / 2; v += step) ticks.push(Number(v.toFixed(6)));
  return { lo, hi, step, ticks };
}

const r2 = (n) => Math.round(n * 100) / 100;

/** Step line path (+ closed area path down to `baseY`) over slot points; gaps on null prices. */
function stepPaths(points, baseY) {
  const runs = [];
  let cur = null;
  for (const p of points) {
    if (p.price === null) {
      cur = null;
      continue;
    }
    if (!cur) {
      cur = [];
      runs.push(cur);
    }
    cur.push(p);
  }
  let line = '';
  let area = '';
  for (const run of runs) {
    let d = `M${r2(run[0].x)} ${r2(run[0].y)}`;
    for (let i = 1; i < run.length; i++) d += `H${r2(run[i].x)}V${r2(run[i].y)}`;
    const last = run[run.length - 1];
    d += `H${r2(last.xEnd)}`;
    line += (line ? ' ' : '') + d;
    area += `${area ? ' ' : ''}${d}V${r2(baseY)}H${r2(run[0].x)}Z`;
  }
  return { line, area };
}

/** Slot points of one day: times from apex when present (authoritative), else i*15min from local midnight. */
function dayPoints(day, midnightMs) {
  const prices = parsePrices(day && day.prices);
  const apex = parseApex(day && day.apex);
  const pts = [];
  if (apex) {
    for (let i = 0; i < apex.length; i++) {
      const fromList = prices.length === apex.length ? prices[i] : undefined;
      pts.push({ i, t: apex[i][0], price: fromList !== undefined ? fromList : apex[i][1] });
    }
  } else {
    for (let i = 0; i < prices.length; i++)
      pts.push({ i, t: midnightMs + i * SLOT_MS, price: prices[i] });
  }
  for (let i = 0; i < pts.length; i++) {
    const nxt = pts[i + 1];
    pts[i].tEnd = nxt && nxt.t > pts[i].t ? nxt.t : pts[i].t + SLOT_MS;
  }
  return pts;
}

function windowRects(kind, block, on, dates, hasPrices, tz, tx, plot, t0, t1) {
  const out = [];
  if (!on || !block || block.status !== 'ok') return out;
  for (const p of block.periods || []) {
    if (!p.enabled || !p.start || !p.end) continue;
    const isTomorrow = String(p.day || 'today').includes('tomorrow');
    const date = isTomorrow ? dates.tomorrow : dates.today;
    if (!hasPrices[isTomorrow ? 'tomorrow' : 'today']) continue;
    const s = hmToMinutes(p.start);
    const e = hmToMinutes(p.end);
    if (!s || !e) continue;
    const startMs = wallToEpoch(date, s[0], s[1], tz);
    let endMs;
    // legacy convention: last slot of the day ends "23:59" == midnight
    if (e[0] === 23 && e[1] === 59) endMs = wallToEpoch(addDays(date, 1), 0, 0, tz);
    else {
      endMs = wallToEpoch(date, e[0], e[1], tz);
      if (endMs <= startMs) endMs = wallToEpoch(addDays(date, 1), e[0], e[1], tz);
    }
    const a = Math.max(startMs, t0);
    const b = Math.min(endMs, t1);
    if (b <= a) continue;
    out.push({
      kind,
      day: isTomorrow ? 'tomorrow' : 'today',
      start: p.start,
      end: p.end,
      startMs,
      endMs,
      x: r2(tx(a)),
      w: r2(tx(b) - tx(a)),
      y: plot.y,
      h: plot.h,
      color: kind === 'discharge' ? COLORS.discharge : COLORS.charge,
    });
  }
  return out;
}

/**
 * Geometry of the 48h price chart (today midnight -> day-after midnight, local zone).
 *
 * input: {tz, nowMs, width, height,
 *         today: {date, prices, apex}, tomorrow: {date, prices, apex},
 *         discharge: {on, block}, charge: {on, block}}
 * -> {width,height,plot,t0,t1,yMin,yMax,yTicks,xTicks,zeroY,series[],windows[],nowX,hasData}
 *
 * TODO(v1.1): history / day-offset navigation (the YAML chart_day_offset); v1 shows today+tomorrow only.
 */
export function buildChartModel(input) {
  const tz = input.tz;
  const width = input.width || 900;
  const height = input.height || 340;
  const nowMs = Number.isFinite(input.nowMs) ? input.nowMs : Date.now();
  const margin = { l: 54, r: 14, t: 14, b: 36 };
  const plot = {
    x: margin.l,
    y: margin.t,
    w: Math.max(10, width - margin.l - margin.r),
    h: Math.max(10, height - margin.t - margin.b),
  };

  const todayDate = DATE_RE.test(input.today?.date || '') ? input.today.date : dateOf(nowMs, tz);
  const tomorrowDate = DATE_RE.test(input.tomorrow?.date || '')
    ? input.tomorrow.date
    : addDays(todayDate, 1);
  const dates = { today: todayDate, tomorrow: tomorrowDate };
  const t0 = wallToEpoch(todayDate, 0, 0, tz);
  const t1 = wallToEpoch(addDays(todayDate, 2), 0, 0, tz);
  const span = t1 - t0;
  const tx = (t) => plot.x + ((t - t0) / span) * plot.w;

  const defs = [
    { id: 'today', label: 'Today', color: COLORS.today, date: todayDate, src: input.today },
    { id: 'tomorrow', label: 'Tomorrow', color: COLORS.tomorrow, date: tomorrowDate, src: input.tomorrow },
  ];
  const raw = defs.map((d) => ({
    ...d,
    pts: dayPoints(
      { prices: d.src && d.src.prices, apex: d.src && d.src.apex },
      wallToEpoch(d.date, 0, 0, tz),
    ),
  }));

  // y scale: include 0 and any negative price
  let dMin = 0;
  let dMax = 0;
  let any = false;
  for (const s of raw)
    for (const p of s.pts)
      if (p.price !== null) {
        any = true;
        dMin = Math.min(dMin, p.price);
        dMax = Math.max(dMax, p.price);
      }
  const scale = niceScale(any ? dMin : 0, any ? dMax : 100);
  const yMin = scale.lo;
  const yMax = scale.hi;
  const ty = (v) => plot.y + plot.h * (1 - (v - yMin) / (yMax - yMin));
  const zeroY = ty(0);

  const series = [];
  for (const s of raw) {
    if (!s.pts.length) continue;
    const points = s.pts.map((p) => ({
      i: p.i,
      t: p.t,
      tEnd: p.tEnd,
      price: p.price,
      x: r2(tx(p.t)),
      xEnd: r2(tx(p.tEnd)),
      y: p.price === null ? null : r2(ty(p.price)),
    }));
    const { line, area } = stepPaths(points, zeroY);
    series.push({ id: s.id, label: s.label, color: s.color, date: s.date, count: points.length, points, path: line, area });
  }

  const hasPrices = {
    today: !!series.find((s) => s.id === 'today'),
    tomorrow: !!series.find((s) => s.id === 'tomorrow'),
  };
  const windows = [
    ...windowRects('discharge', input.discharge?.block, !!input.discharge?.on, dates, hasPrices, tz, tx, plot, t0, t1),
    ...windowRects('charge', input.charge?.block, !!input.charge?.on, dates, hasPrices, tz, tx, plot, t0, t1),
  ];

  // x ticks every 3 hours of wall-clock time over the two local days
  const xTicks = [];
  for (const date of [todayDate, tomorrowDate]) {
    for (let h = 0; h < 24; h += 3) {
      const t = wallToEpoch(date, h, 0, tz);
      if (t < t0 || t >= t1) continue;
      xTicks.push({ t, x: r2(tx(t)), label: `${pad2(h)}:00`, dayLabel: h === 0 ? date : null });
    }
  }

  return {
    width,
    height,
    plot,
    margin,
    tz,
    t0,
    t1,
    dates,
    yMin,
    yMax,
    yTicks: scale.ticks.map((v) => ({ value: v, y: r2(ty(v)) })),
    xTicks,
    zeroY: r2(zeroY),
    series,
    windows,
    nowX: nowMs >= t0 && nowMs <= t1 ? r2(tx(nowMs)) : null,
    nowMs,
    hasData: any,
  };
}

/** Point under chart x coordinate (viewBox units), or null. */
export function findPoint(model, x) {
  for (const s of model.series) {
    for (const p of s.points) if (x >= p.x && x < p.xEnd) return { series: s, point: p };
  }
  return null;
}

/** Tooltip text for a point: time + price. */
export function formatTooltip(model, hit) {
  const { series, point } = hit;
  const price = point.price;
  const clock = clockOf(point.t, model.tz);
  const day = series.date ? series.date.slice(5) : series.label;
  if (price === null) return `${day} ${clock} \u2013 ${DASH}`;
  return `${day} ${clock} \u2013 ${price.toFixed(2)} lei/MWh (${(price / 1000).toFixed(4)} lei/kWh)`;
}
