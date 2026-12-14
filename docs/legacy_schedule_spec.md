# Legacy schedule/apply behaviour to reproduce in controller.py

Source of truth: `opcom_battery_schedule.yaml` on this branch (read it). Summary of the contract:

## Inputs for each recalc (replace write_input.py + calc.py + JSON files)
Build optimizer.Params from settings + inverter entity states (battery_soc, battery_voltage sensors resolved by const.INVERTER_ENTITIES with device prefix).
If SoC or voltage is unknown/unavailable: do NOT guess; optimizer returns skip. Prices from the price coordinator (today/tomorrow lists + now in Europe/Bucharest).
Disabled side (auto switch off): optimizer.clear_side_result(side).

## Recalc triggers
- Every 5 min tick; run only if (auto_discharge or auto_charge) and minute % recalc_interval_min == 0 (use clock-aligned async_track_time_change).
- Immediately when auto_discharge / auto_charge turns ON, and when a window ends (is_discharging/is_charging on->off) while that auto is on.
- On HA start: wait ~30s (EVENT_HOMEASSISTANT_STARTED + delay) until prices loaded, then recalc once if either auto flag is on.
- Manual: service/button `opcom.recalculate`.
- Lock: never run two recalcs concurrently (asyncio.Lock; a trigger during a run is skipped, except manual which queues).

## Apply (per side; discharge shown, charge is mirror)
Entities: switch, start(time), end(time), current(number), cutoff(number) from const.INVERTER_ENTITIES. Gate: all five exist and not unknown/unavailable, else skip silently (log debug).
next_window = periods[0] else wipe.
expected_start/end = f"{HH:MM}:00"; current = settings max_discharge_a (charge: max_charge_current_a); cutoff = battery_min_soc (charge: charge_target_soc); switch on.
slot_matches = all equal -> do nothing.
slot_is_active = switch on and start/end != 00:00:00 and start[:5] <= now_hh:mm < end[:5].
If active: only write END when it differs (never touch start/current/cutoff/switch mid-window).
If not active: write in order start, end, current, cutoff, then switch ON, each followed by a 1 s sleep. (Use a short configurable sleep, 0 in tests.)
Wipe: switch off, 1s, start=00:00:00, 1s, end=00:00:00. Skip the writes if the slot is already wiped (fixes legacy repeated writes). Slots 2-6 are never touched.
Services used: switch.turn_on/off, time.set_value(time=), number.set_value(value=). Use hass.services.async_call(..., blocking=True).

## State
is_discharging = switch on and start[:5] < end[:5] and start[:5] <= now < end[:5]; is_charging same for the charge entities. Recompute at every minute boundary and on inverter state change; fire a state push.
discharged_slot / charged_slot sensors: 1 if active else 0; attribute price_active = current price (lei/MWh) while active else today_min.

## Safety (evaluate on every battery_soc state change, level-triggered not edge)
- auto_discharge on and 0 <= soc < min_soc  -> wipe discharge slot (once per crossing; do not spam writes), notify.
- auto_charge on and soc > charge_target_soc -> wipe charge slot, notify.
- settings listener: battery_min_soc changed and auto_discharge on -> number.set_value on discharge cutoff immediately (even during active window).
- auto flag turned OFF -> wipe that side and set that side to disabled in data immediately.
- auto flag turned ON while inverter not ready (entities unavailable) -> turn the flag back off + persistent notification.

## Inverter grace (replaces HA_POR / missing_once / input_text mirror)
Because the device is stored in the config entry, no restore dance is needed. Keep a missing counter: if the inverter entities are unavailable on a recalc: tick 1 -> just count, return;
tick >= 2 (and not within 10 min after HA start) -> turn both auto switches off and send ONE persistent notification "inverter no longer available". Reset the counter when ready again.
Never wipe during the first 10 minutes after HA start.

## Notifications
persistent_notification.create with a stable notification_id per kind (so they replace instead of accumulating). Only when settings notifications is on, EXCEPT the two "cannot enable" / "inverter lost" ones which are always sent.
Recalc summary notification "OPCOM Schedule" when notifications on: "[HH:MM] Discharge: <message or status> | Charge: <...>".
