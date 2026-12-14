# OPCOM Battery Optimizer for Home Assistant

*Copyright (c) 2026 Serghei Plamadeala. All rights reserved. Contact: +40 757 294 327*

## Telemetry (anonymous usage reporting)

This project sends an anonymous usage snapshot to the author's Google Sheet
on HA startup and once per day at 23:50. The goal is to understand how many
installations exist, what hardware they run on, and how much money the app
earns in production.

**What is collected** (full list in `opcom_debug.yaml` -> `rest_command.opcom_telemetry_post`):

- Identity: HA instance_id (UUID), public IP, hostname, country, city
- Home Assistant: version
- Hardware: Solis inverter model (fixed string), serial (from the selected inverter device)
- Earnings: current month (YYYY-MM) + net lei revenue + export kWh + import kWh
- Report timestamp (updated_on)

**What is NOT collected**: names, emails, exact coordinates, billing/account
info, interval-level price data, SoC history, slot schedules.

**How to opt out**: there are two ways, both opt-out of all data sending:

1. **File-based (recommended for Git deployments)**: edit
   `opcom_battery_config.yaml`, find `opcom_telemetry_enabled`, and
   uncomment the line `# initial: off`. Reload HA. The helper will start
   up as "off" after every HA restart.
2. **UI-based (quick toggle)**: Settings → Devices & Services → Helpers →
   search for `opcom_telemetry_enabled` → toggle off. Change persists
   across restarts.

The helper is intentionally NOT added to any dashboard so it stays out
of the way during normal use. The `automation.opcom_telemetry_send`
checks this helper as a condition before every POST — when off, nothing
is sent.

**Transport**: HTTPS POST via HA's native `rest_command` service to a
Google Apps Script webhook. The URL is defined in `opcom_debug.yaml`.
Failures appear in HA logs only (no notifications). HA retries on the
next scheduled run (startup / 23:50 daily).

A complete Home Assistant integration that fetches Romanian electricity spot
prices from OPCOM (PZU 15-minute market), optimizes battery charge/discharge
schedules to maximize profit, and controls a Solis inverter via Modbus.

## Overview

The system automatically:

1. **Fetches** OPCOM PZU prices (configurable, default every 30 minutes; 96 intervals per day, 15-min each). Smart-poll pauses once tomorrow is latched.
2. **Stores** today's and tomorrow's prices with automatic day rotation at midnight
3. **Optimizes** battery discharge (sell at highest prices) and charge (buy at lowest prices) over a rolling cycle window
4. **Controls** the Solis inverter time-of-use **slot 1 only** (single-slot queue model). The optimizer produces a full ordered queue; HA plays the next window on slot 1.
5. **Tracks** energy exported/imported and calculates daily revenue, cost, and profit
6. **Visualizes** prices, scheduled periods (past and future), and monthly financial review

### Generic inverter architecture (2026-11)

The entire pipeline is **brand- and device-agnostic**. Only two helpers drive it:

- `input_select.opcom_inverter_type` — brand selection: `None` / `Solis` / `Deye`
- `input_select.opcom_inverter_device` — device prefix (e.g. `solis_s6_eh3p_master`,
  `solis_s6_eh3p_slave`), auto-populated by `automation.opcom_scan_inverter_devices`
  which scans HA state for `sensor.<prefix>_battery_soc` entities matching the
  selected brand.

### Entity Registry pattern

All brand-specific entity naming lives in **one file** —
`opcom_inverter_entities.yaml`. It defines ~14 template sensors
(`sensor.opcom_entity_*`) that each resolve to the real inverter entity_id for
the currently-selected brand+device:

| Registry sensor | Resolves to (Solis example) |
|---|---|
| `sensor.opcom_entity_battery_soc` | `sensor.solis_s6_eh3p_master_battery_soc` |
| `sensor.opcom_entity_battery_voltage` | `sensor.solis_s6_eh3p_master_battery_voltage` |
| `sensor.opcom_entity_grid_power_net` | `sensor.solis_s6_eh3p_master_grid_power_net` |
| `sensor.opcom_entity_serial_number` | `sensor.solis_s6_eh3p_master_serial_number` |
| `sensor.opcom_entity_discharge_switch` | `switch.solis_s6_eh3p_master_grid_time_of_use_discharge_period_1` |
| `sensor.opcom_entity_discharge_start` | `time.solis_s6_eh3p_master_grid_time_of_use_discharge_start_slot_1` |
| `sensor.opcom_entity_discharge_end` | `time.solis_s6_eh3p_master_grid_time_of_use_discharge_end_slot_1` |
| `sensor.opcom_entity_discharge_current` | `number.solis_s6_eh3p_master_grid_time_of_use_discharge_battery_current_slot_1` |
| `sensor.opcom_entity_discharge_cutoff` | `number.solis_s6_eh3p_master_grid_time_of_use_discharge_cut_off_soc_slot_1` |
| `sensor.opcom_entity_charge_switch` | `switch.solis_s6_eh3p_master_grid_time_of_use_charging_period_1` |
| `sensor.opcom_entity_charge_start` | `time.solis_s6_eh3p_master_grid_time_of_use_charge_start_slot_1` |
| `sensor.opcom_entity_charge_end` | `time.solis_s6_eh3p_master_grid_time_of_use_charge_end_slot_1` |
| `sensor.opcom_entity_charge_current` | `number.solis_s6_eh3p_master_grid_time_of_use_charge_battery_current_slot_1` |
| `sensor.opcom_entity_charge_cutoff` | `number.solis_s6_eh3p_master_grid_time_of_use_charge_cut_off_soc_slot_1` |

**Consumers** (apply/wipe scripts, template sensors, dashboards) read the
registry sensors and use the returned string as an entity_id:

```jinja
{% set sw = states('sensor.opcom_entity_discharge_switch') %}
{{ states(sw) }}   # live state of the real inverter switch
```

**To support a new brand** (or fix Deye naming once hardware is available):
edit only `opcom_inverter_entities.yaml`. The Deye block today is a clone of
Solis naming, flagged with `TODO` comments. Every consumer picks up the new
naming automatically — zero other edits needed.

Visible in HA Developer Tools → States as `sensor.opcom_entity_*` — great
for debugging ("what entity_id is OPCOM targeting right now?").

## Architecture

```
OPCOM RSS Feed (https://www.opcom.ro/PricePT15M)
       |
       |  curl + sed (every opcom_fetch_interval_min, smart-poll)
       v
sensor.opcom_raw_data
  state: "2026-09-02" (feed date)
  attr:  prices: [96 floats]
       |
       |  trigger-based template (on change + midnight + every 15 min)
       v
sensor.opcom_prices
  attr:  today_prices: [96 floats]      <- latched
  attr:  tomorrow_prices: [96 floats]   <- latched
  attr:  today_date / tomorrow_date
       |
       v
sensor.opcom_current_price         (current 15-min interval)
sensor.opcom_current_price_kwh     (same in lei/kWh)
sensor.opcom_today_average / min / max
sensor.opcom_tomorrow_min / max
sensor.opcom_tomorrow_available
       |
       |  Python optimizer (every opcom_recalc_interval_min minutes)
       v
opcom_write_input.py  -->  opcom_battery_input.json
opcom_battery_calc.py -->  opcom_battery_schedule.json
       |
       v
sensor.opcom_schedule
  attr:  discharge: { status, periods: [full queue, ordered], revenue, ... }
  attr:  charge: { status, periods: [full queue, ordered], cost, ... }
       |
       |  Single-slot queue model: HA writes periods[0] to inverter SLOT 1,
       |  advances the queue when the current window ends, wipes slot 1
       |  when the queue is empty.
       v
Apply to Inverter (composed entity ids from input_select.opcom_inverter_device)
  - Slot 1 only: start time, end time, current (A), cut-off SoC, enable switch
  - Composed:
      switch.{dev}_grid_time_of_use_{discharge,charging}_period_1
      time.{dev}_grid_time_of_use_{discharge,charge}_{start,end}_slot_1
      number.{dev}_grid_time_of_use_{discharge,charge}_{battery_current,cut_off_soc}_slot_1
  - Skip-if-unchanged: no write when live register values already match target
       |
       v
Energy Tracking
  sensor.opcom_grid_export_power / import_power  (W, from {dev}_grid_power_net)
  sensor.opcom_grid_export_energy / import_energy (kWh, Riemann sum)
  sensor.opcom_battery_export_today / import_today (daily utility meters)
  sensor.opcom_battery_revenue_today / cost_today / profit_today
       |
       v
Dashboard Cards
  - OPCOM Electricity Prices (chart with past/future discharge/charge overlays)
  - OPCOM Battery Schedule (slot 1 status, controls, recalculate button)
  - OPCOM Inverter Setup (brand + device picker)
  - OPCOM Monthly Review (daily revenue/cost bar chart + profit line)
```

## Design Decisions

### Price Fetching (No Python)

The OPCOM RSS feed is fetched using `curl` + `sed` via HA's `command_line` sensor.
No Python is needed for this part. The shell command extracts the date and 96 prices
from the XML/RSS body and outputs JSON that HA parses with `json_attributes`.
Only POSIX tools are used (compatible with HA's Alpine-based container).

### Today/Tomorrow Latching

The OPCOM feed contains only one day's data at a time. A trigger-based template
sensor acts as a **latch**:

- Feed date == today -> store in `today_prices`, keep `tomorrow_prices`
- Feed date == tomorrow -> store in `tomorrow_prices`, keep `today_prices`
- At 00:01 midnight -> rotate: `today_prices` = old `tomorrow_prices`, clear `tomorrow_prices`

This ensures both days are always available even though the feed switches.

### Rolling Cycle Window

The optimizer works on a configurable cycle (default **14:00 to 14:00 next day**).
This was chosen because:

- Solar charging peaks around midday
- By 14:00 the battery is typically full
- The expensive evening peak is 17:00-21:00
- Cheap overnight slots are 00:00-06:00
- A midday-to-midday cycle captures both the evening peak (discharge) and
  overnight lows (charge) in one planning window

### Dynamic Recalculation (single-slot queue model, 2026-11)

The schedule is recalculated every `opcom_recalc_interval_min` minutes
(configurable, default 30). On each tick:

1. Read current battery SoC and voltage from the inverter (composed from
   `input_select.opcom_inverter_device`)
2. Build the price window from now to cycle end (may span two days)
3. **Discharge**: pick the most expensive intervals above `min_price_threshold`,
   group consecutive ones into windows, exclude windows that are already in the
   past, exclude the active window from reselection
4. **Charge**: same algorithm against the cheapest intervals below
   `max_charge_price`
5. Write the resulting **ordered queue** to `sensor.opcom_schedule.attributes.{discharge,charge}.periods`
6. HA pulls `periods[0]` (next-upcoming window) and writes it to inverter
   **slot 1** via composed entity ids
7. When the active window ends, the next recalc automatically picks the new
   `periods[0]` and advances slot 1

There is **no "max periods" cap**. The optimizer produces as many windows as
the price landscape warrants; HA plays them in order on slot 1. Slots 2-6 are
never touched (and the old "ensure slots 2-6 empty" wipe scripts have been
removed - they're expected to stay empty from factory).

Charge and discharge are calculated **independently** - they don't conflict
because expensive and cheap slots are naturally far apart.

### Apply pipeline: skip-if-unchanged + active-slot preservation

The `opcom_apply_{discharge,charge}` scripts implement **three** optimizations
over a blind write:

- **Skip-if-unchanged**: if all 5 slot-1 registers already match the target
  values, no write is issued. Zero Modbus traffic in steady state.
- **Active-window preservation**: if slot 1 is currently active (switch on,
  clock inside start-end window) and the new target differs only in the end
  time, only the end time is written. Start / current / cut-off SoC / switch
  state are left untouched to avoid interrupting the active discharge/charge.
- **Gated writes**: a `write_ok` precondition requires `inverter_type == "Solis"`
  AND all 5 composed slot-1 entity ids resolve to known, non-`unavailable` HA
  states. If any composed entity is missing (e.g. wrong device prefix picked),
  the apply exits silently and no Modbus write happens.

### Residual Energy Rescheduling

If a discharge/charge period ends but the battery still has usable energy, the
system automatically reschedules on the next recalculation cycle:

1. Period ends -> `is_discharging`/`is_charging` goes `off`
2. Next recalc runs (within `opcom_recalc_interval_min`)
3. Optimizer rebuilds the queue from the remaining future intervals
4. HA writes the new `periods[0]` to slot 1

The only "loss" is that the missed peak slots are gone and can't be recovered.

### Safety Features

- **Discharge SoC cutoff**: if SoC drops below `opcom_battery_min_soc`,
  slot 1 is wiped (switch off + times zeroed). Trigger is a template that
  composes the SoC sensor id from `input_select.opcom_inverter_device`, so
  master vs slave selection is honored.
- **Charge SoC cutoff**: if SoC rises above `opcom_charge_target_soc`,
  slot 1 is wiped. Same composed trigger as discharge.
- **Toggle off**: disabling Auto Discharge or Auto Charge immediately wipes
  the corresponding slot 1 (`opcom_wipe_{discharge,charge}_slot1`).
- **Brand gate**: all writes require `input_select.opcom_inverter_type == "Solis"`.
  On `None` or `Deye`, the optimizer still runs (prices + queue computed), but
  no Modbus writes are issued.
- **Entity-presence gate**: writes also require every composed slot-1 entity
  to resolve to a known HA state. Protects against typos in the device prefix.
- **Notifications**: safety cutoff notifications respect `opcom_notifications`
  toggle.

### Chart Visualization

The OPCOM Electricity Prices chart shows:

- **Blue area**: today's 96 price intervals (stepline, ends at midnight)
- **Orange area**: tomorrow's 96 price intervals
- **Red "Now" marker**: current time vertical line
- **Green fill (light)**: future discharge slots
- **Green fill (dark)**: past/completed discharge slots
- **Purple fill (light)**: future charge slots
- **Purple fill (dark)**: past/completed charge slots

As time passes, slots transition from light (future) to dark (completed),
providing a visual history of what was executed.

### Energy Tracking

Power sensors use the Solis grid net power (W):
- Negative = exporting to grid -> `opcom_grid_export_power` (positive W)
- Positive = importing from grid -> `opcom_grid_import_power` (positive W)

Riemann sum integration converts W to kWh over time. Daily utility meters
reset at midnight. Revenue and cost use today's average OPCOM price as
an approximation.

### Configuration Persistence

All input helpers have no `initial:` value, so HA preserves the last set
value across restarts. The first time you deploy, set all values manually
in the Helpers UI or via the Configuration dashboard card.

## Files

### Package Files (`/config/packages/opcom/`)

| File | Purpose |
|------|---------|
| `opcom_raw.yaml` | Fetches OPCOM RSS prices via curl + sed. Recorder exclude for large-attribute sensors (`opcom_raw_data`, `opcom_prices`, `opcom_schedule`). Smart-poll: pauses once tomorrow is latched; resumes at next midnight rotation. |
| `opcom_prices.yaml` | Today/tomorrow price latching. Derived sensors: current price (MWh/kWh), average, min, max, tomorrow min/max, tomorrow available. Updates every 15 min via time_pattern trigger. |
| `opcom_battery_config.yaml` | All configurable input helpers: battery capacity (5-2000 Ah), min SoC (= stop + planning floor), max discharge current, min discharge price (box mode), charge target SoC, max charge current, max charge price (box mode), recalc interval, fetch interval, auto discharge toggle, auto charge toggle, notifications toggle, cycle start time, telemetry opt-out, inverter type + device selectors. All persist across restarts (no `initial:` except telemetry). |
| `opcom_inverter_entities.yaml` | **Entity registry.** ~14 template sensors (`sensor.opcom_entity_*`) that resolve each inverter-sourced entity id for the currently selected brand+device. Single source of truth for brand/device-specific naming. Edit ONLY this file when adding a new brand or correcting Deye naming. All other files read from it. |
| `opcom_battery_schedule.yaml` | Shell commands (write input + run optimizer), schedule sensor, is-discharging/is-charging template sensors (composed from `input_select.opcom_inverter_device`), apply-discharge/apply-charge scripts (slot 1 only, skip-if-unchanged, active-window preservation), wipe-{discharge,charge}-slot1 scripts, recalculate script, dynamic recalculation automation (time_pattern /5), disable-on-toggle-off automations (wipe slot 1), safety SoC cutoff automations (template-triggered, composed sensor id), update cut-off SoC on min-SoC-change automation. |
| `opcom_battery_tracking.yaml` | Grid export/import power template sensors (W, composed from `{dev}_grid_power_net`), Riemann sum integration sensors (kWh), daily utility meters (export/import, reset at midnight), revenue/cost/profit template sensors (lei). |
| `opcom_debug.yaml` | Install id, public geo, slot summary sensors (composed), command_line fetch sensor, telemetry POST (anonymous), logbook include list, dashboard support sensors. |

### Python Scripts (`/config/packages/opcom/scripts/`)

| File | Purpose |
|------|---------|
| `opcom_battery_calc.py` | Main optimizer. Accepts combined input JSON with both charge and discharge params. Builds rolling price window across today+tomorrow (includes current interval). Discharge: picks most expensive intervals above min price. Charge: picks cheapest intervals below max price. Groups consecutive intervals into windows (no cap). Outputs JSON with `discharge` and `charge` sub-objects: `periods` is the full ordered queue, plus `slots_needed` (theoretical), `slots_scheduled` (actual), revenue/cost, intervals used. Uses live battery voltage for energy calculations (kWh = Ah * V / 1000). |
| `opcom_write_input.py` | Writes the input JSON file with all parameters from HA entity states. Bridges HA -> Python. Accepts both HA boolean states (`on`/`off`) and standard (`true`/`false`). Passes discharge params (auto, min SoC, max current, min price, is-discharging), charge params (auto, target SoC, max current, max price, is-charging), and common params (prices, dates, SoC, voltage, cycle time, current time). |

### Dashboard Cards (paste into Lovelace)

| File | Card | Description |
|------|------|-------------|
| `opcom_dashboard.yaml` | OPCOM Electricity Prices | Price chart (today blue, tomorrow orange) with discharge (green) and charge (purple) period overlays. Past slots shown in darker shade. Current price in lei/kWh in header with today/tomorrow min/max and expected revenue. Full-width layout with card-mod. |
| `opcom_battery_dashboard.yaml` (Card 1) | OPCOM Battery Schedule | Schedule status with battery info, cycle time, last calculation timestamp. Discharge section (green): per-period details + total showing "X kWh of Y" (scheduled vs needed) with time estimate in hours. Charge section (purple): same format with cost. Sections hidden when respective toggle is off. Controls: auto discharge, auto charge, notifications, recalculate button. Status: discharging/charging now, energy exported/imported today, cost today, profit today. Uses `<hr>` separators and `<b><font color>` for consistent rendering. |
| `opcom_battery_dashboard.yaml` (Card 2) | OPCOM Battery Configuration | All settings organized in sections: Inverter (type + device), Battery (capacity), Discharge (min SoC, max current, min price), Charge (target SoC, max current, max price), Common (cycle start time, recalc interval, fetch interval). |
| `opcom_monthly_dashboard.yaml` | OPCOM Monthly Review | 31-day bar chart using HA long-term statistics. Green bars (positive) = daily discharge revenue. Purple bars (negative) = daily charge cost. Blue line = daily net profit. Header shows today's revenue, cost, and profit. |

## Sensors Reference

### Price Sensors

| Sensor | Unit | Description |
|--------|------|-------------|
| `sensor.opcom_raw_data` | date | Feed date, 96 prices in attributes |
| `sensor.opcom_prices` | timestamp | Today/tomorrow prices + dates in attributes |
| `sensor.opcom_current_price` | lei/MWh | Current 15-min interval price, `state_class: measurement` |
| `sensor.opcom_current_price_kwh` | lei/kWh | Same converted (MWh / 1000), `state_class: measurement` |
| `sensor.opcom_today_average` | lei/MWh | Today's average of 96 prices |
| `sensor.opcom_today_min` | lei/MWh | Today's minimum |
| `sensor.opcom_today_max` | lei/MWh | Today's maximum |
| `sensor.opcom_tomorrow_min` | lei/MWh | Tomorrow's minimum (when available) |
| `sensor.opcom_tomorrow_max` | lei/MWh | Tomorrow's maximum (when available) |
| `sensor.opcom_tomorrow_available` | bool | Whether tomorrow's prices exist |

### Schedule Sensors

| Sensor | Description |
|--------|-------------|
| `sensor.opcom_schedule` | Combined schedule: `discharge` and `charge` sub-objects in attributes. `periods` is the full ordered queue. Read from `/config/www/opcom/opcom_battery_schedule.json`. |
| `sensor.opcom_is_discharging` | `on` if the inverter's slot-1 discharge switch is `on` AND clock is inside start-end window. All three entity ids composed from `input_select.opcom_inverter_device`. Falls back to `off` if inverter is not Solis or any composed entity is unavailable. |
| `sensor.opcom_is_charging` | Same composition for charge slot 1. |

### Energy Tracking Sensors

| Sensor | Unit | Description |
|--------|------|-------------|
| `sensor.opcom_grid_export_power` | W | Real-time export power (0 when importing). Source: `grid_power_net` when negative. |
| `sensor.opcom_grid_import_power` | W | Real-time import power (0 when exporting). Source: `grid_power_net` when positive. |
| `sensor.opcom_grid_export_energy` | kWh | Cumulative energy exported (Riemann sum integration) |
| `sensor.opcom_grid_import_energy` | kWh | Cumulative energy imported (Riemann sum integration) |
| `sensor.opcom_battery_export_today` | kWh | Daily export total (utility meter, resets midnight) |
| `sensor.opcom_battery_import_today` | kWh | Daily import total (utility meter, resets midnight) |
| `sensor.opcom_battery_revenue_today` | lei | Daily discharge revenue estimate ((export kWh * avg price + extra taxes) * (1 + TVA)) |
| `sensor.opcom_battery_cost_today` | lei | Daily charge cost estimate ((import kWh * avg price + extra taxes) * (1 + TVA)) |
| `sensor.opcom_battery_profit_today` | lei | Daily net profit (revenue - cost) |

### Configurable Helpers

User-facing (exposed on dashboard):

| Helper | Type | Description |
|--------|------|-------------|
| `input_select.opcom_inverter_type` | dropdown | Brand selection: `None` / `Solis` / `Deye`. Drives the device scan and gates all writes. |
| `input_select.opcom_inverter_device` | dropdown | Device prefix (auto-populated by `automation.opcom_scan_inverter_devices` based on brand). Example: `solis_s6_eh3p_master`, `solis_s6_eh3p_slave`. |
| `input_number.opcom_battery_capacity_ah` | slider (5-2000) | Battery capacity in Ah |
| `input_number.opcom_battery_min_soc` | slider (5-80) | Min SoC % -- stop discharge at this level AND discharge planning floor (don't plan discharge below this). |
| `input_number.opcom_battery_max_discharge_a` | slider (1-500) | Max discharge current (A) |
| `input_number.opcom_min_price_threshold` | box (0-5000) | Min price to discharge (lei/MWh) |
| `input_number.opcom_charge_target_soc` | slider (10-100) | Charge target SoC % |
| `input_number.opcom_max_charge_current_a` | slider (1-500) | Max charge current (A) |
| `input_number.opcom_max_charge_price` | box (0-5000) | Max price to charge (lei/MWh) |
| `input_number.opcom_recalc_interval_min` | slider (5-120) | Recalculation interval (minutes). Default 30. |
| `input_number.opcom_fetch_interval_min` | slider (5-120) | OPCOM feed poll interval (minutes). Smart-poll: pauses once tomorrow is latched. |
| `input_boolean.opcom_auto_discharge` | toggle | Enable automatic discharge scheduling |
| `input_boolean.opcom_auto_charge` | toggle | Enable automatic charge scheduling |
| `input_boolean.opcom_notifications` | toggle | Enable HA persistent notifications |
| `input_datetime.opcom_cycle_start_time` | time | Cycle start time (default 14:00) |

Internal (not meant for manual toggling):

| Helper | Type | Description |
|--------|------|-------------|
| `input_boolean.opcom_discharge_apply_wrote` | toggle | Set by `script.opcom_apply_discharge` whenever it writes to a register this cycle. Read by `opcom_recalculate` to decide whether to run post-write verification. |
| `input_boolean.opcom_charge_apply_wrote` | toggle | Mirror for the charge path. |
| `input_boolean.opcom_telemetry_enabled` | toggle | Anonymous usage telemetry opt-out. **Forced `initial: on` on every restart** (intentional). To disable permanently, edit `opcom_battery_config.yaml` and change the line to `initial: off`. |

All user-facing helpers persist across HA restarts (no `initial:` values).
Removed in the 2026-11 refactor: `opcom_battery_start_soc`,
`opcom_max_discharge_periods`, `opcom_max_charge_periods`,
`opcom_discharge_switch_entity`, `opcom_charge_switch_entity` (and 8 related
`*_entity` helpers).

## Inverter Entities (resolved via registry)

The system reads and writes inverter entities whose ids are **resolved by the
entity registry** (`opcom_inverter_entities.yaml`). Each `sensor.opcom_entity_*`
template sensor contains an if/else per brand (today: Solis + Deye-as-Solis-clone)
and returns the correct entity_id string for the current selection.

**One file, one brand switch, zero per-call-site composition.**

### Slot 1 write registers (per the single-slot queue model)

Shown for `brand=Solis, device=solis_s6_eh3p_master`. Change the brand/device
pickers and the registry retargets automatically.

**Discharge:**

| Registry sensor | Resolves to (Solis example) | Type | Usage |
|---|---|---|---|
| `sensor.opcom_entity_discharge_switch` | `switch.solis_s6_eh3p_master_grid_time_of_use_discharge_period_1` | switch | Enable/disable slot 1 |
| `sensor.opcom_entity_discharge_start` | `time.solis_s6_eh3p_master_grid_time_of_use_discharge_start_slot_1` | time | Period start |
| `sensor.opcom_entity_discharge_end` | `time.solis_s6_eh3p_master_grid_time_of_use_discharge_end_slot_1` | time | Period end |
| `sensor.opcom_entity_discharge_current` | `number.solis_s6_eh3p_master_grid_time_of_use_discharge_battery_current_slot_1` | number | Discharge current (A) |
| `sensor.opcom_entity_discharge_cutoff` | `number.solis_s6_eh3p_master_grid_time_of_use_discharge_cut_off_soc_slot_1` | number | Stop discharge SoC (%) |

**Charge:**

| Registry sensor | Resolves to (Solis example) | Type | Usage |
|---|---|---|---|
| `sensor.opcom_entity_charge_switch` | `switch.solis_s6_eh3p_master_grid_time_of_use_charging_period_1` | switch | Enable/disable slot 1 |
| `sensor.opcom_entity_charge_start` | `time.solis_s6_eh3p_master_grid_time_of_use_charge_start_slot_1` | time | Period start |
| `sensor.opcom_entity_charge_end` | `time.solis_s6_eh3p_master_grid_time_of_use_charge_end_slot_1` | time | Period end |
| `sensor.opcom_entity_charge_current` | `number.solis_s6_eh3p_master_grid_time_of_use_charge_battery_current_slot_1` | number | Charge current (A) |
| `sensor.opcom_entity_charge_cutoff` | `number.solis_s6_eh3p_master_grid_time_of_use_charge_cut_off_soc_slot_1` | number | Stop charge SoC (%) |

Slots 2-6 are **not touched** by OPCOM (not read, not written). They are
expected to stay empty from factory. The slot-2-to-6 "ensure empty" scripts
were removed in the 2026-11 refactor.

### Read-only sensors (also via registry)

| Registry sensor | Resolves to (Solis example) | Usage |
|---|---|---|
| `sensor.opcom_entity_battery_soc` | `sensor.solis_s6_eh3p_master_battery_soc` | Current battery SoC (%). Fed to optimizer `--soc` arg + safety cutoff triggers. |
| `sensor.opcom_entity_battery_voltage` | `sensor.solis_s6_eh3p_master_battery_voltage` | Current battery voltage (V). Used for live-voltage energy calcs. |
| `sensor.opcom_entity_grid_power_net` | `sensor.solis_s6_eh3p_master_grid_power_net` | Grid power (W). Negative = exporting, positive = importing. Feeds `opcom_grid_export_power` / `opcom_grid_import_power`. |
| `sensor.opcom_entity_serial_number` | `sensor.solis_s6_eh3p_master_serial_number` | Device serial number. Included in telemetry payload. |

### Adding a new brand or fixing Deye naming

1. Open `opcom_inverter_entities.yaml`
2. Find the brand's `elif brand == 'Deye'` block in each sensor (or add a new
   `elif brand == 'NewBrand'` block)
3. Replace the Solis-clone suffixes with the real naming (remove the `TODO`
   comment)
4. Reload HA config

Every consumer (scripts, template sensors, dashboards) picks up the new
naming automatically. Zero other file edits.

### Separate subsystem: `opcom_gross_money_*`

The historical net-money calculator (`scripts/opcom_gross_money_calc.py`)
tracks **both** master and slave power sensors explicitly via its own
`master_power_entity` / `slave_power_entity` keys in
`scripts/opcom_gross_money_input.json`. It is independent of the
`input_select.opcom_inverter_device` picker and sums the two power streams for
historical SQLite queries. See `README_NetMoney.md`.

## Prerequisites

- **Home Assistant** with packages support (`!include_dir_merge_named packages/opcom`)
- **Solis inverter** with Modbus integration (S6 EH3P or similar), exposing the
  `grid_time_of_use_*` entities per slot 1 (`switch`, `time.*_start_slot_1`,
  `time.*_end_slot_1`, `number.*_battery_current_slot_1`,
  `number.*_cut_off_soc_slot_1`) and `sensor.*_battery_soc` + `*_battery_voltage`
  + `*_grid_power_net` + `*_serial_number`. Both master and slave devices are
  supported — pick the active one from the Inverter Device dropdown.
- **HACS** with the following frontend cards:
  - `apexcharts-card` (for all charts)
  - `card-mod` (for card styling and layout)
  - `config-template-card` (for the Slots card inline composition)
  - `multiple-entity-row` (for the slot 1 inline time/number display)
- **Internet access** from HA to `https://www.opcom.ro`
- **Python 3** available in the HA container (standard in all HA installations)
- **SSH/Terminal add-on** for initial setup and testing

---

## Step-by-Step Integration Manual

### Phase 1: OPCOM Price Fetching

#### Step 1.1: Prepare HA

Enable packages in `configuration.yaml`:

```yaml
homeassistant:
  packages: !include_dir_merge_named packages/opcom
```

Create the folders on HA (via SSH/Terminal add-on):

```bash
mkdir -p /config/packages/opcom
mkdir -p /config/packages/opcom/scripts
mkdir -p /config/www/opcom
```

#### Step 1.2: Deploy price fetching

Copy to `/config/packages/opcom/`:
- `opcom_raw.yaml`

Restart HA.

**Test:** Settings -> Entities -> search `opcom_raw_data`
- State = date like `2026-09-02`
- Attributes -> `prices` = list of 96 numbers

**Manual test** (SSH):
```bash
DATA=$(curl -s -H "User-Agent: HomeAssistant-OPCOM/1.0" \
  "https://www.opcom.ro/PricePT15M" | sed 's/<br>/\n/g'); \
DATE=$(echo "$DATA" | sed -n 's/.*Data:[[:space:]]*\([0-9-]*\).*/\1/p' | head -1); \
PRICES=$(echo "$DATA" | sed -n 's/.*lei\/MWh\]:[[:space:]]*\([0-9.]*\).*/\1/p' \
  | tr '\n' ',' | sed 's/,$//'); \
echo "{\"date\":\"$DATE\",\"prices\":[$PRICES]}"
```

Expected: JSON with date and 96 comma-separated prices.

#### Step 1.3: Deploy price sensors

Copy to `/config/packages/opcom/`:
- `opcom_prices.yaml`

Restart HA.

**Test:** Settings -> Entities -> search `opcom`
- `sensor.opcom_prices` -> attributes: `today_prices` with 96 numbers
- `sensor.opcom_current_price` -> a number like `1153.05`
- `sensor.opcom_today_average` / `min` / `max` -> valid numbers

#### Step 1.4: Install HACS cards

1. Install HACS if not present: https://hacs.xyz
2. HACS -> Frontend -> search `apexcharts-card` -> Download
3. HACS -> Frontend -> search `card-mod` -> Download
4. Restart HA
5. Hard-refresh browser: Ctrl+Shift+R

#### Step 1.5: Add price chart

Dashboard -> Edit -> + Add Card -> pick any card -> Show code editor.
Paste the YAML from `opcom_dashboard.yaml`. Save.

**Test:**
- Blue stepline showing today's prices
- Red "Now" marker at current time
- Orange line when tomorrow data is available
- Current price in lei/kWh in header
- Today min/max in blue, tomorrow min/max in orange

---

### Phase 2: Battery Optimization

#### Step 2.1: Deploy Python scripts

Copy to `/config/packages/opcom/scripts/`:
- `opcom_battery_calc.py`
- `opcom_write_input.py`

**Test** (SSH):
```bash
python3 /config/packages/opcom/scripts/opcom_write_input.py --help
python3 /config/packages/opcom/scripts/opcom_battery_calc.py --help
```

Both should print usage info without errors.

#### Step 2.2: Deploy battery config

Copy to `/config/packages/opcom/`:
- `opcom_battery_config.yaml`

Restart HA.

**Test:** Settings -> Devices & Services -> Helpers -> search `opcom`

Set your values:

| Setting | Example |
|---------|---------|
| Inverter Type | `Solis` |
| Inverter Device | pick from auto-populated list (e.g. `solis_s6_eh3p_master`) |
| Battery Capacity | 1000 Ah |
| Min SoC | 20% |
| Max Discharge Current | 200 A |
| Min Price to Discharge | 0 lei/MWh |
| Charge Target SoC | 80% |
| Max Charge Current | 100 A |
| Max Price to Charge | 700 lei/MWh |
| Cycle Start Time | 14:00 |
| Recalc Interval | 30 min |
| Fetch Interval | 30 min |

**Important:** You MUST pick `Inverter Type = Solis` before any write to the
inverter will happen. The scan automation will then populate the Inverter
Device dropdown with every `sensor.solis_*_battery_soc` prefix it finds in
your HA. If you have both master and slave, both appear - pick the one you
want OPCOM to manage. On `None` or `Deye`, the optimizer still runs but no
Modbus writes are issued.

#### Step 2.3: Deploy battery schedule

Copy to `/config/packages/opcom/`:
- `opcom_battery_schedule.yaml`

Restart HA.

**Test:** Create a temporary automation:
- Name: `Test OPCOM Recalc`
- No trigger
- Action: Call service -> `script.opcom_recalculate`
- Save -> Run manually (three dots -> Run)

Check results:
```bash
cat /config/www/opcom/opcom_battery_schedule.json
```

Should show JSON with `discharge` and `charge` sub-objects containing
`periods` (the ordered queue), revenue, cost.

Check that Solis **slot 1** times/switch changed to match `periods[0]`. Slots
2-6 are never touched by OPCOM.

#### Step 2.4: Deploy energy tracking

Copy to `/config/packages/opcom/`:
- `opcom_battery_tracking.yaml`

Restart HA.

**Test:** Settings -> Entities -> search `opcom_grid_export_power`
- Should show a W value (0 if not currently exporting)
- `opcom_grid_import_power` should show W value (0 if not importing)

#### Step 2.5: Add dashboard cards

Add four cards (each as a separate card via Show code editor):

1. **Price chart** from `opcom_dashboard.yaml` (if not already added in Phase 1)
2. **Battery Schedule card** from `opcom_battery_dashboard.yaml` (Card 1, first YAML block)
3. **Battery Configuration card** from `opcom_battery_dashboard.yaml` (Card 2, uncomment the second YAML block and paste)
4. **Monthly Review card** from `opcom_monthly_dashboard.yaml`

#### Step 2.6: Activate

1. Turn on **Auto Discharge** in the Battery Schedule card
2. Turn on **Auto Charge** if desired
3. The system will recalculate every N minutes and update the inverter
4. Use the **Recalculate Now** button for immediate recalculation

---

### Phase 3: Verification

#### Daily checks (first week)

- Verify `sensor.opcom_current_price` updates every 15 minutes
- Verify `sensor.opcom_schedule` shows valid discharge/charge periods
- Check that Solis inverter time periods match the schedule
- Monitor battery SoC during discharge -- should stop at min threshold
- Monitor battery SoC during charge -- should stop at target SoC
- Check `sensor.opcom_battery_export_today` increases during discharge
- Check `sensor.opcom_battery_import_today` increases during charge
- Check `sensor.opcom_battery_profit_today` reflects net earnings

#### Weekly checks

- Review the Monthly Review chart for daily revenue/cost trends
- Adjust min discharge price and max charge price based on observed patterns
- Adjust min SoC if discharge triggers too early/late (same slider is the
  planning floor and the stop threshold)
- Adjust cycle start time if needed

#### Troubleshooting

| Problem | Check |
|---------|-------|
| No prices | SSH: run the curl command from Step 1.2 manually. Check HA logs: Settings -> System -> Logs -> search "opcom". |
| Schedule shows "disabled" | The `on/off` state might not be passed correctly. Check that `opcom_write_input.py` is the latest version accepting `on`/`off`. Toggle Auto Discharge/Charge off then on. |
| Schedule shows "skip: SoC below min threshold" | Battery SoC is below `opcom_battery_min_soc`. Wait for battery to charge or lower the Min SoC setting. |
| Nothing is written to the inverter | Check `input_select.opcom_inverter_type` is `Solis` AND `input_select.opcom_inverter_device` is set to a value that actually exists (e.g. `solis_s6_eh3p_master`). Writes are gated by both. |
| Slot 1 appears in HA but writes still fail | The apply script also requires every composed slot-1 entity to resolve to a known state. In HA Developer Tools -> States, verify that each of `switch.{dev}_grid_time_of_use_discharge_period_1`, `time.{dev}_..._slot_1`, `number.{dev}_..._slot_1` exists and is not `unavailable`. |
| Inverter Device dropdown is empty / only "none" | Scan automation hasn't run or found no sensors. Confirm your Solis integration exposes `sensor.<prefix>_battery_soc`. Trigger `automation.opcom_scan_inverter_devices` manually. |
| Solis periods not changing | Check Modbus connection. Try setting a time value manually via a test automation. Check HA logs for Modbus errors. |
| Flat line on price chart | Browser cache -- Ctrl+Shift+R. Check `sensor.opcom_prices` attributes have data. |
| Blue line extends into tomorrow area | Update `opcom_dashboard.yaml` to latest version (includes null terminator at midnight). |
| Discharge/charge not visible on chart | Check that Auto Discharge/Charge is on. Check `sensor.opcom_schedule` attributes. |
| Revenue/cost always 0 | Check `sensor.opcom_grid_export_power` shows W values (not kW). Ensure `opcom_battery_tracking.yaml` is the latest version. |
| Monthly chart empty | Data builds up over time. After a few days of operation, bars will appear. |
| Configuration resets after restart | Ensure no `initial:` values in `opcom_battery_config.yaml` (except `opcom_telemetry_enabled` which is intentional). |
| Logbook doesn't show raw inverter switch flips | Intentional. The logbook lists brand-agnostic OPCOM sensors (`sensor.opcom_{discharge,charge}_slots_summary`, `sensor.opcom_last_action`, `input_boolean.opcom_{discharge,charge}_apply_wrote`) instead of hardcoded Solis/Deye entity ids. These give full write-level visibility while staying generic across brands and master/slave devices. If you want raw entity visibility too, add the specific entity ids as extra literals to both logbook configs. |
| Total kWh/slots mismatch in schedule | `slots_needed` is theoretical (what battery needs), `slots_scheduled` is actual (what was found). If fewer cheap/expensive slots available than needed, scheduled < needed. The dashboard shows "X kWh of Y" to clarify. |
| Battery voltage affects calculations | Energy calculations use live voltage from inverter (e.g. 53.5V vs nominal 48V). This is intentional for accuracy. Voltage varies with SoC; the safety cutoffs handle actual stopping. |

---

## File Summary

```
/config/packages/opcom/
    opcom_raw.yaml                  # RSS fetch + smart-poll + recorder config
    opcom_prices.yaml               # Price latching + derived sensors
    opcom_battery_config.yaml       # All input helpers + inverter type/device
                                    # selectors + device scan automation
    opcom_inverter_entities.yaml    # Entity registry (~14 template sensors)
                                    # resolving inverter entity ids per brand
                                    # (Solis + Deye TODO). Single source of
                                    # truth for brand/device-specific naming.
    opcom_battery_schedule.yaml     # Shell commands, template sensors,
                                    # apply/wipe scripts (slot 1 only, read
                                    # entity ids from the registry), dynamic
                                    # recalc automation, safety cutoffs
                                    # (template-triggered)
    opcom_battery_tracking.yaml     # Energy tracking + daily meters + profit
                                    # (composed grid_power_net from {dev})
    opcom_debug.yaml                # Telemetry, slot summaries, logbook,
                                    # fetch health, install id, geo sensors
    opcom_gross_money.yaml          # Historical net-money calculator
                                    # (see README_NetMoney.md)
    scripts/
        opcom_battery_calc.py       # Optimizer algorithm (charge + discharge)
        opcom_write_input.py        # HA state -> JSON bridge
        opcom_gross_money_calc.py   # SQLite-backed historical calculator
        opcom_gross_money_input.json
        opcom_telemetry.py          # Anonymous usage reporter
        opcom_log.py                # Fetch activity logger

Dashboard files:
    Opcom_Generic_Dashboard.yaml    # Full generic dashboard (inverter setup,
                                    # slots card, prices, battery schedule,
                                    # debug status, logbook)
    opcom_dashboard.yaml            # Standalone price chart card
    opcom_battery_dashboard.yaml    # Battery schedule + configuration cards
    opcom_monthly_dashboard.yaml    # Monthly revenue/cost/profit review
    opcom_gross_money_dashboard.yaml # Net-money daily calculator card

www/
    opcom-entity-picker-row.js      # Generic branded entity picker custom row
                                    # (not currently used by any dashboard;
                                    # kept for future reuse)
```
