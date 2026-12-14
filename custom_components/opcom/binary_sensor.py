"""OPCOM binary sensors: tomorrow availability, inverter windows, fetch activity."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER
from .runtime import OpcomConfigEntry, OpcomRuntime
from homeassistant.helpers.device_registry import DeviceInfo


@dataclass(frozen=True, kw_only=True)
class OpcomBinarySensorDescription(BinarySensorEntityDescription):
    """Entity description + source coordinator and value reader."""

    source: str  # "prices" | "controller"
    value_fn: Callable[[OpcomRuntime], bool | None]


BINARY_SENSORS: tuple[OpcomBinarySensorDescription, ...] = (
    OpcomBinarySensorDescription(
        key="opcom_tomorrow_available",
        name="OPCOM Tomorrow Available",
        source="prices",
        icon="mdi:calendar-check",
        value_fn=lambda rt: bool(rt.prices.tomorrow_available),
    ),
    OpcomBinarySensorDescription(
        key="opcom_is_discharging",
        name="OPCOM Is Discharging",
        source="controller",
        device_class=BinarySensorDeviceClass.RUNNING,
        value_fn=lambda rt: bool(rt.controller.is_discharging),
    ),
    OpcomBinarySensorDescription(
        key="opcom_is_charging",
        name="OPCOM Is Charging",
        source="controller",
        device_class=BinarySensorDeviceClass.RUNNING,
        value_fn=lambda rt: bool(rt.controller.is_charging),
    ),
    OpcomBinarySensorDescription(
        key="opcom_is_fetching",
        name="OPCOM Is Fetching",
        source="prices",
        device_class=BinarySensorDeviceClass.RUNNING,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda rt: bool(rt.prices.data.fetching) if rt.prices.data else None,
    ),
)


class OpcomBinarySensor(CoordinatorEntity, BinarySensorEntity):
    """Binary sensor backed by the price or controller coordinator."""

    _attr_has_entity_name = False

    def __init__(
        self, entry: OpcomConfigEntry, description: OpcomBinarySensorDescription
    ) -> None:
        runtime = entry.runtime_data
        super().__init__(
            runtime.prices if description.source == "prices" else runtime.controller
        )
        self.entity_description = description
        self._runtime = runtime
        self._attr_name = description.name
        self._attr_unique_id = description.key
        self._attr_icon = description.icon
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)}, name="OPCOM", manufacturer=MANUFACTURER
        )

    @property
    def is_on(self) -> bool | None:
        try:
            return self.entity_description.value_fn(self._runtime)
        except (AttributeError, KeyError, TypeError):
            return None


async def async_setup_entry(
    hass: HomeAssistant,
    entry: OpcomConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Create the OPCOM binary sensors."""
    async_add_entities(OpcomBinarySensor(entry, d) for d in BINARY_SENSORS)
