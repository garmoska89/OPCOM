// Realistic hass.states fixtures (mirrors what the integration produces).

export const TZ = 'Europe/Bucharest';

export function st(state, attributes = {}) {
  return { state: String(state), attributes };
}

export function slotsOfDay(n, base = 200) {
  return Array.from({ length: n }, (_, i) => base + i);
}

export const DISCHARGE_OK = {
  status: 'ok',
  usable_kwh: 24.5,
  slots_needed: 12,
  slots_scheduled: 12,
  windows_count: 2,
  periods: [
    { slot: 1, start: '18:00', end: '19:30', day: 'today', intervals: 6, real_intervals: 6, gap_intervals: 0, kwh: 12.25, avg_price: 880.5, money_lei: 10.78, enabled: true },
    { slot: 2, start: '20:00', end: '21:30', day: 'today', intervals: 6, real_intervals: 6, gap_intervals: 1, kwh: 12.25, avg_price: 850, money_lei: 10.41, enabled: true },
    { slot: 3, start: '06:00', end: '07:00', day: 'tomorrow', intervals: 4, real_intervals: 4, gap_intervals: 0, kwh: 8, avg_price: 700, money_lei: 5.6, enabled: false },
  ],
  total_revenue_lei: 21.19,
  total_kwh: 24.5,
  message: 'W1: 18:00-19:30',
};

export const CHARGE_OK = {
  status: 'ok',
  needed_kwh: 15.2,
  target_soc: 80,
  slots_needed: 8,
  slots_scheduled: 8,
  windows_count: 1,
  periods: [
    { slot: 1, start: '03:00', end: '05:00', day: 'tomorrow', intervals: 8, real_intervals: 8, gap_intervals: 0, kwh: 15.2, avg_price: 150, money_lei: 2.28, enabled: true },
  ],
  total_cost_lei: 2.28,
  total_kwh: 15.2,
};

/** Full set of states with sane values. Override per test via `over`. */
export function makeStates(over = {}) {
  const num = (v, unit, min, max, step) => st(v, { unit_of_measurement: unit, min, max, step });
  const base = {
    'sensor.opcom_prices': st('2026-12-14', {
      today_date: '2026-12-14',
      tomorrow_date: '2026-12-15',
      today_prices: slotsOfDay(96, 200),
      tomorrow_prices: slotsOfDay(96, 300),
      apex_today: [],
      apex_tomorrow: [],
    }),
    'sensor.opcom_schedule': st('14:05', {
      timestamp: '14:05',
      cycle: '14:00 to 14:00 (+1d)',
      current_soc: 63,
      battery_voltage: 51.2,
      discharge: DISCHARGE_OK,
      charge: CHARGE_OK,
    }),
    'sensor.opcom_fetch_status': st('NEW_DAY', {
      last_success: '2026-12-14T12:00:00+00:00',
      last_fetch: '2026-12-14T12:00:05+00:00',
      feed_date: '2026-12-14',
      fetching: false,
    }),
    'sensor.opcom_current_price': st(250.5, { unit_of_measurement: 'lei/MWh' }),
    'sensor.opcom_current_price_kwh': st(0.2505, { unit_of_measurement: 'lei/kWh' }),
    'sensor.opcom_today_min': st(200, { unit_of_measurement: 'lei/MWh' }),
    'sensor.opcom_today_max': st(295, { unit_of_measurement: 'lei/MWh' }),
    'sensor.opcom_today_average': st(247.5, { unit_of_measurement: 'lei/MWh' }),
    'sensor.opcom_tomorrow_min': st(300, { unit_of_measurement: 'lei/MWh' }),
    'sensor.opcom_tomorrow_max': st(395, { unit_of_measurement: 'lei/MWh' }),
    'sensor.opcom_window_queue': st('D:2 C:1'),
    'sensor.opcom_discharged_slot': st(0),
    'sensor.opcom_charged_slot': st(0),
    'binary_sensor.opcom_tomorrow_available': st('on'),
    'binary_sensor.opcom_is_discharging': st('off'),
    'binary_sensor.opcom_is_charging': st('off'),
    'binary_sensor.opcom_is_fetching': st('off'),
    'switch.opcom_auto_discharge': st('on'),
    'switch.opcom_auto_charge': st('on'),
    'switch.opcom_notifications': st('off'),
    'button.opcom_recalculate_now': st('unknown'),
    'button.opcom_fetch_now': st('unknown'),
    'button.opcom_gross_money_previous_day': st('unknown'),
    'button.opcom_gross_money_next_day': st('unknown'),
    'button.opcom_gross_money_today': st('unknown'),
    'date.opcom_gross_money_day': st('2026-12-14'),
    'time.opcom_cycle_start_time': st('14:00:00'),
    'sensor.opcom_battery_export_today': st(3.2, { unit_of_measurement: 'kWh' }),
    'sensor.opcom_battery_import_today': st(1.1, { unit_of_measurement: 'kWh' }),
    'sensor.opcom_battery_revenue_today': st(4.5, { unit_of_measurement: 'lei' }),
    'sensor.opcom_battery_cost_today': st(0.7, { unit_of_measurement: 'lei' }),
    'sensor.opcom_battery_profit_today': st(3.8, { unit_of_measurement: 'lei' }),
    'sensor.opcom_gross_money_day': st('2026-12-14'),
    'sensor.opcom_gross_money_export_kwh': st(3.2, { unit_of_measurement: 'kWh' }),
    'sensor.opcom_gross_money_import_kwh': st(1.1, { unit_of_measurement: 'kWh' }),
    'sensor.opcom_gross_money_revenue': st(4.5, { unit_of_measurement: 'RON' }),
    'sensor.opcom_gross_money_cost': st(0.7, { unit_of_measurement: 'RON' }),
    'sensor.opcom_gross_money_net': st(3.8, { unit_of_measurement: 'RON' }),
    'sensor.opcom_gross_money_month': st('2026-12', { days_counted: 14 }),
    'sensor.opcom_gross_money_month_export_kwh': st(40, { unit_of_measurement: 'kWh' }),
    'sensor.opcom_gross_money_month_import_kwh': st(20, { unit_of_measurement: 'kWh' }),
    'sensor.opcom_gross_money_month_revenue': st(50, { unit_of_measurement: 'RON' }),
    'sensor.opcom_gross_money_month_cost': st(10, { unit_of_measurement: 'RON' }),
    'sensor.opcom_gross_money_month_net': st(40, { unit_of_measurement: 'RON' }),
    'number.opcom_battery_capacity_ah': num(1000, 'Ah', 5, 2000, 5),
    'number.opcom_battery_min_soc': num(20, '%', 5, 80, 1),
    'number.opcom_battery_max_discharge_a': num(200, 'A', 1, 500, 1),
    'number.opcom_min_price_threshold': num(0, 'lei/MWh', 0, 5000, 10),
    'number.opcom_discharge_extra_taxes': num(0, 'RON/kWh', 0, 10, 0.01),
    'number.opcom_discharge_tva': num(0, '%', 0, 100, 0.1),
    'number.opcom_charge_target_soc': num(80, '%', 10, 100, 1),
    'number.opcom_max_charge_current_a': num(100, 'A', 1, 500, 1),
    'number.opcom_max_charge_price': num(500, 'lei/MWh', 0, 5000, 10),
    'number.opcom_charge_extra_taxes': num(0, 'RON/kWh', 0, 10, 0.01),
    'number.opcom_charge_tva': num(0, '%', 0, 100, 0.1),
    'number.opcom_recalc_interval_min': num(30, 'min', 5, 120, 5),
    'number.opcom_fetch_interval_min': num(30, 'min', 5, 120, 5),
  };
  return { ...base, ...over };
}

export function makeHass(states, calls = []) {
  return {
    states,
    config: { time_zone: TZ },
    callService: (domain, service, data) => {
      calls.push({ domain, service, data });
      return Promise.resolve();
    },
  };
}
