"""Binary sensor platform for Google Weather integration."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import logging
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import slugify

from .const import (
    ALERT_SENSOR_KEYS,
    CONF_INCLUDE_ALERTS,
    CONF_INCLUDE_MINUTE_FORECAST,
    CONF_LOCATION,
    DEFAULT_INCLUDE_ALERTS,
    DEFAULT_INCLUDE_MINUTE_FORECAST,
    DOMAIN,
    MINUTE_BINARY_SENSOR_KEYS,
    VERSION,
)
from .coordinator import GoogleWeatherCoordinator

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class GoogleWeatherBinarySensorDescription(BinarySensorEntityDescription):
    """Describes Google Weather binary sensor entity."""

    value_fn: Callable[[dict], bool] | None = None
    attributes_fn: Callable[[dict], dict[str, Any]] | None = None
    # Minute forecast entities sit on their own device.
    minute: bool = False


# Severity levels for filtering
SEVERE_SEVERITIES = ["EXTREME", "SEVERE"]
URGENT_URGENCIES = ["IMMEDIATE", "EXPECTED"]


def has_alerts(data: dict) -> bool:
    """Check if there are any weather alerts."""
    return bool(data.get("alerts", []))


def has_severe_alerts(data: dict) -> bool:
    """Check if there are severe weather alerts."""
    alerts = data.get("alerts", [])
    return any(
        alert.get("severity") in SEVERE_SEVERITIES
        for alert in alerts
    )


def has_urgent_alerts(data: dict) -> bool:
    """Check if there are urgent weather alerts."""
    alerts = data.get("alerts", [])
    return any(
        alert.get("urgency") in URGENT_URGENCIES
        for alert in alerts
    )


def precipitation_within_hour(data: dict) -> bool:
    """Whether precipitation is forecast within the hour.

    Reads the onset derived from type and qpf, never the nowcast's probability.
    """
    starts_in = (data.get("minute_forecast") or {}).get("starts_in")
    return starts_in is not None and starts_in <= 60


def get_alert_attributes(data: dict) -> dict[str, Any]:
    """Get detailed attributes for all alerts."""
    alerts = data.get("alerts", [])
    if not alerts:
        return {"alert_count": 0}

    alert_details = []
    for alert in alerts:
        alert_info = {
            "alert_id": alert.get("alertId"),
            "title": alert.get("alertTitle", {}).get("text"),
            "event_type": alert.get("eventType"),
            "area": alert.get("areaName"),
            "severity": alert.get("severity"),
            "certainty": alert.get("certainty"),
            "urgency": alert.get("urgency"),
            "start_time": alert.get("startTime"),
            "expiration_time": alert.get("expirationTime"),
            "description": alert.get("description"),
            "instruction": alert.get("instruction"),
        }
        # Filter out None values
        alert_details.append({k: v for k, v in alert_info.items() if v is not None})

    return {
        "alert_count": len(alerts),
        "alerts": alert_details,
        "max_severity": max(
            (alert.get("severity") for alert in alerts if alert.get("severity")),
            default=None,
        ),
        "data_source": alerts[0].get("dataSource", {}).get("name") if alerts else None,
    }


def get_severe_alert_attributes(data: dict) -> dict[str, Any]:
    """Get detailed attributes for severe alerts only."""
    alerts = data.get("alerts", [])
    severe_alerts = [
        alert for alert in alerts
        if alert.get("severity") in SEVERE_SEVERITIES
    ]

    if not severe_alerts:
        return {"alert_count": 0}

    alert_details = []
    for alert in severe_alerts:
        alert_info = {
            "alert_id": alert.get("alertId"),
            "title": alert.get("alertTitle", {}).get("text"),
            "event_type": alert.get("eventType"),
            "area": alert.get("areaName"),
            "severity": alert.get("severity"),
            "certainty": alert.get("certainty"),
            "urgency": alert.get("urgency"),
            "start_time": alert.get("startTime"),
            "expiration_time": alert.get("expirationTime"),
            "instruction": alert.get("instruction"),
        }
        alert_details.append({k: v for k, v in alert_info.items() if v is not None})

    return {
        "alert_count": len(severe_alerts),
        "alerts": alert_details,
    }


BINARY_SENSOR_TYPES: tuple[GoogleWeatherBinarySensorDescription, ...] = (
    GoogleWeatherBinarySensorDescription(
        key="is_daytime",
        name="Daytime",
        icon="mdi:weather-sunny",
        value_fn=lambda data: data.get("current", {}).get("isDaytime", False),
    ),
    GoogleWeatherBinarySensorDescription(
        key="weather_alert",
        name="Weather Alert",
        device_class=BinarySensorDeviceClass.SAFETY,
        icon="mdi:alert",
        value_fn=has_alerts,
        attributes_fn=get_alert_attributes,
    ),
    GoogleWeatherBinarySensorDescription(
        key="severe_weather_alert",
        name="Severe Weather Alert",
        device_class=BinarySensorDeviceClass.SAFETY,
        icon="mdi:alert-circle",
        value_fn=has_severe_alerts,
        attributes_fn=get_severe_alert_attributes,
    ),
    GoogleWeatherBinarySensorDescription(
        key="urgent_weather_alert",
        name="Urgent Weather Alert",
        device_class=BinarySensorDeviceClass.SAFETY,
        icon="mdi:alert-octagon",
        value_fn=has_urgent_alerts,
        attributes_fn=lambda data: {
            "urgent_alerts": [
                {
                    "title": alert.get("alertTitle", {}).get("text"),
                    "urgency": alert.get("urgency"),
                    "instruction": alert.get("instruction"),
                }
                for alert in data.get("alerts", [])
                if alert.get("urgency") in URGENT_URGENCIES
            ]
        } if has_urgent_alerts(data) else {},
    ),
    GoogleWeatherBinarySensorDescription(
        key="precipitation_within_hour",
        name="Precipitation Within The Hour",
        device_class=BinarySensorDeviceClass.MOISTURE,
        icon="mdi:weather-rainy",
        minute=True,
        value_fn=precipitation_within_hour,
        attributes_fn=lambda data: {
            "starts_in": (data.get("minute_forecast") or {}).get("starts_in"),
            "precipitation_type": (data.get("minute_forecast") or {}).get("onset_type"),
            "precipitation_condition": (data.get("minute_forecast") or {}).get(
                "onset_condition"
            ),
            "precipitation_intensity": (data.get("minute_forecast") or {}).get(
                "onset_intensity"
            ),
            "onset_precision_minutes": (data.get("minute_forecast") or {}).get(
                "onset_precision_minutes"
            ),
        },
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Google Weather binary sensor entities."""
    coordinator: GoogleWeatherCoordinator = hass.data[DOMAIN][entry.entry_id]
    location = entry.data.get(CONF_LOCATION, "home")

    # Get current configuration (data + options)
    current_data = {**entry.data, **entry.options}
    include_alerts = current_data.get(CONF_INCLUDE_ALERTS, DEFAULT_INCLUDE_ALERTS)

    # Filter sensors based on alert configuration
    # Always include non-alert sensors (like isDaytime)
    # Only include alert sensors if alerts are enabled AND supported
    sensors_to_add = []

    include_minute = current_data.get(
        CONF_INCLUDE_MINUTE_FORECAST, DEFAULT_INCLUDE_MINUTE_FORECAST
    )

    for description in BINARY_SENSOR_TYPES:
        if description.key in MINUTE_BINARY_SENSOR_KEYS:
            if include_minute:
                sensors_to_add.append(
                    GoogleWeatherBinarySensor(coordinator, entry, description, location)
                )
        elif description.key in ALERT_SENSOR_KEYS:
            # Only add alert sensors if alerts are enabled and supported
            if include_alerts and coordinator.alerts_supported:
                sensors_to_add.append(
                    GoogleWeatherBinarySensor(coordinator, entry, description, location)
                )
        else:
            # Always add non-alert sensors
            sensors_to_add.append(
                GoogleWeatherBinarySensor(coordinator, entry, description, location)
            )

    if not include_alerts:
        _LOGGER.info(
            "Weather alerts disabled in configuration - only creating non-alert binary sensors"
        )
    elif coordinator.alerts_supported is False:
        _LOGGER.info(
            "Weather alerts not supported for this location - only creating non-alert binary sensors"
        )

    async_add_entities(sensors_to_add)


class GoogleWeatherBinarySensor(
    CoordinatorEntity[GoogleWeatherCoordinator], BinarySensorEntity
):
    """Representation of a Google Weather binary sensor."""

    _attr_has_entity_name = False
    entity_description: GoogleWeatherBinarySensorDescription

    def __init__(
        self,
        coordinator: GoogleWeatherCoordinator,
        entry: ConfigEntry,
        description: GoogleWeatherBinarySensorDescription,
        location: str,
    ) -> None:
        """Initialize the binary sensor."""
        super().__init__(coordinator)
        self.entity_description = description

        # Use location directly for entity ID (slugified)
        location_slug = location.lower().replace(" ", "_")

        # Create friendly name from location (title case)
        location_name = location.replace("_", " ").title()

        # Set unique_id, explicit friendly name, and device info (has_entity_name = False)
        self._attr_unique_id = f"{location_slug}_{description.key}"
        self._attr_name = f"{location_name} {description.name}"
        if description.minute:
            self._attr_device_info = DeviceInfo(
                identifiers={(DOMAIN, f"{entry.entry_id}_minute")},
                name=f"{location_name} Minute Forecast",
                manufacturer="Google",
                model="Weather API - Minute Forecast",
                sw_version=VERSION,
                **coordinator.parent_device_link,
            )
        else:
            self._attr_device_info = DeviceInfo(
                identifiers={(DOMAIN, f"{entry.entry_id}_binary_sensors")},
                name=f"{location_name} Binary Sensors",
                manufacturer="Google",
                model="Weather API - Binary Sensors",
                sw_version=VERSION,
                **coordinator.parent_device_link,
            )

        # Home Assistant builds a new entity's id from the device name followed
        # by the entity name, and drops the device name only when the entity
        # name starts with it. That gives
        # binary_sensor.home_binary_sensors_home_daytime here, so ask for the id
        # these have always had. It applies only when an entity is first
        # created; one already in the registry keeps the id it has.
        self.entity_id = f"binary_sensor.{slugify(self._attr_name)}"

    @property
    def is_on(self) -> bool:
        """Return true if the binary sensor is on."""
        if self.coordinator.data and self.entity_description.value_fn:
            return self.entity_description.value_fn(self.coordinator.data)
        return False

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return additional state attributes."""
        attrs: dict[str, Any] = {}
        if self.coordinator.data and self.entity_description.attributes_fn:
            attrs = dict(self.entity_description.attributes_fn(self.coordinator.data))
            attrs = {k: v for k, v in attrs.items() if v is not None}
        return attrs
