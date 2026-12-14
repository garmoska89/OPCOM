#!/usr/bin/env python3
# Copyright (c) 2026 Serghei Plamadeala. All rights reserved. Contact: +40 757 294 327
"""
Write the input JSON file for the dynamic discharge & charge optimizer.

Called by HA shell_command with all parameters as command-line arguments.
Supports the rolling cycle window with today + tomorrow prices.
"""

import argparse
import json
import sys
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description="Write optimizer input JSON")
    # Prices
    parser.add_argument("--today-prices", required=True)
    parser.add_argument("--tomorrow-prices", default="[]")
    parser.add_argument("--today-date", required=True)
    parser.add_argument("--tomorrow-date", required=True)
    # Battery
    parser.add_argument("--soc", type=float, required=True)
    parser.add_argument("--capacity-ah", type=float, required=True)
    parser.add_argument("--voltage", type=float, required=True)
    # Discharge
    #
    # 2026-11 refactor: --max-discharge-periods and --max-charge-periods removed.
    # The optimizer now produces the FULL queue of best windows (one window per
    # run of consecutive top-N intervals; price gaps split them). HA plays the
    # queue one window at a time on Solis slot 1. See opcom_battery_calc.py.
    parser.add_argument("--auto-discharge", type=str, default="false")
    parser.add_argument("--min-soc", type=float, required=True)
    parser.add_argument("--max-discharge-a", type=float, required=True)
    parser.add_argument("--min-price", type=float, default=0)
    parser.add_argument("--is-discharging", type=str, default="false")
    # Extra taxes (RON/kWh) + TVA (%) -- only used for the money estimate
    parser.add_argument("--discharge-extra-taxes", type=float, default=0.0)
    parser.add_argument("--discharge-tva", type=float, default=0.0)
    parser.add_argument("--charge-extra-taxes", type=float, default=0.0)
    parser.add_argument("--charge-tva", type=float, default=0.0)
    # Charge
    parser.add_argument("--auto-charge", type=str, default="false")
    parser.add_argument("--charge-target-soc", type=float, default=80)
    parser.add_argument("--max-charge-current-a", type=float, default=100)
    parser.add_argument("--max-charge-price", type=float, default=500)
    parser.add_argument("--is-charging", type=str, default="false")
    # Common
    parser.add_argument("--cycle-start-hour", type=int, default=14)
    parser.add_argument("--cycle-start-minute", type=int, default=0)
    parser.add_argument("--now-hour", type=int, required=True)
    parser.add_argument("--now-minute", type=int, required=True)
    parser.add_argument("--output", default="/config/packages/opcom/scripts/opcom_battery_input.json")

    args = parser.parse_args()

    try:
        today_prices = json.loads(args.today_prices)
    except json.JSONDecodeError as e:
        print(f"Error parsing today prices: {e}", file=sys.stderr)
        return 1

    try:
        tomorrow_prices = json.loads(args.tomorrow_prices) if args.tomorrow_prices else []
    except json.JSONDecodeError:
        tomorrow_prices = []

    data = {
        "today_prices": today_prices,
        "tomorrow_prices": tomorrow_prices,
        "today_date": args.today_date,
        "tomorrow_date": args.tomorrow_date,
        "current_soc": args.soc,
        "capacity_ah": args.capacity_ah,
        "battery_voltage": args.voltage,
        # Discharge
        "auto_discharge": args.auto_discharge.lower() in ("true", "on"),
        "min_soc": args.min_soc,
        "max_discharge_a": args.max_discharge_a,
        "min_price": args.min_price,
        "is_discharging": args.is_discharging.lower() in ("true", "on"),
        "discharge_extra_taxes": args.discharge_extra_taxes,
        "discharge_tva": args.discharge_tva,
        "charge_extra_taxes": args.charge_extra_taxes,
        "charge_tva": args.charge_tva,
        # Charge
        "auto_charge": args.auto_charge.lower() in ("true", "on"),
        "charge_target_soc": args.charge_target_soc,
        "max_charge_current_a": args.max_charge_current_a,
        "max_charge_price": args.max_charge_price,
        "is_charging": args.is_charging.lower() in ("true", "on"),
        # Common
        "cycle_start_hour": args.cycle_start_hour,
        "cycle_start_minute": args.cycle_start_minute,
        "now_hour": args.now_hour,
        "now_minute": args.now_minute,
    }

    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(data, indent=2), "utf-8")
    print(f"Written {output} (today: {len(today_prices)}, tomorrow: {len(tomorrow_prices)} prices)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
