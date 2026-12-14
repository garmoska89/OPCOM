# OPCOM native integration - architecture

Domain: `opcom` (folder `custom_components/opcom`). Branch: `native_integration`.
Legacy YAML on `main` is the behavioural reference. Telemetry is REMOVED.
Test env: `./.venv-ha/Scripts/python.exe -m pytest tests` (Python 3.13, HA 2026.2.3,
pytest-homeassistant-custom-component). Run from repo root. Use forward slashes in bash.

## Layering (pure modules have NO homeassistant imports and are unit-tested alone)

| Module | Kind | Responsibility |
|---|---|---|
| `const.py`, `models.py` | pure | constants, `PriceDay`, `PriceData` (already written, may be extended) |
| `prices.py` | pure | parse OPCOM RSS body, DST-aware slot mapping (`slot_starts(day)`), price lookups, stats |
| `optimizer.py` | pure | port of `scripts/opcom_battery_calc.py` as pure functions |
| `money.py` | pure | taxes formula, per-slot ledger math, day/month aggregation |
| `coordinator.py` | HA | `OpcomPriceCoordinator` (fetch, latch, rotate, smart poll, Store) |
| `controller.py` | HA | schedule coordinator: builds optimizer params from settings + states, applies to inverter, safety |
| `settings.py` | HA | `OpcomSettings` (all user numbers/switches/time), persisted with `Store`, dispatcher notify |
| `ledger.py` | HA | energy accumulation from grid power sensors into `Store`, uses `money.py` |
| platforms | HA | `sensor`, `binary_sensor`, `number`, `switch`, `time`, `date`, `button` |
| `config_flow.py` | HA | brand -> device (discovered) -> grid sensors; options flow |

## Rules every module must follow
- Prices: lei/MWh everywhere internally. kWh price = /1000 only at the edge.
- Time: always `zoneinfo.ZoneInfo("Europe/Bucharest")` (`const.MARKET_TZ`) for slot math; slot keys are UTC datetimes. Day may have 92/96/100 slots.
- Taxes: money per kWh = `(price_lei_per_kwh + extra_taxes) * (1 + tva/100)`. Charge inputs apply to import cost, discharge inputs to export revenue. Taxes NEVER change slot selection or thresholds (thresholds compare raw spot lei/MWh). Defaults 0.
- No file I/O outside `homeassistant.helpers.storage.Store`. No shell, no sqlite, no `/config/packages` paths.
- No blocking calls in the event loop.
- Negative prices are valid in the OPCOM feed.
- Keep legacy unique_ids where one existed (see below) so users can migrate entity ids.

## Entity map (unique_id = legacy id; entity_id stays `<domain>.opcom_...`)
Prices: sensor `opcom_prices` (state=data date, attrs today_prices/tomorrow_prices/today_date/tomorrow_date, unrecorded),
`opcom_current_price` (lei/MWh), `opcom_today_avg` (name "OPCOM Today Average"), `opcom_today_min`, `opcom_today_max`,
`opcom_current_price_kwh`, `opcom_tomorrow_min`, `opcom_tomorrow_max`, binary_sensor `opcom_tomorrow_available`,
diagnostic sensor `opcom_fetch_status`, button `opcom_fetch_now`.
Schedule: sensor `opcom_schedule` (attrs timestamp/cycle/current_soc/battery_voltage/discharge/charge, same schema as legacy JSON),
binary_sensor `opcom_is_discharging`, `opcom_is_charging`, sensors `opcom_discharged_slot`, `opcom_charged_slot` (attr price_active).
Settings (number/switch/time): see legacy `opcom_battery_config.yaml` (capacity, min_soc, max_discharge_a, min_price_threshold,
discharge_extra_taxes, discharge_tva, charge_target_soc, max_charge_current_a, max_charge_price, charge_extra_taxes, charge_tva,
recalc_interval_min, fetch_interval_min, auto_discharge, auto_charge, notifications, cycle_start_time).
Money: sensors `opcom_battery_{export,import}_today`, `opcom_battery_{revenue,cost,profit}_today`,
`opcom_gross_money_*` (day + month), date entity `opcom_gross_money_day`.

## Known legacy bugs to FIX in the port (not copy)
1. DST days (92/100 slots) were silently ignored; support them.
2. Window crossing midnight produced start>end (inverter cannot represent); split at 00:00.
3. Unavailable SoC/voltage became 0/48; refuse to plan instead.
4. Negative prices not parsed.
5. `total_increasing` on monthly money; use `total` + `last_reset`.
6. Live "today" money used the daily average price; use per-slot price.
7. Cycle string repeated start for both ends.

## HA-layer contracts (all workers MUST follow; files already written: const.py, models.py, settings.py, runtime.py, prices.py, optimizer.py, money.py)

Pure-module APIs (read the files for exact signatures): `prices.py` (parse_feed, slot_starts, price_at, day_stats, rotate_and_latch,
to_apex_series, classify_feed), `optimizer.py` (compute_schedule(today_prices, tomorrow_prices, now, cycle_start, tz, Params) -> dict, clear_side_result),
`money.py` (Taxes, SlotIntegrator, record_slot, day_report, month_report, live_today_money, prune_ledger, local_day_key).

### `OpcomSettings` (settings.py) - already written
`settings.get(key)`, `await settings.async_set(key, value)`, `settings.async_add_listener(cb(key, old, new)) -> unsub`, `SETTINGS`/`SETTING_BY_KEY`/`TAX_KEYS`.
Keys: battery_capacity_ah, battery_min_soc, battery_max_discharge_a, min_price_threshold, discharge_extra_taxes, discharge_tva, charge_target_soc,
max_charge_current_a, max_charge_price, charge_extra_taxes, charge_tva, recalc_interval_min, fetch_interval_min, chart_day_offset (numbers, float),
cycle_start_time (datetime.time), auto_discharge, auto_charge, notifications (bool).

### `OpcomPriceCoordinator` (coordinator.py) - DataUpdateCoordinator[PriceData]
`__init__(hass, entry, settings, session=None)`; `async_load()` (restore PriceData days from Store); `async_force_fetch()` (Fetch Now, bypasses gating);
`data: PriceData` (models.PriceData: today, tomorrow: PriceDay|None, last_status, last_fetch_ts, last_success_ts, feed_date, fetching);
properties: `current_price` (lei/MWh|None), `current_price_kwh`, `tomorrow_available: bool`. Pushes updates at every 15-min boundary.
Fires events EVENT_FETCH_STARTED/COMPLETED. update_interval follows settings fetch_interval_min; skip HTTP when tomorrow already latched (status SKIPPED_HAVE_TOMORROW)
except Fetch Now. Network via aiohttp `async_get_clientsession`, retries, never raises on transient failure (keeps previous data, status NETWORK_DOWN etc).

### `OpcomController` (controller.py) - DataUpdateCoordinator[dict]
`__init__(hass, entry, settings, prices)`. `data` = schedule dict with SAME schema as optimizer.compute_schedule output (+ "is_discharging","is_charging" bools).
`async_recalculate()` (build Params from settings + inverter states, compute, apply to inverter, push update), `inverter_entity(role) -> str|None` (const.INVERTER_ENTITIES,
device from entry.data[CONF_DEVICE]), `is_discharging`, `is_charging`, `battery_soc`, `battery_voltage`. Implements apply/wipe/safety/grace exactly per docs/legacy_schedule_spec.md.

### `OpcomLedger` (ledger.py)
`__init__(hass, entry, settings, prices)`, `async_load()`, `async_start()`/`async_stop()`; subscribes to the configured grid power entities
(entry.data[CONF_GRID_POWER_ENTITIES], summed; CONF_INVERT_GRID_SIGN), feeds money.SlotIntegrator, records closed slots with price from prices coordinator, persists via Store.
Read API: `day_report(day: date)`, `month_report(ym: str)`, `today_live() -> (revenue,cost,profit)`, `today_energy() -> (export_kwh, import_kwh)`, `selected_day` (date) + `async_set_selected_day(date)`, `async_backfill(days)` (recorder, optional/best-effort). Listener API: `async_add_listener(cb)`.

### Platforms
All entities: `_attr_has_entity_name = False`, explicit `_attr_name = "OPCOM <Thing>"`, `unique_id` = legacy unique_id where listed in docs/ARCHITECTURE.md entity map,
else `f"{entry.entry_id}_{key}"`-style stable string; one `DeviceInfo(identifiers={(DOMAIN, entry.entry_id)}, name="OPCOM", manufacturer=MANUFACTURER)`.
Entities read `entry.runtime_data` (runtime.OpcomRuntime). Use CoordinatorEntity or dispatcher/listener callbacks; RestoreEntity only where state is not in a Store.
