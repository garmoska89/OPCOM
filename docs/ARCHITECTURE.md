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
