"""Google Weather integration for Home Assistant."""
from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .const import (
    ALERT_SENSOR_KEYS,
    CONF_FORECAST_DAYS,
    CONF_INCLUDE_ALERTS,
    CONF_INCLUDE_FORECAST_SENSORS,
    CONF_INCLUDE_MINUTE_FORECAST,
    CONF_LOCATION,
    DEFAULT_FORECAST_DAYS,
    DEFAULT_INCLUDE_FORECAST_SENSORS,
    DEFAULT_INCLUDE_MINUTE_FORECAST,
    DOMAIN,
    ENDPOINT_DAILY,
    ENDPOINT_HOURLY,
    ENDPOINT_MINUTE,
    MAX_FORECAST_DAYS,
    MINUTE_BINARY_SENSOR_KEYS,
    MINUTE_SENSOR_KEYS,
)
from .coordinator import GoogleWeatherCoordinator
from .forecast_data import forecast_sensor_keys

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.WEATHER, Platform.SENSOR, Platform.BINARY_SENSOR]

SERVICE_GET_FORECAST = "get_forecast"
ATTR_FORECAST_TYPE = "forecast_type"
ATTR_ENTITY_ID = "entity_id"

SERVICE_GET_FORECAST_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_ENTITY_ID): cv.entity_id,
        vol.Required(ATTR_FORECAST_TYPE): vol.In(["daily", "hourly", "minute"]),
    }
)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Google Weather from a config entry."""
    # Create coordinator
    coordinator = GoogleWeatherCoordinator(hass, entry)

    await coordinator.async_config_entry_first_refresh()

    hass.data.setdefault(DOMAIN, {})
    hass.data[DOMAIN][entry.entry_id] = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Runs after the platforms have registered their entities, so it sees the
    # full picture. Also catches devices emptied by an earlier options change.
    _remove_empty_devices(hass, entry)

    # Register update listener for options
    entry.async_on_unload(entry.add_update_listener(async_update_options))

    # Register service for on-demand forecast fetching
    async def async_get_forecast(call: ServiceCall) -> ServiceResponse:
        """Handle the get_forecast service call."""
        entity_id = call.data[ATTR_ENTITY_ID]
        forecast_type = call.data[ATTR_FORECAST_TYPE]

        # Find the coordinator for this entity
        for entry_id, coord in hass.data[DOMAIN].items():
            if isinstance(coord, GoogleWeatherCoordinator):
                # Fetch the forecast on demand
                endpoint = {
                    "daily": ENDPOINT_DAILY,
                    "hourly": ENDPOINT_HOURLY,
                    "minute": ENDPOINT_MINUTE,
                }[forecast_type]
                forecast_data = await coord.async_fetch_forecast_on_demand(endpoint)

                _LOGGER.info(
                    "On-demand %s forecast fetched for %s: %d items",
                    forecast_type,
                    entity_id,
                    len(forecast_data),
                )

                return {"forecast": forecast_data}

        _LOGGER.error("Could not find coordinator for entity %s", entity_id)
        return {"forecast": []}

    hass.services.async_register(
        DOMAIN,
        SERVICE_GET_FORECAST,
        async_get_forecast,
        schema=SERVICE_GET_FORECAST_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )

    return True


async def async_update_options(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Handle options update."""
    # Get current configuration (data + new options)
    current_config = {**entry.data, **entry.options}
    alerts_enabled = current_config.get(CONF_INCLUDE_ALERTS, True)

    # If alerts are now disabled, remove any existing alert entities
    if not alerts_enabled:
        _LOGGER.info("Alerts disabled - removing orphaned alert binary sensor entities")
        await _remove_alert_entities(hass, entry)

    if not current_config.get(CONF_INCLUDE_MINUTE_FORECAST, DEFAULT_INCLUDE_MINUTE_FORECAST):
        _LOGGER.info("Minute forecast disabled - removing its entities")
        await _remove_entities(hass, entry, Platform.SENSOR, MINUTE_SENSOR_KEYS)
        await _remove_entities(
            hass, entry, Platform.BINARY_SENSOR, MINUTE_BINARY_SENSOR_KEYS
        )

    await _remove_unused_forecast_entities(hass, entry, current_config)

    # Reload the entry to apply changes
    await hass.config_entries.async_reload(entry.entry_id)


async def _remove_alert_entities(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove alert binary sensor entities from the entity registry."""
    await _remove_entities(hass, entry, Platform.BINARY_SENSOR, ALERT_SENSOR_KEYS)


async def _remove_entities(
    hass: HomeAssistant,
    entry: ConfigEntry,
    platform: Platform,
    sensor_keys: frozenset[str],
) -> None:
    """Remove entities for the given keys from the entity registry.

    Unique ids are <location_slug>_<sensor_key>; changing either orphans them.
    """
    from .const import CONF_LOCATION

    entity_registry = er.async_get(hass)
    location = entry.data.get(CONF_LOCATION, "home")
    location_slug = location.lower().replace(" ", "_")

    for sensor_key in sensor_keys:
        unique_id = f"{location_slug}_{sensor_key}"
        entity_id = entity_registry.async_get_entity_id(platform, DOMAIN, unique_id)

        if entity_id:
            _LOGGER.info("Removing orphaned entity: %s (unique_id: %s)", entity_id, unique_id)
            entity_registry.async_remove(entity_id)
        else:
            _LOGGER.debug("Entity not found in registry: %s", unique_id)


async def _remove_unused_forecast_entities(
    hass: HomeAssistant, entry: ConfigEntry, config: dict[str, Any]
) -> None:
    """Prune forecast sensors for days that are no longer produced.

    Lowering the day count, or turning the sensors off, would otherwise leave
    entities behind as permanently unavailable.
    """
    if config.get(CONF_INCLUDE_FORECAST_SENSORS, DEFAULT_INCLUDE_FORECAST_SENSORS):
        keep = min(
            config.get(CONF_FORECAST_DAYS, DEFAULT_FORECAST_DAYS), MAX_FORECAST_DAYS
        )
    else:
        keep = 0

    stale = set(forecast_sensor_keys(MAX_FORECAST_DAYS)) - set(
        forecast_sensor_keys(keep)
    )
    if not stale:
        return

    entity_registry = er.async_get(hass)
    location = entry.data.get(CONF_LOCATION, "home")
    location_slug = location.lower().replace(" ", "_")

    for sensor_key in stale:
        entity_id = entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, f"{location_slug}_{sensor_key}"
        )
        if entity_id:
            _LOGGER.info("Removing unused forecast entity: %s", entity_id)
            entity_registry.async_remove(entity_id)


@callback
def _device_identifiers(entry: ConfigEntry) -> set[tuple[str, str]]:
    """Identifiers of every device this entry currently provides.

    Keep in step with the device_info blocks in weather.py, sensor.py and
    binary_sensor.py; a device missing from here reads as stale and becomes
    deletable while it is still in use.
    """
    identifiers = {
        (DOMAIN, entry.entry_id),
        (DOMAIN, f"{entry.entry_id}_sensors"),
        (DOMAIN, f"{entry.entry_id}_binary_sensors"),
        (DOMAIN, f"{entry.entry_id}_forecast"),
    }

    # Only while the option is on. Off, the sweep has already taken the device.
    current_config = {**entry.data, **entry.options}
    if current_config.get(CONF_INCLUDE_MINUTE_FORECAST, DEFAULT_INCLUDE_MINUTE_FORECAST):
        identifiers.add((DOMAIN, f"{entry.entry_id}_minute"))

    return identifiers


@callback
def _remove_empty_devices(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove devices belonging to this entry that have no entities left.

    The entry spreads its entities over several devices, so turning an option
    off can empty one of them completely. Home Assistant will not clear that up
    on its own: it prunes a device only when nothing references it, and a device
    still attached to a loaded config entry counts as referenced whether or not
    any entity points at it.
    """
    device_registry = dr.async_get(hass)
    entity_registry = er.async_get(hass)

    for device in dr.async_entries_for_config_entry(device_registry, entry.entry_id):
        # Disabled entities still belong to their device; only a device with
        # nothing left at all goes.
        if er.async_entries_for_device(
            entity_registry, device.id, include_disabled_entities=True
        ):
            continue

        _LOGGER.info("Removing device with no entities left: %s", device.name)
        # Detaches the entry rather than deleting outright, so a device shared
        # with another entry survives. The registry deletes the last one.
        device_registry.async_update_device(
            device.id, remove_config_entry_id=entry.entry_id
        )


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: ConfigEntry, device: dr.DeviceEntry
) -> bool:
    """Allow deleting a device the entry no longer provides.

    Refusing the devices still in use leaves the button for ones left behind by
    a renamed identifier, which keep their old entities and so survive the sweep
    above.
    """
    return not device.identifiers & _device_identifiers(entry)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    if unload_ok := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        hass.data[DOMAIN].pop(entry.entry_id)

        # Unregister service if this was the last entry
        if not hass.data[DOMAIN]:
            hass.services.async_remove(DOMAIN, SERVICE_GET_FORECAST)

    return unload_ok
