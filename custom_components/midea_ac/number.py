"""Platform for number integration."""
from __future__ import annotations

import logging

from homeassistant.components.number import (NumberDeviceClass, NumberEntity,
                                             NumberMode)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE, UnitOfTemperature, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import CONF_FAN_SPEED_STEP, DOMAIN
from .coordinator import (MideaCoordinatorEntity, MideaDeviceUpdateCoordinator,
                          RoomTestControl)
from .room_sensor import CONF_ROOM, MAX_TEST_F, MIN_TEST_F

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    add_entities: AddEntitiesCallback,
) -> None:
    """Setup the number platform for Midea Smart AC."""

    _LOGGER.info("Setting up number platform.")

    # Fetch coordinator from global data
    coordinator = hass.data[DOMAIN][config_entry.entry_id]
    device = coordinator.device

    # Create entity if supported
    if config_entry.options.get(CONF_ROOM) and coordinator.room:
        if coordinator.probe:
            add_entities([ProbeDelay(coordinator, "enable"),
                          ProbeDelay(coordinator, "pair")])
        add_entities([RoomTestTemperature(coordinator)])
    if getattr(device, "supports_custom_fan_speed", False):
        add_entities([MideaFanSpeedNumber(
            coordinator,
            config_entry.options.get(CONF_FAN_SPEED_STEP, 1)
        )])


class ProbeDelay(RoomTestControl, NumberEntity):
    """Choose the spacing of test messages in seconds."""

    _attr_native_unit_of_measurement = UnitOfTime.SECONDS
    _attr_native_max_value = 3.0
    _attr_native_step = 0.01
    _attr_mode = NumberMode.BOX

    def __init__(self, coordinator: MideaDeviceUpdateCoordinator, kind: str) -> None:
        super().__init__(coordinator)
        self._delay = f"{kind}_delay"
        self._attr_translation_key = f"follow_me_{self._delay}"
        self._attr_native_min_value = 0.45 if kind == "enable" else 0.5

    @property
    def native_value(self) -> float:
        return getattr(self.coordinator.probe, self._delay)

    async def async_set_native_value(self, value: float) -> None:
        if self.available and self._attr_native_min_value <= value <= self._attr_native_max_value:
            setattr(self.coordinator.probe, self._delay, round(value, 2))
            self.coordinator.async_update_listeners()


class RoomTestTemperature(RoomTestControl, NumberEntity):
    """Choose a simulated measurement without sending anything to the AC."""

    _attr_translation_key = "follow_me_test_temperature"
    _attr_device_class = NumberDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = UnitOfTemperature.FAHRENHEIT
    _attr_native_min_value = MIN_TEST_F
    _attr_native_max_value = MAX_TEST_F
    _attr_native_step = 1
    _attr_mode = NumberMode.BOX

    @property
    def native_value(self) -> float | None:
        room = self.coordinator.room
        return room.test_temperature_f if room else None

    async def async_set_native_value(self, value: float) -> None:
        room = self.coordinator.room
        if room and self.available:
            room.test_temperature_f = value
            self.coordinator.async_update_listeners()


class MideaFanSpeedNumber(MideaCoordinatorEntity, NumberEntity):
    """Fan speed number for Midea AC."""

    _attr_translation_key = "fan_speed"

    def __init__(self,
                 coordinator: MideaDeviceUpdateCoordinator,
                 step_size: float = 1
                 ) -> None:
        MideaCoordinatorEntity.__init__(self, coordinator)

        self._step_size = step_size

    @property
    def device_info(self) -> dict:
        """Return info for device registry."""
        return {
            "identifiers": {
                (DOMAIN, self._device.id)
            },
        }

    @property
    def has_entity_name(self) -> bool:
        """Indicates if entity follows naming conventions."""
        return True

    @property
    def unique_id(self) -> str:
        """Return the unique ID of this entity."""
        return f"{self._device.id}-fan_speed"

    @property
    def available(self) -> bool:
        """Check device availability."""
        return super().available and self._device.power_state

    @property
    def native_unit_of_measurement(self) -> str:
        return PERCENTAGE

    @property
    def native_max_value(self) -> float:
        return 100

    @property
    def native_min_value(self) -> float:
        # Use step size as minimum to ensure steps are nice and round
        return self._step_size

    @property
    def native_step(self) -> float:
        return self._step_size

    @property
    def native_value(self) -> float | None:
        """Return a manual speed, excluding protocol values such as Auto."""

        speed = self._device.fan_speed

        # Convert enum to integer
        if isinstance(speed, self._device.FanSpeed):
            speed = speed.value

        # Auto is a protocol sentinel, not a percentage. Keep the number
        # writable so a manual speed can still be selected from Auto.
        if not self.native_min_value <= speed <= self.native_max_value:
            return None

        return speed

    async def async_set_native_value(self, value: float) -> None:
        """Set a new fan speed value."""

        # Number services pass floats, but custom fan speeds must be integers.
        self._device.fan_speed = round(value)

        # Apply via the coordinator
        await self.coordinator.apply()
