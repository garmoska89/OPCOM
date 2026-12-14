"""Constants for the OPCOM integration."""

from __future__ import annotations

from homeassistant.const import Platform

DOMAIN = "opcom"
NAME = "OPCOM"
MANUFACTURER = "OPCOM"

OPCOM_URL = "https://www.opcom.ro/PricePT15M"
USER_AGENT = "HomeAssistant-OPCOM/2.0"
FETCH_TIMEOUT_S = 45
FETCH_RETRIES = 3
FETCH_RETRY_DELAY_S = 5

# OPCOM publishes in Romanian market time. Slot mapping always uses this zone.
MARKET_TZ = "Europe/Bucharest"
SLOT_MINUTES = 15
SLOTS_PER_DAY = 96  # 92 / 100 on DST change days

PLATFORMS: list[Platform] = [
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.NUMBER,
    Platform.SWITCH,
    Platform.TIME,
    Platform.DATE,
    Platform.BUTTON,
]

# ---- config entry data / options keys --------------------------------------
CONF_BRAND = "brand"  # "Solis" | "Deye"
CONF_DEVICE = "device"  # device prefix, e.g. "solis_s6_eh3p_master"
CONF_GRID_POWER_ENTITIES = "grid_power_entities"  # list[str], summed
CONF_INVERT_GRID_SIGN = "invert_grid_sign"  # bool; default sign: +W = import
CONF_CURRENCY = "currency"  # label only, default "RON"

BRAND_SOLIS = "Solis"
BRAND_DEYE = "Deye"
BRANDS = [BRAND_SOLIS, BRAND_DEYE]
# entity object_id prefixes used to discover inverter devices
BRAND_PREFIXES: dict[str, tuple[str, ...]] = {
    BRAND_SOLIS: ("solis",),
    BRAND_DEYE: ("deye", "sunsynk"),
}
DISCOVERY_SUFFIX = "_battery_soc"

# role -> entity_id template, "{d}" = device prefix. Deye is an UNVERIFIED clone
# of Solis naming (same as the legacy YAML). Slot 1 only.
INVERTER_ENTITIES: dict[str, str] = {
    "battery_soc": "sensor.{d}_battery_soc",
    "battery_voltage": "sensor.{d}_battery_voltage",
    "grid_power_net": "sensor.{d}_grid_power_net",
    "serial_number": "sensor.{d}_serial_number",
    "discharge_switch": "switch.{d}_grid_time_of_use_discharge_period_1",
    "discharge_start": "time.{d}_grid_time_of_use_discharge_start_slot_1",
    "discharge_end": "time.{d}_grid_time_of_use_discharge_end_slot_1",
    "discharge_current": "number.{d}_grid_time_of_use_discharge_battery_current_slot_1",
    "discharge_cutoff": "number.{d}_grid_time_of_use_discharge_cut_off_soc_slot_1",
    "charge_switch": "switch.{d}_grid_time_of_use_charging_period_1",
    "charge_start": "time.{d}_grid_time_of_use_charge_start_slot_1",
    "charge_end": "time.{d}_grid_time_of_use_charge_end_slot_1",
    "charge_current": "number.{d}_grid_time_of_use_charge_battery_current_slot_1",
    "charge_cutoff": "number.{d}_grid_time_of_use_charge_cut_off_soc_slot_1",
}

# ---- storage ----------------------------------------------------------------
STORAGE_VERSION = 1
STORAGE_KEY_PRICES = f"{DOMAIN}.prices"
STORAGE_KEY_SETTINGS = f"{DOMAIN}.settings"
STORAGE_KEY_LEDGER = f"{DOMAIN}.ledger"

# ---- events -----------------------------------------------------------------
EVENT_FETCH_STARTED = f"{DOMAIN}_fetch_started"
EVENT_FETCH_COMPLETED = f"{DOMAIN}_fetch_completed"

# ---- fetch status strings (diagnostic sensor state) --------------------------
STATUS_NEW_DAY = "NEW_DAY"
STATUS_SAME_DATA = "SAME_DATA"
STATUS_SKIPPED = "SKIPPED_HAVE_TOMORROW"
STATUS_NETWORK_DOWN = "NETWORK_DOWN"
STATUS_UNREACHABLE = "OPCOM_UNREACHABLE"
STATUS_PARSE_ERROR = "PARSE_ERROR"
STATUS_INIT = "INIT"
