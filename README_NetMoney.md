# OPCOM Gross Money

For a picked day, computes from the HA recorder DB:

- **Export kWh** — Σ positive 15-min slots (master + slave Solis grid power)
- **Import kWh** — Σ negative 15-min slots
- **Revenue RON** — Σ (export_kWh_slot × price_slot)
- **Cost RON** — Σ (import_kWh_slot × price_slot)
- **Net RON** — Revenue − Cost

Follows the same pattern as your other `opcom_*` packages: a plain Python
script driven by `shell_command`, a `command_line` sensor that reads the
result JSON, template sensors that expose each field, and a `script`
that orchestrates recalculation.

## File layout

```
<HA config>/
└── packages/opcom/
    ├── opcom_gross_money.yaml            ← helpers + sensors + scripts + automations
    ├── opcom_gross_money_dashboard.yaml  ← Lovelace card
    └── scripts/
        ├── opcom_gross_money_calc.py     ← the calculator (native Python only)
        ├── opcom_gross_money_input.json  ← config for the script
        └── opcom_gross_money.json        ← RESULT written by the script (auto)
```

## Install

1. Copy `packages/opcom/*` into `/config/packages/opcom/` (keep the
   `scripts/` subfolder). Do **not** overwrite your existing
   `opcom_battery_*` / `opcom_prices` files.

2. Add the include line to `configuration.yaml`:
   ```yaml
   homeassistant:
     packages:
       # ...your existing includes...
       opcom_gross_money: !include packages/opcom/opcom_gross_money.yaml
   ```

3. Verify the script runs from an SSH shell:
   ```bash
   python3 /config/packages/opcom/scripts/opcom_gross_money_calc.py \
     /config/packages/opcom/scripts/opcom_gross_money_input.json \
     $(date -I)
   cat /config/packages/opcom/scripts/opcom_gross_money.json
   ```
   You should see a JSON with the totals for today.

4. Developer Tools → **Check Configuration** → **Restart HA**.

5. Add the Lovelace card from `opcom_gross_money_dashboard.yaml`.

## How it works

```
[picker changes] ──► automation ──► script.opcom_gross_money_recalculate
                                       │
                                       ├─► input_boolean busy = on
                                       ├─► shell_command runs
                                       │      python3 opcom_gross_money_calc.py input.json <YYYY-MM-DD>
                                       │      └─► reads /config/home-assistant_v2.db (read-only)
                                       │          for each of 96 x 15-min slots:
                                       │            - time-weighted mean(W) of master+slave power
                                       │            - price at slot start
                                       │            - energy_kWh = mean_W * 0.25 / 1000
                                       │            +energy → export/revenue
                                       │            -energy → import/cost
                                       │          writes opcom_gross_money.json
                                       ├─► update_entity sensor.opcom_gross_money_raw
                                       └─► input_boolean busy = off
                                       
[template sensors]  ◄── extract each attribute from opcom_gross_money_raw

[card]              ◄── displays the template sensors
```

## Automations included

| ID | When | What |
|----|------|------|
| `opcom_gross_money_on_day_change` | Picker changes | Recompute for the new day |
| `opcom_gross_money_on_startup` | HA starts | Set picker to today + recompute |
| `opcom_gross_money_midnight_roll` | 00:00:30 daily | If picker was on "yesterday" (i.e. was rolling with today), advance it to the new today |
| `opcom_gross_money_periodic_refresh` | Every 5 min | Recompute **only if** picker is set to today |

## Card

The dashboard card has:

- **[◀]** previous day button (calls `script.opcom_gross_money_shift_day` with `offset:-1`)
- **[calendar icon] date** (native HA date picker)
- **[▶]** next day button
- **[Today]** jump to today
- **[Recalc]** force recompute
- Energy tiles: Export / Import kWh
- Money tiles: Revenue / Cost / **NET** (RON)
- Info: report day, slots missing (0/96 = perfect), last generated at, calculating indicator

## Extra taxes and TVA

Four inputs on the dashboard (Discharge / Charge sections) add taxes to the
money report. Default `0` = nothing added.

| Input | Applies to |
|-------|-----------|
| `input_number.opcom_charge_extra_taxes` (RON/kWh), `opcom_charge_tva` (%) | Import **cost** |
| `input_number.opcom_discharge_extra_taxes` (RON/kWh), `opcom_discharge_tva` (%) | Export **revenue** |

Formula per kWh: `(spot price + extra taxes) x (1 + TVA/100)`.
Example: spot 1.00, extra 0.75, TVA 19% -> (1.00 + 0.75) x 1.19 = 2.0825 RON/kWh.
Taxes are applied on top of the cached raw totals, so changing them needs no
cache rebuild; the report recalculates automatically. The charge/discharge
optimizer thresholds are not affected.

## Configuration (input.json)

| Key | Meaning | Default |
|-----|---------|---------|
| `db_path` | HA SQLite recorder | `/config/home-assistant_v2.db` |
| `output_path` | Where to write result JSON | `/config/packages/opcom/scripts/opcom_gross_money.json` |
| `master_power_entity` | Solis master `..._grid_power_net` | — |
| `slave_power_entity` | Solis slave `..._grid_power_net` | — |
| `price_entity` | OPCOM current price sensor | `sensor.opcom_current_price_kwh` |
| `sign_export_positive` | `true` = +W is export | `true` |
| `slot_minutes` | Slot width | `15` |
| `timezone` | IANA timezone | `Europe/Bucharest` |
| `currency` | Label for the currency | `RON` |

## Sign convention

`sensor.solis_s6_eh3p_*_grid_power_net`:

- **Positive W** → export → revenue
- **Negative W** → import → cost

If your inverter reports the opposite, flip `"sign_export_positive": false`
in `opcom_gross_money_input.json`.

## Troubleshooting

- **All numbers zero, `slots_missing = 96`** — recorder has no history for
  that day, or entity IDs don't match. Verify in Developer Tools → States.
- **`FileNotFoundError: Recorder DB not found`** — adjust `db_path` in
  `opcom_gross_money_input.json`.
- **Wrong sign** — flip `sign_export_positive`.
- **Values off by 1000x** — your sensor is in kW instead of W. Add
  `"power_unit": "kW"` handling (ask me) or divide the constant in the .py.
- **`sensor.opcom_gross_money_raw` state is `unknown`** — the JSON file
  hasn't been created yet. Run the script manually (see Install step 3).
- **`command_line integration` YAML errors** — must be under its OWN
  top-level `command_line:` key, not under `sensor:`. This package already
  does it correctly.

## Result entities

| Entity | Unit |
|--------|------|
| `sensor.opcom_gross_money_raw` | (JSON attributes container) |
| `sensor.opcom_gross_money_export_kwh` | kWh |
| `sensor.opcom_gross_money_import_kwh` | kWh |
| `sensor.opcom_gross_money_revenue` | RON |
| `sensor.opcom_gross_money_cost` | RON |
| `sensor.opcom_gross_money_net` | RON |
| `sensor.opcom_gross_money_day` | (YYYY-MM-DD) |
| `sensor.opcom_gross_money_slots_missing` | count (0..96) |
| `sensor.opcom_gross_money_generated_at` | ISO timestamp |
| `input_datetime.opcom_gross_money_day` | date picker |
| `input_boolean.opcom_gross_money_busy` | true while running |

## Scripts / services you can call

- `script.opcom_gross_money_recalculate` — recompute for current picker date
- `script.opcom_gross_money_set_today` — jump picker to today
- `script.opcom_gross_money_shift_day` with `offset: <int>` — ±N days
- `shell_command.opcom_gross_money_calc` with `day: "YYYY-MM-DD"` —
  low-level, runs the python directly
