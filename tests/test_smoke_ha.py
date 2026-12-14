"""Smoke test: the HA test harness works in this environment."""
from homeassistant.core import HomeAssistant


async def test_ha_boots(hass: HomeAssistant) -> None:
    assert hass.is_running
