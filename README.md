# OPCOM Battery Optimizer for Home Assistant

*Copyright (c) 2026 Serghei Plamadeala. All rights reserved. Contact: +40 757 294 327*

## Telemetry (anonymous usage reporting)

This project sends an anonymous usage snapshot to the author's Google Sheet
on HA startup and once per day at 23:50. The goal is to understand how many
installations exist, what hardware they run on, and how much money the app
earns in production.

**What is collected** (full list in `scripts/opcom_telemetry.py` top comment):

- Identity: HA instance_id (UUID), public IP, hostname, country, city
- Home Assistant: version, supervisor version, install type (OS/Core/Container)
- Hardware: Solis inverter model, firmware, serial (where available)
- Earnings: current month (YYYY-MM) + net lei revenue + export kWh + import kWh
- Report timestamp + timezone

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

1. **Fetches** OPCOM PZU prices every 30 minutes (96 intervals per day, 15-min each)
2. **Stores** today's and tomorrow's prices with automatic day rotation at midnight
3. **Optimizes** battery discharge (sell at highest prices) and charge (buy at lowest prices)
4. **Controls** the Solis inverter time-of-use periods via Modbus entities (up to 6 per mode)
5. **Verifies** inverter settings after each write and retries on failure
6. **Tracks** energy exported/imported and calculates daily revenue, cost, and profit
7. **Visualizes** prices, scheduled periods (past and future), and monthly financial review

## Architecture

```
OPCOM RSS Feed (https://www.opcom.ro/PricePT15M)
       |
       |  curl + sed (every 30 minutes)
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
       |  Python optimizer (every N minutes, configurable)
       v
opcom_write_input.py  -->  opcom_battery_input.json
opcom_battery_calc.py -->  opcom_battery_schedule.json
       |
       v
sensor.opcom_schedule
  attr:  discharge: { status, periods, revenue, ... }
  attr:  charge: { status, periods, cost, ... }
       |
       v
Apply to Solis Inverter (via Modbus entities)
  - Up to 6 discharge periods: start, end, current, cut-off SoC, enable
  - Up to 6 charge periods: start, end, current, cut-off SoC, enable
       |
       v
Verify Settings (3-second readback)
  - Compare expected vs actual for each slot
  - Notify + retry on mismatch
       |
       v
Energy Tracking
  sensor.opcom_grid_export_power / import_power  (W)
  sensor.opcom_grid_export_energy / import_energy (kWh, Riemann sum)
  sensor.opcom_battery_export_today / import_today (daily utility meters)
  sensor.opcom_battery_revenue_today / cost_today / profit_today
       |
       v
Dashboard Cards
  - OPCOM Electricity Prices (chart with past/future discharge/charge overlays)
  - OPCOM Battery Schedule (periods, controls, status, recalculate button)
  - OPCOM Battery Configuration (all settings)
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

### Dynamic Recalculation

The schedule is recalculated every N minutes (configurable, default 30 min):

1. Check if currently inside an active discharge or charge slot -> skip if yes
2. Read current battery SoC and voltage from inverter
3. Check start SoC threshold (battery must be above this to plan discharge)
4. Build the price window from now to cycle end (may span two days)
5. **Discharge**: pick the N most expensive intervals above min price, group into max M periods
6. **Charge**: pick the N cheapest intervals below max price, group into max M periods
7. Write start/end times, current, and cut-off SoC to Solis inverter via Modbus
8. Verify settings after 3 seconds, retry + notify on mismatch
9. If discharge or charge is skipped/stopped/disabled, disable all corresponding inverter periods

Charge and discharge are calculated **independently** -- they don't conflict because
expensive and cheap slots are naturally far apart.

### Period Grouping

The optimizer picks individual 15-min intervals, then groups consecutive ones into
Solis time periods (configurable max 1-6 per mode). If there are more groups than
available periods, adjacent groups with the smallest gap are merged (accepting the
gap intervals as suboptimal usage).

### Discharge Start SoC Threshold

A separate `Start SoC` parameter (distinct from `Min SoC`) gates when discharge
planning begins. If the battery is below the start threshold (e.g. 50%), the
optimizer skips discharge entirely. This prevents unnecessary cycling when the
battery is only partially charged.

- **Start SoC** (e.g. 50%): don't plan discharge unless battery is above this
- **Min SoC** (e.g. 20%): stop discharging when battery reaches this level
- Usable energy = `current_soc - min_soc`

### Verification

After applying settings to the inverter, the system waits 3 seconds and reads
back all register values. If any value doesn't match (start time, end time,
current, cut-off SoC, or switch state), it:

1. Sends a persistent notification (respects the notifications toggle)
2. Retries writing all values for that slot

### Active Period Protection

A critical fix prevents recalculation from modifying periods while they are
active. The `is_discharging` and `is_charging` sensors check **both**:

- The Solis inverter entities (switch state + current time within start/end)
- The computed schedule (`sensor.opcom_schedule` attributes)

This dual check uses Jinja2 `namespace` pattern to propagate loop variables
correctly, and includes guards to skip invalid time ranges (e.g. `00:00-00:00`
on disabled slots).

Without this protection, a recalculation at the start of a charge period
(e.g. 11:00) would move the start time to 11:15, preventing the inverter
from ever starting the charge.

The price window in the optimizer also includes the current interval
(`now_interval` instead of `now_interval + 1`) so that active slots
remain in the selection even at their start time.

### Residual Energy Rescheduling

If a discharge/charge period ends but the battery still has usable energy
(e.g. the inverter didn't actually discharge due to a Modbus issue), the
system automatically reschedules on the next recalculation cycle:

1. Period ends -> `is_discharging`/`is_charging` goes `off`
2. Next recalc runs (within 15 min)
3. Reads current SoC -> still has energy available
4. Picks the best remaining intervals in the cycle window
5. Sets new periods on the inverter

The only "loss" is that the missed peak slots are gone and can't be recovered.

### Safety Features

- **Discharge SoC cutoff**: if SoC drops to min threshold, all discharge periods disabled
- **Charge SoC cutoff**: if SoC reaches target, all charge periods disabled
- **Toggle off**: disabling Auto Discharge or Auto Charge immediately disables
  all corresponding inverter periods (all 6 slots)
- **Recalc safety**: if a recalculation results in skip/error/disabled, all
  inverter periods for that mode are disabled
- **Verification**: post-write readback ensures inverter accepted the settings
- **Active period protection**: recalculation blocked while inside a scheduled period
- **Notifications**: safety notifications respect the notifications toggle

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
| `opcom_raw.yaml` | Fetches OPCOM RSS prices via curl + sed every 30 min. Recorder exclude for large-attribute sensors (`opcom_raw_data`, `opcom_prices`, `opcom_schedule`). |
| `opcom_prices.yaml` | Today/tomorrow price latching. Derived sensors: current price (MWh/kWh), average, min, max, tomorrow min/max, tomorrow available. Updates every 15 min via time_pattern trigger. |
| `opcom_battery_config.yaml` | All configurable input helpers: battery capacity (5-2000 Ah), start SoC, min SoC, max discharge current, min discharge price (box mode), max discharge periods, charge target SoC, max charge current, max charge price (box mode), max charge periods, recalc interval, auto discharge toggle, auto charge toggle, notifications toggle, cycle start time. All persist across restarts. |
| `opcom_battery_schedule.yaml` | Shell commands (write input + run optimizer), schedule sensor, is-discharging/is-charging template sensors (dual-check: inverter + schedule, namespace pattern, 00:00 guard), apply-discharge/apply-charge scripts (dynamic repeat loop for 1-6 periods, sets start, end, current, cut-off SoC, enable), verify-discharge/verify-charge scripts (3s readback + retry), recalculate script (with disable-on-skip safety), dynamic recalculation automation (time_pattern /15 + manual trigger, blocked during active periods), disable-on-toggle-off automations, safety SoC cutoff automations (respect notifications toggle), update cut-off SoC on min-SoC-change automation. |
| `opcom_battery_tracking.yaml` | Grid export/import power template sensors (W, from `grid_power_net`), Riemann sum integration sensors (kWh), daily utility meters (export/import, reset at midnight), revenue/cost/profit template sensors (lei). |

### Python Scripts (`/config/packages/opcom/scripts/`)

| File | Purpose |
|------|---------|
| `opcom_battery_calc.py` | Main optimizer. Accepts combined input JSON with both charge and discharge params. Builds rolling price window across today+tomorrow (includes current interval). Discharge: picks most expensive intervals above min price, checks start SoC threshold. Charge: picks cheapest intervals below max price. Groups intervals into configurable max periods. Outputs JSON with `discharge` and `charge` sub-objects including periods, `slots_needed` (theoretical), `slots_scheduled` (actual), revenue/cost, intervals used. Uses live battery voltage for energy calculations (kWh = Ah * V / 1000). |
| `opcom_write_input.py` | Writes the input JSON file with all parameters from HA entity states. Bridges HA -> Python. Accepts both HA boolean states (`on`/`off`) and standard (`true`/`false`). Passes all discharge params (auto, start SoC, min SoC, max current, max periods, min price, is-discharging), all charge params (auto, target SoC, max current, max price, max periods, is-charging), and common params (prices, dates, SoC, voltage, cycle time, current time). |

### Dashboard Cards (paste into Lovelace)

| File | Card | Description |
|------|------|-------------|
| `opcom_dashboard.yaml` | OPCOM Electricity Prices | Price chart (today blue, tomorrow orange) with discharge (green) and charge (purple) period overlays. Past slots shown in darker shade. Current price in lei/kWh in header with today/tomorrow min/max and expected revenue. Full-width layout with card-mod. |
| `opcom_battery_dashboard.yaml` (Card 1) | OPCOM Battery Schedule | Schedule status with battery info, cycle time, last calculation timestamp. Discharge section (green): per-period details + total showing "X kWh of Y" (scheduled vs needed) with time estimate in hours. Charge section (purple): same format with cost. Sections hidden when respective toggle is off. Controls: auto discharge, auto charge, notifications, recalculate button. Status: discharging/charging now, energy exported/imported today, cost today, profit today. Uses `<hr>` separators and `<b><font color>` for consistent rendering. |
| `opcom_battery_dashboard.yaml` (Card 2) | OPCOM Battery Configuration | All settings organized in sections: Battery (capacity), Discharge (start SoC, min SoC, max current, max periods, min price), Charge (target SoC, max current, max price, max periods), Common (cycle start time, recalc interval). Commented out by default -- uncomment and paste as separate card. |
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
| `sensor.opcom_schedule` | Combined schedule: `discharge` and `charge` sub-objects in attributes. Read from `/config/www/opcom/opcom_battery_schedule.json`. |
| `sensor.opcom_is_discharging` | `on` if current time is inside a discharge period (checks both Solis entities and computed schedule, uses Jinja2 namespace for loop propagation, guards against 00:00-00:00 ranges) |
| `sensor.opcom_is_charging` | `on` if current time is inside a charge period (same dual-check logic as discharging) |

### Energy Tracking Sensors

| Sensor | Unit | Description |
|--------|------|-------------|
| `sensor.opcom_grid_export_power` | W | Real-time export power (0 when importing). Source: `grid_power_net` when negative. |
| `sensor.opcom_grid_import_power` | W | Real-time import power (0 when exporting). Source: `grid_power_net` when positive. |
| `sensor.opcom_grid_export_energy` | kWh | Cumulative energy exported (Riemann sum integration) |
| `sensor.opcom_grid_import_energy` | kWh | Cumulative energy imported (Riemann sum integration) |
| `sensor.opcom_battery_export_today` | kWh | Daily export total (utility meter, resets midnight) |
| `sensor.opcom_battery_import_today` | kWh | Daily import total (utility meter, resets midnight) |
| `sensor.opcom_battery_revenue_today` | lei | Daily discharge revenue estimate (export kWh * avg price) |
| `sensor.opcom_battery_cost_today` | lei | Daily charge cost estimate (import kWh * avg price) |
| `sensor.opcom_battery_profit_today` | lei | Daily net profit (revenue - cost) |

### Configurable Helpers

| Helper | Type | Description |
|--------|------|-------------|
| `input_number.opcom_battery_capacity_ah` | slider (5-2000) | Battery capacity in Ah |
| `input_number.opcom_battery_start_soc` | slider (10-100) | Start SoC % -- don't plan discharge below this |
| `input_number.opcom_battery_min_soc` | slider (5-80) | Min SoC % -- stop discharge at this level |
| `input_number.opcom_battery_max_discharge_a` | slider (1-500) | Max discharge current (A) |
| `input_number.opcom_min_price_threshold` | box (0-5000) | Min price to discharge (lei/MWh) |
| `input_number.opcom_max_discharge_periods` | slider (1-6) | Max Solis discharge periods |
| `input_number.opcom_charge_target_soc` | slider (10-100) | Charge target SoC % |
| `input_number.opcom_max_charge_current_a` | slider (1-500) | Max charge current (A) |
| `input_number.opcom_max_charge_price` | box (0-5000) | Max price to charge (lei/MWh) |
| `input_number.opcom_max_charge_periods` | slider (1-6) | Max Solis charge periods |
| `input_number.opcom_recalc_interval_min` | slider (5-120) | Recalculation interval (minutes) |
| `input_boolean.opcom_auto_discharge` | toggle | Enable automatic discharge scheduling |
| `input_boolean.opcom_auto_charge` | toggle | Enable automatic charge scheduling |
| `input_boolean.opcom_notifications` | toggle | Enable HA persistent notifications |
| `input_datetime.opcom_cycle_start_time` | time | Cycle start time (default 14:00) |

All helpers persist across HA restarts (no `initial:` values).

## Solis Inverter Entities

The system controls these Solis Modbus entities (for slots 1-6, shown for slot N):

### Discharge

| Entity | Type | Usage |
|--------|------|-------|
| `time.solis_s6_eh3p_master_grid_time_of_use_discharge_start_slot_N` | time | Period start time |
| `time.solis_s6_eh3p_master_grid_time_of_use_discharge_end_slot_N` | time | Period end time |
| `number.solis_s6_eh3p_master_grid_time_of_use_discharge_battery_current_slot_N` | number | Discharge current (A) |
| `number.solis_s6_eh3p_master_grid_time_of_use_discharge_cut_off_soc_slot_N` | number | Stop discharge SoC (%) |
| `switch.grid_time_of_use_discharge_period_N_2` | switch | Enable/disable period |

### Charge

| Entity | Type | Usage |
|--------|------|-------|
| `time.solis_s6_eh3p_master_grid_time_of_use_charge_start_slot_N` | time | Period start time |
| `time.solis_s6_eh3p_master_grid_time_of_use_charge_end_slot_N` | time | Period end time |
| `number.solis_s6_eh3p_master_grid_time_of_use_charge_battery_current_slot_N` | number | Charge current (A) |
| `number.solis_s6_eh3p_master_grid_time_of_use_charge_cut_off_soc_slot_N` | number | Stop charge SoC (%) |
| `switch.grid_time_of_use_charging_period_N_2` | switch | Enable/disable period |

### Battery & Grid

| Entity | Type | Usage |
|--------|------|-------|
| `sensor.solis_s6_eh3p_master_battery_soc` | sensor | Current battery SoC (%) |
| `sensor.solis_s6_eh3p_master_battery_voltage` | sensor | Current battery voltage (V) -- used for energy calculations |
| `sensor.solis_s6_eh3p_master_grid_power_net` | sensor | Grid power (W). Negative = exporting to grid, positive = importing from grid. |

## Prerequisites

- **Home Assistant** with packages support
- **Solis inverter** with Modbus integration (S6 EH3P or similar)
- **HACS** with the following frontend cards:
  - `apexcharts-card` (for all charts)
  - `card-mod` (for card styling and layout)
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
| Battery Capacity | 1000 Ah |
| Start SoC | 50% |
| Min SoC | 20% |
| Max Discharge Current | 200 A |
| Min Price to Discharge | 0 lei/MWh |
| Max Discharge Periods | 2 |
| Charge Target SoC | 80% |
| Max Charge Current | 100 A |
| Max Price to Charge | 700 lei/MWh |
| Max Charge Periods | 2 |
| Cycle Start Time | 14:00 |
| Recalc Interval | 30 min |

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

Should show JSON with `discharge` and `charge` sub-objects containing periods, revenue, cost.

Check that Solis discharge slot 1 times changed to match the schedule.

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
- Adjust start SoC threshold if discharge triggers too early/late
- Adjust cycle start time if needed

#### Troubleshooting

| Problem | Check |
|---------|-------|
| No prices | SSH: run the curl command from Step 1.2 manually. Check HA logs: Settings -> System -> Logs -> search "opcom". |
| Schedule shows "disabled" | The `on/off` state might not be passed correctly. Check that `opcom_write_input.py` is the latest version accepting `on`/`off`. Toggle Auto Discharge/Charge off then on. |
| Schedule shows "skip: SoC below start threshold" | Battery SoC is below the Start SoC parameter. Wait for battery to charge or lower the Start SoC setting. |
| Solis periods not changing | Check Modbus connection. Try setting a time value manually via a test automation. Check HA logs for Modbus errors. |
| Verify notification appears | Inverter didn't accept the settings. Check Modbus connection stability. The system automatically retries. |
| Flat line on price chart | Browser cache -- Ctrl+Shift+R. Check `sensor.opcom_prices` attributes have data. |
| Blue line extends into tomorrow area | Update `opcom_dashboard.yaml` to latest version (includes null terminator at midnight). |
| Discharge/charge not visible on chart | Check that Auto Discharge/Charge is on. Check `sensor.opcom_schedule` attributes. |
| Revenue/cost always 0 | Check `sensor.opcom_grid_export_power` shows W values (not kW). Ensure `opcom_battery_tracking.yaml` is the latest version with W-based power sensors. |
| Monthly chart empty | Data builds up over time. After a few days of operation, bars will appear. |
| Configuration resets after restart | Ensure no `initial:` values in `opcom_battery_config.yaml`. |
| Charge period keeps shifting forward | Update `opcom_battery_schedule.yaml` to latest version with namespace-based `is_charging` sensor and schedule dual-check. Update `opcom_battery_calc.py` to include current interval in price window. |
| Recalculation not running at interval | Check `is_discharging`/`is_charging` sensors -- if stuck on `on`, a disabled slot with `00:00-00:00` may be matching. Update to latest version with `s < e` guard. |
| Total kWh/slots mismatch in schedule | `slots_needed` is theoretical (what battery needs), `slots_scheduled` is actual (what was found). If fewer cheap/expensive slots available than needed, scheduled < needed. The dashboard now shows "X kWh of Y" to clarify. |
| Battery voltage affects calculations | Energy calculations use live voltage from inverter (e.g. 53.5V vs nominal 48V). This is intentional for accuracy. Voltage varies with SoC; the safety cutoffs handle actual stopping. |

---

## File Summary

```
/config/packages/opcom/
    opcom_raw.yaml                  # RSS fetch + recorder config
    opcom_prices.yaml               # Price latching + derived sensors
    opcom_battery_config.yaml       # All input helpers (persistent)
    opcom_battery_schedule.yaml     # Automations, scripts, shell commands,
                                    # verification, safety cutoffs
    opcom_battery_tracking.yaml     # Energy tracking + daily meters + profit
    scripts/
        opcom_battery_calc.py       # Optimizer algorithm (charge + discharge)
        opcom_write_input.py        # HA state -> JSON bridge

Dashboard cards (paste in Lovelace):
    opcom_dashboard.yaml            # Price chart with discharge/charge overlays
    opcom_battery_dashboard.yaml    # Battery schedule + configuration cards
    opcom_monthly_dashboard.yaml    # Monthly revenue/cost/profit review
```
