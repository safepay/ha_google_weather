"""Device links created by the weather, sensor, and binary sensor platforms."""

from unittest.mock import patch

import pytest
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

try:
    from pytest_homeassistant.common import MockConfigEntry
except ImportError:  # Test tools for older Home Assistant releases
    from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.google_weather import PLATFORMS
from custom_components.google_weather.const import DOMAIN
from custom_components.google_weather.coordinator import GoogleWeatherCoordinator


@pytest.mark.parametrize(
    "platforms",
    [PLATFORMS, [Platform.SENSOR, Platform.BINARY_SENSOR, Platform.WEATHER]],
    ids=["weather-first", "sensors-first"],
)
@pytest.mark.asyncio
@pytest.mark.usefixtures("enable_custom_integrations")
async def test_device_links_survive_reload(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture, platforms: list[Platform]
) -> None:
    """All three sensor groups keep the same weather parent across reloads."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"location": "Garden", "include_forecast_sensors": True, "forecast_days": 1},
    )
    entry.add_to_hass(hass)
    devices = dr.async_get(hass)
    entities = er.async_get(hass)
    entity_ids = (
        "weather.garden",
        "sensor.garden_temperature",
        "sensor.garden_forecast_high_0",
        "binary_sensor.garden_daytime",
    )

    with (
        patch("custom_components.google_weather.PLATFORMS", platforms),
        patch.object(GoogleWeatherCoordinator, "_async_update_data", return_value={}),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        parent_id, *child_ids = [entities.async_get(eid).device_id for eid in entity_ids]
        assert len({parent_id, *child_ids}) == 4
        for child_id in child_ids:
            assert devices.async_get(child_id).via_device_id == parent_id

        entities.async_update_entity("sensor.garden_temperature", new_entity_id="sensor.patio")
        entity_ids = ("weather.garden", "sensor.patio", *entity_ids[2:])
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        assert [entities.async_get(eid).device_id for eid in entity_ids] == [parent_id, *child_ids]
        for child_id in child_ids:
            assert devices.async_get(child_id).via_device_id == parent_id

    for record in caplog.records:
        assert "via_device" not in record.getMessage()
        assert "DeviceInfo" not in record.getMessage()
